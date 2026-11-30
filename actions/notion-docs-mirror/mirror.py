#!/usr/bin/env python3
"""One-way mirror of a repository's docs into Notion, see docs/notion-docs-mirror.md.

Stdlib only, so the action has no dependency to audit. The token is read from the
environment and only ever sent in the Authorization header.
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path, PurePosixPath

API = "https://api.notion.com/v1"
NOTION_VERSION = "2026-03-11"
# Notion's documented average limit is three requests a second.
PACE_SECONDS = 0.35
LINK = re.compile(r"(!?)\[([^\]]*)\]\(([^)\s]+)((?:\s+\"[^\"]*\")?)\)")
FENCE = re.compile(r"^\s*(`{3,}|~{3,})")


class MirrorError(Exception):
    pass


def load_config(raw: str, repo: str) -> str:
    """Return the area page id for repo. A repo with no mapping fails rather than guessing."""
    try:
        config = json.loads(raw)
    except json.JSONDecodeError as err:
        raise MirrorError(f"mirror config is not JSON: {err.msg}") from None
    area = config.get("repos", {}).get(repo)
    if not area:
        raise MirrorError(f"{repo} has no area in the mirror config, add it to the SSM map first")
    page = config.get("areas", {}).get(area)
    if not page:
        raise MirrorError(f"area {area!r} for {repo} has no page id in the mirror config")
    return page


def collect_docs(root: Path, docs_dir: str) -> dict[str, str]:
    """Map each markdown file's repo path to its text, sorted by path."""
    base = root / docs_dir
    if not base.is_dir():
        raise MirrorError(f"{docs_dir}/ does not exist in the checkout")
    found = {}
    for path in sorted(base.rglob("*.md")):
        if path.is_file():
            found[path.relative_to(root).as_posix()] = path.read_text(encoding="utf-8")
    return found


def rewrite_links(text: str, doc_path: str, blob: str, raw: str) -> str:
    """Point relative links at GitHub at the mirrored commit, since Notion has no repo tree."""
    folder = PurePosixPath(doc_path).parent

    def resolve(target: str) -> str | None:
        if re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*:", target) or target.startswith(("#", "//")):
            return None
        path, _, anchor = target.partition("#")
        if not path:
            return None
        joined = PurePosixPath(path.lstrip("/")) if path.startswith("/") else folder / path
        parts: list[str] = []
        for part in joined.parts:
            if part == "..":
                if parts:
                    parts.pop()
            elif part != ".":
                parts.append(part)
        return "/".join(parts) + (f"#{anchor}" if anchor else "")

    def swap(match: re.Match[str]) -> str:
        bang, label, target, title = match.groups()
        resolved = resolve(target)
        if resolved is None:
            return match.group(0)
        prefix = raw if bang else blob
        return f"{bang}[{label}]({prefix}/{resolved}{title})"

    out, fence = [], None
    for line in text.splitlines(keepends=True):
        opened = FENCE.match(line)
        if fence is None and opened:
            fence = opened.group(1)
        elif fence is not None and line.strip().startswith(fence):
            fence = None
        elif fence is None:
            line = LINK.sub(swap, line)
        out.append(line)
    return "".join(out)


BLOCK_START = re.compile(r"^\s*([-*+] |\d+[.)] |#|>|\||<|`{3,}|~{3,}|[-*_=]{3,}\s*$)")
LIST_ITEM = re.compile(r"^\s*([-*+] |\d+[.)] )")
# Notion links any word ending in a country-code domain on save, escaped or not.
# Inline code is the one form it leaves alone, see docs/notion-docs-mirror-caller.md.
BARE_FILE = re.compile(r"(?<![\w/.`-])([\w./-]*\w\.(?:md|py|sh|rs|ts|js|go|io|ai|so|me|ws|cc|to|sc|in))(?![\w`-])")
INLINE_SKIP = re.compile(r"`+[^`]*`+|\[[^\]]*\]\([^)]*\)|<[^>]+>|https?://\S+")


