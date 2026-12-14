"""Drives scan.py with a stub trufflehog, so no real secret or registry is needed."""

import io
import json
import os
import tarfile
import tempfile
import unittest

import scan

SECRET = "not-a-real-value-that-must-never-print"

STUB = """#!/usr/bin/env python3
import json, os, sys
root = sys.argv[2]
for base, _, names in os.walk(root):
    for name in names:
        text = open(os.path.join(base, name), errors="replace").read()
        if "boom" in text:
            sys.exit(3)
        for marker, verified in (("LIVE", True), ("DEAD", False)):
            if marker in text:
                print(json.dumps({"DetectorName": "Demo", "Verified": verified, "Raw": "%s",
                    "SourceMetadata": {"Data": {"Filesystem": {"file": os.path.join(base, name)}}}}))
""" % SECRET


class ReportTest(unittest.TestCase):
    def setUp(self):
        self.work = tempfile.mkdtemp()
        stub = os.path.join(self.work, "trufflehog")
        with open(stub, "w", encoding="utf-8") as handle:
            handle.write(STUB)
        os.chmod(stub, 0o755)
        os.environ["TRUFFLEHOG"] = stub

    def layer(self, files):
        path = tempfile.mktemp(dir=self.work)
        with tarfile.open(path, "w:gz") as tar:
            for name, text in files.items():
                info = tarfile.TarInfo(name)
                info.size = len(text)
                tar.addfile(info, io.BytesIO(text.encode()))
        return ("layer", "sha256:layer", path)

    def run_report(self, blobs):
        out = io.StringIO()
        return scan.report(blobs, self.work, out), out.getvalue()

    def test_verified_finding_fails_and_prints_type_and_path_only(self):
        code, out = self.run_report([self.layer({"app/.env": "LIVE"})])
        self.assertEqual(code, 1)
        self.assertIn("finding: VERIFIED // Demo // /app/.env", out)
        self.assertNotIn(SECRET, out)

    def test_unverified_finding_is_reported_and_passes(self):
        code, out = self.run_report([self.layer({"app/uv.lock": "DEAD"})])
        self.assertEqual(code, 0)
        self.assertIn("finding: unverified // Demo // /app/uv.lock", out)

    def test_config_is_scanned(self):
        path = os.path.join(self.work, "cfg")
        with open(path, "w", encoding="utf-8") as handle:
            json.dump({"config": {"Env": ["TOKEN=LIVE"]}}, handle)
        code, out = self.run_report([("config", "sha256:cfg", path)])
        self.assertEqual(code, 1)
        self.assertIn(scan.CONFIG_PATH, out)

    def test_published_versions_scan_each_blob_once_and_attestations_as_documents(self):
        seen = []

        class Fake:
            def manifest(self, reference):
                layers = {"img": "vnd.oci.image.layer.v1.tar+gzip", "att": "vnd.in-toto+json"}
                if reference in ("a", "b"):
                    return {"manifests": [{"digest": "img"}, {"digest": "att"}]}
                entry = {"digest": f"blob-{reference}", "mediaType": layers[reference]}
                return {"config": {"digest": "cfg"}, "layers": [entry]}

            def blob(self, digest, work):
                seen.append(digest)
                return digest

        kinds = sorted(k for k, _, _ in scan.published_blobs(Fake(), ["a", "b"], self.work))
        self.assertEqual(kinds, ["config", "document", "layer"])
        self.assertEqual(sorted(seen), ["blob-att", "blob-img", "cfg"])

    def test_a_path_cannot_escape_the_scan_directory(self):
        code, out = self.run_report([self.layer({"../../escape": "DEAD"})])
        self.assertEqual(code, 0)
        self.assertIn("// /escape", out)

    def test_scanner_failure_is_never_a_pass(self):
        code, out = self.run_report([self.layer({"app/x": "boom"})])
        self.assertEqual(code, 1)
        self.assertIn("incomplete", out)
        self.assertNotIn("no verified secret", out)

    def test_nothing_scanned_is_never_a_pass(self):
        self.assertEqual(self.run_report([])[0], 1)


if __name__ == "__main__":
    unittest.main()
