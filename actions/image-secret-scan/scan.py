#!/usr/bin/env python3
"""Secret scan of a container image's layers and config. See docs/image-secret-scan.md."""

import base64
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.error
import urllib.parse
import urllib.request

REGISTRY = "ghcr.io"
OWNER = "coilyco"
ACCEPT = ", ".join(
    [
        "application/vnd.oci.image.index.v1+json",
        "application/vnd.oci.image.manifest.v1+json",
        "application/vnd.docker.distribution.manifest.list.v2+json",
        "application/vnd.docker.distribution.manifest.v2+json",
    ]
)
CONFIG_PATH = "image config (env, history, labels)"
DOCUMENT_PATH = "attestation document"


class ScanError(Exception):
    """The scan is incomplete, which fails the run the same as a finding."""


def extract(tar_path, dest):
    """Write a layer's regular files under dest. Links and devices carry no bytes."""
    root = os.path.realpath(dest)
    try:
        with tarfile.open(tar_path, "r:*") as tar:
            for member in tar:
                if not member.isfile():
                    continue
                name = os.path.normpath("/" + member.name).lstrip("/")
                target = os.path.join(root, name)
                os.makedirs(os.path.dirname(target), exist_ok=True)
                with tar.extractfile(member) as source, open(target, "wb") as out:
                    shutil.copyfileobj(source, out)
    except (tarfile.TarError, OSError) as error:
        raise ScanError(f"could not unpack a layer: {type(error).__name__}") from None


def trufflehog(directory):
    """Run trufflehog and keep only the verdict, detector and path of each result."""
    command = [
        os.environ.get("TRUFFLEHOG", "trufflehog"),
        "filesystem",
        directory,
        "--json",
        "--no-update",
        "--results=verified,unknown,unverified",
    ]
    run = subprocess.run(command, capture_output=True, check=False)
    if run.returncode != 0:
        # stderr is withheld: these logs are public.
        raise ScanError(f"trufflehog exited {run.returncode}")
    found = set()
    for line in run.stdout.splitlines():
        try:
            result = json.loads(line)
        except ValueError:
            continue
        if "DetectorName" not in result:
            continue
        verdict = "unverified"
        if result.get("Verified"):
            verdict = "VERIFIED"
        elif result.get("VerificationError"):
            verdict = "unknown"
        data = result.get("SourceMetadata", {}).get("Data", {})
        path = data.get("Filesystem", {}).get("file", "")
        found.add((verdict, result["DetectorName"], os.path.relpath(path, directory)))
    return found


def scan_blob(kind, blob_path, work):
    """Scan one layer tarball, or a config or attestation document."""
    directory = tempfile.mkdtemp(dir=work)
    try:
        if kind != "layer":
            shutil.copyfile(blob_path, os.path.join(directory, f"{kind}.json"))
            label = CONFIG_PATH if kind == "config" else DOCUMENT_PATH
            return {(v, d, label) for v, d, _ in trufflehog(directory)}
        extract(blob_path, directory)
        return {(v, d, "/" + p) for v, d, p in trufflehog(directory)}
    finally:
        shutil.rmtree(directory, ignore_errors=True)


def local_blobs(image, work):
    """Yield the config and layers of an image in the local Docker daemon."""
    archive = os.path.join(work, "image.tar")
    if subprocess.run(["docker", "save", "-o", archive, image], check=False).returncode:
        raise ScanError("docker save failed")
    unpacked = os.path.join(work, "saved")
    extract(archive, unpacked)
    os.remove(archive)
    with open(os.path.join(unpacked, "manifest.json"), encoding="utf-8") as handle:
        for entry in json.load(handle):
            yield "config", entry["Config"], os.path.join(unpacked, entry["Config"])
            for layer in entry["Layers"]:
                yield "layer", layer, os.path.join(unpacked, layer)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """Blob URLs redirect to storage, which must not receive the registry token."""

    def redirect_request(self, *args, **kwargs):
        return None