def unwrap(text: str) -> str:
    """Join soft-wrapped lines, which Notion would otherwise keep as hard line breaks."""
    out: list[str] = []
    fence = None
    for line in text.splitlines():
        opened = FENCE.match(line)
        if fence is not None:
            if line.strip().startswith(fence):
                fence = None
            out.append(line)
            continue
        if opened:
            fence = opened.group(1)
            out.append(line)
            continue
        prev = out[-1] if out else ""
        joinable = (
            line.strip()
            and prev.strip()
            and not BLOCK_START.match(line)
            and not re.match(r"^\s*(#|\||<|`{3,}|~{3,})", prev)
            and not prev.endswith(("  ", "\\"))
            and (not line.startswith(" ") or LIST_ITEM.match(prev) or prev.startswith(" "))
        )
        if joinable:
            out[-1] = f"{prev.rstrip()} {line.strip()}"
        else:
            out.append(line)
    return "\n".join(out) + ("\n" if text.endswith("\n") else "")


def code_filenames(text: str) -> str:
    """Wrap bare file names in prose as inline code, see BARE_FILE."""
    out, fence = [], None
    for line in text.splitlines(keepends=True):
        opened = FENCE.match(line)
        if fence is None and opened:
            fence = opened.group(1)
        elif fence is not None and line.strip().startswith(fence):
            fence = None
        elif fence is None:
            pieces, last = [], 0
            for skip in INLINE_SKIP.finditer(line):
                pieces.append(BARE_FILE.sub(r"`\1`", line[last:skip.start()]))
                pieces.append(skip.group(0))
                last = skip.end()
            pieces.append(BARE_FILE.sub(r"`\1`", line[last:]))
            line = "".join(pieces)
        out.append(line)
    return "".join(out)


def banner(repo: str, doc_path: str, sha: str, server: str) -> str:
    blob = f"{server}/{repo}/blob/{sha}/{doc_path}"
    commit = f"{server}/{repo}/commit/{sha}"
    return (
        '<callout icon="🔁" color="gray_bg">\n'
        f"Generated from [{repo} `{doc_path}`]({blob}) at commit [`{sha[:7]}`]({commit}). "
        "Git is the source, so edit the file in git. "
        "Any edit made here in Notion is overwritten on the next sync.\n"
        "</callout>\n\n"
    )


def render(repo: str, doc_path: str, text: str, sha: str, server: str) -> str:
    blob = f"{server}/{repo}/blob/{sha}"
    raw = f"{server}/{repo}/raw/{sha}"
    body = code_filenames(unwrap(rewrite_links(text, doc_path, blob, raw)))
    return banner(repo, doc_path, sha, server) + body


NOTION_ID = re.compile(r"[0-9a-fA-F]{8}-?[0-9a-fA-F]{4}-?[0-9a-fA-F]{4}-?[0-9a-fA-F]{4}-?[0-9a-fA-F]{12}")


def redact(text: str) -> str:
    """Drop page and integration ids, since a caller's Actions log can be public."""
    return NOTION_ID.sub("<id>", text.split("?")[0])


def error_detail(err: urllib.error.HTTPError) -> str:
    try:
        body = json.loads(err.read() or b"{}")
    except (json.JSONDecodeError, ValueError):
        return "unreadable error body"
    return redact(f"{body.get('code', 'unknown')}: {body.get('message', '')}")[:300]


