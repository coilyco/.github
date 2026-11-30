"""Tests for mirror.py against an in-memory stand-in for the Notion API."""
from __future__ import annotations

import io
import json
import tempfile
import unittest
import urllib.error
from pathlib import Path

import mirror

SERVER = "https://github.com"
REPO = "coilyco/example"
SHA = "0123456789abcdef0123456789abcdef01234567"


class FakeNotion(mirror.Notion):
    """Keeps pages in a dict keyed by id, with each page's children in order."""

    def __init__(self):
        super().__init__("token", sleep=lambda _s: None)
        self.pages = {"area": {"title": "area", "body": "", "children": [], "trashed": False}}
        self.calls = []

    def call(self, method, path, body=None):
        self.calls.append((method, path.split("?")[0]))
        if method == "GET" and path.startswith("/blocks/"):
            parent = path.split("/")[2]
            results = [
                {"type": "child_page", "id": pid, "child_page": {"title": self.pages[pid]["title"]}}
                for pid in self.pages[parent]["children"]
                if not self.pages[pid]["trashed"]
            ]
            return {"results": results, "has_more": False}
        if method == "POST" and path == "/pages":
            pid = f"p{len(self.pages)}"
            title = body["properties"]["title"]["title"][0]["text"]["content"]
            self.pages[pid] = {"title": title, "body": body["markdown"], "children": [], "trashed": False}
            self.pages[body["parent"]["page_id"]]["children"].append(pid)
            return {"id": pid}
        if method == "PATCH" and path.endswith("/markdown"):
            self.pages[path.split("/")[2]]["body"] = body["replace_content"]["new_str"]
            return {}
        if method == "PATCH":
            self.pages[path.split("/")[2]]["trashed"] = body["in_trash"]
            return {}
        raise AssertionError(f"unexpected call {method} {path}")

    def by_title(self, title):
        return next(p for p in self.pages.values() if p["title"] == title and not p["trashed"])


def run(fake, docs):
    return mirror.mirror(fake, "area", REPO, docs, SHA, SERVER, "docs", log=lambda _m: None)


class MirrorTest(unittest.TestCase):
    def test_first_run_creates_container_and_pages(self):
        fake = FakeNotion()
        counts = run(fake, {"docs/a.md": "# A\n", "docs/sub/b.md": "# B\n"})
        self.assertEqual(counts, {"created": 2, "replaced": 0, "trashed": 0})
        self.assertIn("example docs", [p["title"] for p in fake.pages.values()])
        self.assertIn("`0123456`", fake.by_title("docs/a.md")["body"])

    def test_second_run_overwrites_a_notion_edit(self):
        fake = FakeNotion()
        run(fake, {"docs/a.md": "# A\n"})
        fake.by_title("docs/a.md")["body"] = "edited in Notion"
        counts = run(fake, {"docs/a.md": "# A\n"})
        self.assertEqual(counts["replaced"], 1)
        self.assertTrue(fake.by_title("docs/a.md")["body"].endswith("# A\n"))
        self.assertEqual([p["title"] for p in fake.pages.values()].count("example docs"), 1)

    def test_deleted_doc_is_trashed_and_hand_pages_survive(self):
        fake = FakeNotion()
        run(fake, {"docs/a.md": "# A\n", "docs/gone.md": "# Gone\n"})
        container = next(pid for pid, p in fake.pages.items() if p["title"] == "example docs")
        fake.call("POST", "/pages", {"parent": {"page_id": container}, "markdown": "",
                                     "properties": {"title": {"title": [{"text": {"content": "Kai's notes"}}]}}})
        counts = run(fake, {"docs/a.md": "# A\n"})
        self.assertEqual(counts["trashed"], 1)
        titles = {p["title"] for p in fake.pages.values() if not p["trashed"]}
        self.assertNotIn("docs/gone.md", titles)
        self.assertIn("Kai's notes", titles)