class Registry:
    def __init__(self, package, token):
        self.base = f"https://{REGISTRY}/v2/{OWNER}/{package}"
        scope = urllib.parse.quote(f"repository:{OWNER}/{package}:pull")
        basic = base64_pair("x-access-token", token)
        url = f"https://{REGISTRY}/token?service={REGISTRY}&scope={scope}"
        with self.open(url, {"Authorization": f"Basic {basic}"}) as response:
            self.token = json.load(response)["token"]

    def open(self, url, headers):
        opener = urllib.request.build_opener(NoRedirect)
        try:
            return opener.open(urllib.request.Request(url, headers=headers), timeout=300)
        except urllib.error.HTTPError as error:
            if error.code in (301, 302, 303, 307, 308):
                return urllib.request.urlopen(error.headers["Location"], timeout=300)
            raise ScanError(f"registry answered {error.code}") from None
        except urllib.error.URLError:
            raise ScanError("registry unreachable") from None

    def get(self, path):
        headers = {"Authorization": f"Bearer {self.token}", "Accept": ACCEPT}
        return self.open(self.base + path, headers)

    def tags(self):
        tags, path = [], "/tags/list?n=100"
        while path:
            with self.get(path) as response:
                tags += json.load(response).get("tags") or []
                link = response.headers.get("Link", "")
            path = ""
            if 'rel="next"' in link:
                path = link[link.index("<") + 1 : link.index(">")].split(f"/{OWNER}/", 1)[1]
                path = "/" + path.split("/", 1)[1]
        return tags

    def manifest(self, reference):
        with self.get(f"/manifests/{reference}") as response:
            return json.load(response)

    def blob(self, digest, work):
        path = os.path.join(work, "blob")
        seen = hashlib.sha256()
        with self.get(f"/blobs/{digest}") as response, open(path, "wb") as out:
            while chunk := response.read(1 << 20):
                seen.update(chunk)
                out.write(chunk)
        if f"sha256:{seen.hexdigest()}" != digest:
            raise ScanError("a blob did not match its digest")
        return path


def base64_pair(user, password):
    return base64.b64encode(f"{user}:{password}".encode()).decode()


def version_digests(package, token):
    """Every version the packages API lists, untagged ones included. None if refused."""
    url = f"https://api.github.com/orgs/{OWNER}/packages/container/{package}/versions"
    digests, page = [], 1
    while True:
        headers = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"}
        request = urllib.request.Request(f"{url}?per_page=100&page={page}", headers=headers)
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                batch = json.load(response)
        except urllib.error.URLError:
            return None
        digests += [version["name"] for version in batch]
        if len(batch) < 100:
            return digests
        page += 1


def published_blobs(registry, references, work):
    """Yield each distinct config and layer behind the given tags or digests, once."""
    pending, done = list(references), set()
    while pending:
        reference = pending.pop()
        manifest = registry.manifest(reference)
        if "manifests" in manifest:
            pending += [child["digest"] for child in manifest["manifests"]]
            continue
        blobs = [("config", manifest["config"]["digest"])]
        for layer in manifest["layers"]:
            kind = "layer" if "tar" in layer.get("mediaType", "") else "document"
            blobs.append((kind, layer["digest"]))
        for kind, digest in blobs:
            if digest in done:
                continue
            done.add(digest)
            yield kind, digest, registry.blob(digest, work)


def report(blobs, work, out=sys.stdout):
    """Scan every blob, print one line per finding, and return the exit code."""
    findings, scanned, errors = set(), 0, []
    try:
        for kind, name, path in blobs:
            try:
                findings |= scan_blob(kind, path, work)
                scanned += 1
            except ScanError as error:
                errors.append(f"{name[:19]}: {error}")
    except ScanError as error:
        errors.append(str(error))
    for verdict, detector, path in sorted(findings):
        print(f"finding: {verdict} // {detector} // {path}", file=out)
    for error in errors:
        print(f"incomplete: {error}", file=out)
    verified = sum(1 for finding in findings if finding[0] == "VERIFIED")
    print(
        f"scanned {scanned} blobs // {verified} verified // {len(findings) - verified} other "
        f"// {len(errors)} incomplete",
        file=out,
    )
    if verified or errors or not scanned:
        return 1
    print("result: no verified secret", file=out)
    return 0


def main(argv):
    if len(argv) != 2 or argv[0] not in ("local", "published"):
        print("usage: scan.py local <image> | published <package>", file=sys.stderr)
        return 2
    mode, target = argv
    with tempfile.TemporaryDirectory() as work:
        if mode == "local":
            return report(local_blobs(target, work), work)
        token = os.environ["GITHUB_TOKEN"]
        try:
            registry = Registry(target, token)
            tags = registry.tags()
        except ScanError as error:
            print(f"incomplete: {error}")
            return 1
        versions = version_digests(target, token)
        coverage = "every listed version" if versions else "tags only, untagged not covered"
        print(f"{target}: {len(tags)} tags, {len(versions or [])} versions // {coverage}")
        return report(published_blobs(registry, tags + (versions or []), work), work)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