class Notion:
    def __init__(self, token: str, opener=urllib.request.urlopen, sleep=time.sleep):
        self._token = token
        self._open = opener
        self._sleep = sleep

    def call(self, method: str, path: str, body: dict | None = None) -> dict:
        data = json.dumps(body).encode() if body is not None else None
        for attempt in range(5):
            req = urllib.request.Request(f"{API}{path}", data=data, method=method)
            req.add_header("Authorization", f"Bearer {self._token}")
            req.add_header("Notion-Version", NOTION_VERSION)
            req.add_header("Content-Type", "application/json")
            try:
                with self._open(req) as resp:
                    self._sleep(PACE_SECONDS)
                    return json.loads(resp.read() or b"{}")
            except urllib.error.HTTPError as err:
                if err.code == 429 or err.code >= 500:
                    self._sleep(float(err.headers.get("Retry-After") or 2 ** attempt))
                    continue
                raise MirrorError(f"{method} {redact(path)} failed {err.code}: {error_detail(err)}") from None
        raise MirrorError(f"{method} {redact(path)} still failing after retries")

    def child_pages(self, page_id: str) -> dict[str, str]:
        pages, cursor = {}, None
        while True:
            query = "?page_size=100" + (f"&start_cursor={cursor}" if cursor else "")
            resp = self.call("GET", f"/blocks/{page_id}/children{query}")
            for block in resp.get("results", []):
                if block.get("type") == "child_page" and not block.get("in_trash"):
                    pages[block["child_page"]["title"]] = block["id"]
            if not resp.get("has_more"):
                return pages
            cursor = resp["next_cursor"]

    def create_page(self, parent: str, title: str, markdown: str) -> str:
        resp = self.call("POST", "/pages", {
            "parent": {"page_id": parent},
            "properties": {"title": {"title": [{"text": {"content": title}}]}},
            "markdown_version": "v2",
            "markdown": markdown,
        })
        return resp["id"]

    def replace_content(self, page_id: str, markdown: str) -> None:
        self.call("PATCH", f"/pages/{page_id}/markdown", {
            "markdown_version": "v2",
            "type": "replace_content",
            "replace_content": {"new_str": markdown, "allow_deleting_content": True},
        })

    def trash(self, page_id: str) -> None:
        self.call("PATCH", f"/pages/{page_id}", {"in_trash": True})


def container_markdown(repo: str, docs_dir: str, server: str) -> str:
    return (
        '<callout icon="🔁" color="gray_bg">\n'
        f"Generated mirror of [{repo}]({server}/{repo}) `{docs_dir}/`. Each page below is one file, "
        "replaced in full on every push to main. Edit in git, never here.\n"
        "</callout>\n"
    )


def mirror(notion: Notion, area: str, repo: str, docs: dict[str, str], sha: str,
           server: str, docs_dir: str, log=print) -> dict[str, int]:
    title = f"{repo.split('/')[-1]} docs"
    existing = notion.child_pages(area)
    container = existing.get(title)
    if container is None:
        container = notion.create_page(area, title, container_markdown(repo, docs_dir, server))
        log(f"created container {title!r}")
    pages = notion.child_pages(container)
    counts = {"created": 0, "replaced": 0, "trashed": 0}
    for doc_path, text in docs.items():
        body = render(repo, doc_path, text, sha, server)
        if doc_path in pages:
            notion.replace_content(pages[doc_path], body)
            counts["replaced"] += 1
        else:
            notion.create_page(container, doc_path, body)
            counts["created"] += 1
            log(f"created {doc_path}")
    for stale, page_id in pages.items():
        # Only mirrored pages carry a path title, so a hand-made page is left alone.
        if stale not in docs and stale.startswith(f"{docs_dir}/") and stale.endswith(".md"):
            notion.trash(page_id)
            counts["trashed"] += 1
            log(f"trashed {stale}")
    return counts


def main() -> int:
    env = os.environ
    repo, sha = env["GITHUB_REPOSITORY"], env["GITHUB_SHA"]
    server = env.get("GITHUB_SERVER_URL", "https://github.com")
    docs_dir = env.get("MIRROR_DOCS_DIR", "docs").strip("/")
    try:
        docs = collect_docs(Path(env.get("GITHUB_WORKSPACE", ".")), docs_dir)
        if env.get("MIRROR_DRY_RUN") == "true":
            for doc_path, text in docs.items():
                print(f"would mirror {doc_path} ({len(render(repo, doc_path, text, sha, server))} chars)")
            return 0
        token = env.get("NOTION_TOKEN", "")
        if not token:
            raise MirrorError("NOTION_TOKEN is empty, set the NOTION_DOCS_MIRROR_TOKEN secret")
        area = load_config(env.get("MIRROR_CONFIG", ""), repo)
        counts = mirror(Notion(token), area, repo, docs, sha, server, docs_dir)
    except MirrorError as err:
        print(f"::error::{err}", file=sys.stderr)
        return 1
    print(f"mirrored {len(docs)} docs at {sha[:7]}: "
          f"{counts['created']} created, {counts['replaced']} replaced, {counts['trashed']} trashed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
