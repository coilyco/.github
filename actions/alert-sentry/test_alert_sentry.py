"""Tests for the Sentry CI alert reporter."""

from __future__ import annotations

import io
import json
import os
import unittest
import urllib.error
from contextlib import redirect_stderr, redirect_stdout
from email.message import Message
from unittest.mock import MagicMock, patch

import alert_sentry

DSN = "https://pubkey123@o1.ingest.example.test/4501"

RUNNER_ENV = {
    "SENTRY_DSN": DSN,
    "GITHUB_REPOSITORY": "owner/repo",
    "GITHUB_WORKFLOW": "ci",
    "GITHUB_RUN_ID": "51637",
    "GITHUB_RUN_NUMBER": "42",
    "GITHUB_JOB": "lint",
}

GENERIC_ENV = {
    "ALERT_SOURCE": "restic",
    "ALERT_MESSAGE": "restic-backup.service failed\n\nResult=exit-code",
    "ALERT_FINGERPRINT": "restic, restic-backup.service ,a-host",
    "ALERT_TAGS": "host=a-host, unit=restic-backup.service, malformed, =nokey",
}


def env(values: dict[str, str]):
    return patch.dict(os.environ, values, clear=True)


def event(values: dict[str, str]):
    with env(values):
        return alert_sentry.build_event()


def run_main(values: dict[str, str], opener: MagicMock) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with env(values), patch("urllib.request.build_opener", return_value=opener):
        with redirect_stdout(out), redirect_stderr(err):
            code = alert_sentry.main()
    return code, out.getvalue(), err.getvalue()


class RunLink(unittest.TestCase):
    def link(self, values: dict[str, str]) -> str:
        with env(values):
            return alert_sentry.run_url()

    def test_uses_the_run_id_never_the_run_number(self) -> None:
        self.assertEqual(self.link(RUNNER_ENV), "https://github.com/owner/repo/actions/runs/51637")
        number_only = {k: v for k, v in RUNNER_ENV.items() if k != "GITHUB_RUN_ID"}
        self.assertEqual(self.link(number_only), "?")

    def test_an_explicit_run_url_wins(self) -> None:
        self.assertEqual(self.link({"RUN_URL": "https://example.test/run/1"}), "https://example.test/run/1")

    def test_follows_the_runner_forge_unless_forge_url_says_otherwise(self) -> None:
        server = {**RUNNER_ENV, "GITHUB_SERVER_URL": "https://ghe.example.test"}
        self.assertTrue(self.link(server).startswith("https://ghe.example.test/owner/repo/"))
        forge = {**server, "FORGE_URL": "https://forge.example.test/"}
        self.assertTrue(self.link(forge).startswith("https://forge.example.test/owner/repo/"))