class RenderTest(unittest.TestCase):
    def rewrite(self, text, path="docs/guide/page.md"):
        return mirror.rewrite_links(text, path, f"{SERVER}/{REPO}/blob/{SHA}", f"{SERVER}/{REPO}/raw/{SHA}")

    def test_relative_links_point_at_the_commit(self):
        out = self.rewrite("[up](../release.md#tags) and [same](other.md)")
        self.assertIn(f"blob/{SHA}/docs/release.md#tags)", out)
        self.assertIn(f"blob/{SHA}/docs/guide/other.md)", out)

    def test_root_relative_and_images(self):
        out = self.rewrite("[readme](/README.md) ![shot](img/a.png \"title\")")
        self.assertIn(f"blob/{SHA}/README.md)", out)
        self.assertIn(f"raw/{SHA}/docs/guide/img/a.png \"title\")", out)

    def test_absolute_anchor_and_fenced_links_untouched(self):
        text = "[x](https://example.com) [y](#here) [m](mailto:a@b.c)\n```\n[z](local.md)\n```\n"
        self.assertEqual(self.rewrite(text), text)

    def test_unwrap_joins_soft_wraps_only(self):
        text = (
            "one\ntwo\n\n- item\n  more\n- next\n\n| a |\n| b |\n\n# H\nbody\n\n```\nx\ny\n```\nhard  \nbreak\n"
        )
        self.assertEqual(
            mirror.unwrap(text),
            "one two\n\n- item more\n- next\n\n| a |\n| b |\n\n# H\nbody\n\n```\nx\ny\n```\nhard  \nbreak\n",
        )

    def test_bare_file_names_become_code(self):
        text = "Every SKILL.md and run.sh, but not `a.md`, [b.md](x/b.md), https://c.io or v1.2.\n```\nd.md\n```\n"
        self.assertEqual(
            mirror.code_filenames(text),
            "Every `SKILL.md` and `run.sh`, but not `a.md`, [b.md](x/b.md), https://c.io or v1.2.\n```\nd.md\n```\n",
        )

    def test_banner_names_path_commit_and_overwrite(self):
        out = mirror.render(REPO, "docs/a.md", "# A\n", SHA, SERVER)
        self.assertTrue(out.startswith('<callout icon="🔁"'))
        self.assertIn(f"{SERVER}/{REPO}/commit/{SHA}", out)
        self.assertIn("overwritten on the next sync", out)


class ConfigTest(unittest.TestCase):
    raw = json.dumps({"areas": {"coilyco": "page-1"}, "repos": {REPO: "coilyco"}})

    def test_mapped_repo_resolves(self):
        self.assertEqual(mirror.load_config(self.raw, REPO), "page-1")

    def test_unmapped_repo_and_bad_json_fail(self):
        with self.assertRaisesRegex(mirror.MirrorError, "has no area"):
            mirror.load_config(self.raw, "coilyco/other")
        with self.assertRaisesRegex(mirror.MirrorError, "not JSON"):
            mirror.load_config("", REPO)

    def test_collect_docs_only_markdown(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "docs/sub").mkdir(parents=True)
            (root / "docs/a.md").write_text("a")
            (root / "docs/sub/b.md").write_text("b")
            (root / "docs/c.yaml").write_text("c")
            self.assertEqual(list(mirror.collect_docs(root, "docs")), ["docs/a.md", "docs/sub/b.md"])


class RetryTest(unittest.TestCase):
    def test_retries_rate_limit_then_fails_cleanly_on_client_error(self):
        responses = [
            urllib.error.HTTPError("u", 429, "slow", {"Retry-After": "0"}, io.BytesIO(b"")),
            urllib.error.HTTPError("u", 400, "bad", {}, io.BytesIO(b'{"code":"validation_error"}')),
        ]

        def opener(_req):
            raise responses.pop(0)

        notion = mirror.Notion("secret-token", opener=opener, sleep=lambda _s: None)
        with self.assertRaises(mirror.MirrorError) as ctx:
            notion.call("GET", "/blocks/x/children")
        self.assertIn("validation_error", str(ctx.exception))
        self.assertNotIn("secret-token", str(ctx.exception))

    def test_errors_never_print_notion_ids(self):
        page, integration = "0123abcd0123abcd0123abcd0123abcd", "0123abcd-0123-abcd-0123-abcd0123abcd"
        body = json.dumps({
            "code": "object_not_found",
            "message": f"Could not find block with ID: {integration}. Share it with your integration.",
            "additional_data": {"integration_id": integration},
        }).encode()

        def opener(_req):
            raise urllib.error.HTTPError("u", 404, "nf", {}, io.BytesIO(body))

        notion = mirror.Notion("t", opener=opener, sleep=lambda _s: None)
        with self.assertRaises(mirror.MirrorError) as ctx:
            notion.call("GET", f"/blocks/{page}/children?page_size=100")
        text = str(ctx.exception)
        self.assertIn("object_not_found", text)
        self.assertNotIn(page, text)
        self.assertNotIn(integration, text)
        self.assertNotIn("0123abcd", text)


if __name__ == "__main__":
    unittest.main()