class Dsn(unittest.TestCase):
    def test_builds_the_envelope_endpoint(self) -> None:
        self.assertEqual(alert_sentry.parse_dsn(DSN), "https://o1.ingest.example.test/api/4501/envelope/")
        self.assertEqual(alert_sentry.parse_dsn("http://k@host:9000/sub/7"), "http://host:9000/sub/api/7/envelope/")

    def test_rejects_a_malformed_dsn(self) -> None:
        for bad in ("", "not-a-dsn", "ftp://k@host/1", "https://host/1", "https://k@host/"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                alert_sentry.parse_dsn(bad)


class Events(unittest.TestCase):
    def test_ci_event_has_a_stable_fingerprint(self) -> None:
        first, second = event(RUNNER_ENV), event(RUNNER_ENV)
        self.assertEqual(first["fingerprint"], ["owner/repo", "ci", "CI"])
        self.assertEqual(first["fingerprint"], second["fingerprint"])
        self.assertNotEqual(first["event_id"], second["event_id"])
        self.assertEqual(first["tags"]["ci"], "true")
        self.assertEqual(
            first["logentry"]["formatted"],
            "owner/repo CI failing\nworkflow: ci\nrun: https://github.com/owner/repo/actions/runs/51637",
        )

    def test_a_missing_field_is_named_and_a_long_tag_clipped(self) -> None:
        self.assertIn("workflow: ?", event({})["logentry"]["formatted"])
        self.assertEqual(len(event({"WORKFLOW": "w" * 500})["tags"]["workflow"]), alert_sentry.TAG_LIMIT)

    def test_alert_source_selects_the_generic_event(self) -> None:
        built = event({**RUNNER_ENV, **GENERIC_ENV})
        self.assertEqual(
            built["tags"],
            {"alert": "true", "source": "restic", "host": "a-host", "unit": "restic-backup.service"},
        )
        self.assertEqual(built["fingerprint"], ["restic", "restic-backup.service", "a-host"])
        self.assertEqual(built["environment"], "host")
        self.assertNotIn("extra", built)

    def test_generic_fingerprint_is_explicit_then_signature_then_title(self) -> None:
        titled = {"ALERT_SOURCE": "disk", "ALERT_MESSAGE": "disk critical\nbody"}
        self.assertEqual(event(titled)["fingerprint"], ["disk", "disk critical"])
        signed = {**titled, "ALERT_SIGNATURE": "rootfs"}
        self.assertEqual(event(signed)["fingerprint"], ["disk", "rootfs"])
        explicit = {**signed, "ALERT_FINGERPRINT": "disk,host,key"}
        self.assertEqual(event(explicit)["fingerprint"], ["disk", "host", "key"])

    def test_only_a_real_level_overrides_error(self) -> None:
        for raw, expected in (("warning", "warning"), ("info", "info"), ("bogus", "error"), ("", "error")):
            with self.subTest(raw=raw):
                self.assertEqual(event({**GENERIC_ENV, "ALERT_LEVEL": raw})["level"], expected)

    def test_envelope_declares_the_payload_length(self) -> None:
        built = event(RUNNER_ENV)
        header, item, payload, tail = alert_sentry.build_envelope(built, DSN).split(b"\n")
        self.assertEqual(tail, b"")
        self.assertEqual(json.loads(header)["dsn"], DSN)
        self.assertEqual(json.loads(item), {"type": "event", "length": len(payload)})
        self.assertEqual(json.loads(payload), built)


class Main(unittest.TestCase):
    def test_posts_one_envelope(self) -> None:
        opener = MagicMock()
        opener.open.return_value.__enter__.return_value.status = 200
        code, out, err = run_main(RUNNER_ENV, opener)
        self.assertEqual((code, err), (0, ""))
        request = opener.open.call_args.args[0]
        self.assertEqual(request.full_url, "https://o1.ingest.example.test/api/4501/envelope/")
        self.assertEqual(request.get_header("Content-type"), "application/x-sentry-envelope")
        self.assertIn("alert posted: 200", out)

    def test_fails_without_a_usable_dsn_and_never_echoes_it(self) -> None:
        code, _, err = run_main({}, MagicMock())
        self.assertEqual(code, 1)
        self.assertIn("SENTRY_DSN is not set", err)
        code, out, err = run_main({"SENTRY_DSN": "garbage-secretvalue"}, MagicMock())
        self.assertEqual(code, 1)
        self.assertNotIn("secretvalue", out + err)

    def test_names_a_rate_limit(self) -> None:
        headers = Message()
        headers["Retry-After"] = "60"
        opener = MagicMock()
        opener.open.side_effect = urllib.error.HTTPError("https://x.test/", 429, "Too Many", headers, None)
        code, _, err = run_main(RUNNER_ENV, opener)
        self.assertEqual(code, 1)
        self.assertIn("HTTP 429", err)
        self.assertIn("retry-after 60", err)

    def test_reports_a_network_failure_by_type_only(self) -> None:
        opener = MagicMock()
        opener.open.side_effect = urllib.error.URLError("boom pubkey123")
        code, _, err = run_main(RUNNER_ENV, opener)
        self.assertEqual((code, err.strip()), (1, "alert failed (URLError)"))


if __name__ == "__main__":
    unittest.main()
