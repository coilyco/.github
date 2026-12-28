"""Tests for the outside probe and its name generator."""

from __future__ import annotations

import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import MagicMock, patch

import gen_names
import outside_probe

DSN = "https://pubkey123@o1.ingest.example.test/4501"
HOME = "203.0.113.7"


def no_sleep(_seconds: float) -> None:
    return None


class ProbeTests(unittest.TestCase):
    def setUp(self) -> None:
        resolver = patch("outside_probe.resolve", return_value=["8.8.8.8"])
        resolver.start()
        self.addCleanup(resolver.stop)

    def test_up_on_first_good_try_stops_retrying(self) -> None:
        check = MagicMock(return_value=(True, "200"))
        with redirect_stdout(io.StringIO()):
            result = outside_probe.probe("a.example.test", check, no_sleep)
        self.assertEqual(result, ("a.example.test", True, "200"))
        self.assertEqual(check.call_count, 1)

    def test_one_good_try_in_three_is_up(self) -> None:
        check = MagicMock(side_effect=[(False, "TimeoutError"), (False, "TimeoutError"), (True, "200")])
        with redirect_stdout(io.StringIO()):
            self.assertTrue(outside_probe.probe("a.example.test", check, no_sleep)[1])

    def test_down_only_when_every_try_failed(self) -> None:
        check = MagicMock(return_value=(False, "TimeoutError"))
        with redirect_stdout(io.StringIO()):
            result = outside_probe.probe("a.example.test", check, no_sleep)
        self.assertEqual(result, ("a.example.test", False, "TimeoutError"))
        self.assertEqual(check.call_count, outside_probe.TRIES)

    def test_attempt_judges_status_per_name(self) -> None:
        def answering(status: int) -> MagicMock:
            conn = MagicMock()
            conn.getresponse.return_value.status = status
            return conn

        strict = {"health.example.test": ("GET", "/healthz", None, {}, None)}
        cases = [
            ("health.example.test", 200, True),
            ("health.example.test", 404, False),
            ("other.example.test", 302, True),
            ("other.example.test", 404, True),
            ("other.example.test", 502, False),
        ]
        for name, status, want in cases:
            with patch("http.client.HTTPSConnection", return_value=answering(status)), patch.dict(outside_probe.STRICT, strict):
                self.assertEqual(outside_probe.attempt(name)[0], want, (name, status))

    def test_a_name_with_a_plain_port_is_probed_over_http_on_it(self) -> None:
        strict = {"game.example.test": ("GET", "/info", None, {}, 3001)}
        conn = MagicMock()
        conn.getresponse.return_value.status = 200
        with (
            patch("http.client.HTTPConnection", return_value=conn) as plain,
            patch("http.client.HTTPSConnection") as tls,
            patch.dict(outside_probe.STRICT, strict),
        ):
            ok, _ = outside_probe.attempt("game.example.test")
        self.assertTrue(ok)
        self.assertEqual(plain.call_args.args[:2], ("game.example.test", 3001))
        tls.assert_not_called()

    def test_attempt_reports_the_error_class_and_not_its_text(self) -> None:
        conn = MagicMock()
        conn.request.side_effect = OSError("connect to 203.0.113.7 timed out")
        with patch("http.client.HTTPSConnection", return_value=conn):
            ok, detail = outside_probe.attempt("a.example.test")
        self.assertEqual((ok, detail), (False, "OSError"))

    def test_seed_mcp_is_probed_with_the_initialize_post(self) -> None:
        conn = MagicMock()
        conn.getresponse.return_value.status = 200
        strict = {"mcp.example.test": ("POST", "/mcp", outside_probe.MCP_INIT, outside_probe.MCP_HEADERS, None)}
        with patch("http.client.HTTPSConnection", return_value=conn), patch.dict(outside_probe.STRICT, strict):
            outside_probe.attempt("mcp.example.test")
        method, path = conn.request.call_args.args[:2]
        self.assertEqual((method, path), ("POST", "/mcp"))
        self.assertIn("initialize", conn.request.call_args.kwargs["body"])


class ResolveTests(unittest.TestCase):
    def test_a_name_answered_with_a_non_public_address_fails_without_a_request(self) -> None:
        for address in ["10.1.2.3", "192.168.1.5", "100.64.3.3", "127.0.0.1", "169.254.1.1", "fd00::1", "::ffff:10.0.0.1"]:
            conn = MagicMock()
            with patch("outside_probe.resolve", return_value=["8.8.8.8", address]), patch("http.client.HTTPSConnection", return_value=conn):
                result = outside_probe.attempt("a.example.test")
            self.assertEqual(result, (False, "private"), address)
            conn.request.assert_not_called()

    def test_a_public_name_logs_its_class_and_never_the_address(self) -> None:
        conn = MagicMock()
        conn.getresponse.return_value.status = 200
        out = io.StringIO()
        with (
            patch("outside_probe.resolve", return_value=["8.8.8.8"]),
            patch("http.client.HTTPSConnection", return_value=conn),
            redirect_stdout(out),
        ):
            outside_probe.probe("a.example.test", outside_probe.attempt, no_sleep)
        self.assertIn("200 public", out.getvalue())
        self.assertNotIn("8.8.8.8", out.getvalue())

    def test_a_private_name_is_down_after_every_try_and_logs_only_its_class(self) -> None:
        out = io.StringIO()
        with patch("outside_probe.resolve", return_value=["10.9.8.7"]), redirect_stdout(out):
            result = outside_probe.probe("a.example.test", outside_probe.attempt, no_sleep)
        self.assertEqual(result, ("a.example.test", False, "private"))
        self.assertNotIn("10.9.8.7", out.getvalue())

    def test_the_alert_environment_comes_from_the_environment(self) -> None:
        post = MagicMock(return_value=True)
        with patch.dict(os.environ, {"PROBE_ENVIRONMENT": "off-site-cron"}), patch("alert_sentry.post", post):
            outside_probe.report([("a.example.test", "private")], DSN, "run")
        self.assertEqual(post.call_args.args[0]["environment"], "off-site-cron")


class EventTests(unittest.TestCase):
    def test_each_down_name_is_its_own_issue_tagged_alert(self) -> None:
        made = outside_probe.events([("a.example.test", "TimeoutError"), ("b.example.test", "502")], "run-url")
        self.assertEqual([e["fingerprint"] for e in made], [["outside-probe", "a.example.test"], ["outside-probe", "b.example.test"]])
        for event in made:
            self.assertEqual(event["tags"]["alert"], "true")
            self.assertEqual(event["tags"]["source"], "outside-probe")
            self.assertEqual(event["level"], "error")
            self.assertNotEqual(event["tags"]["source"], "ci")

    def test_many_down_names_collapse_into_one_event(self) -> None:
        down = [(f"n{i}.example.test", "TimeoutError") for i in range(outside_probe.SEPARATE_ALERTS + 1)]
        made = outside_probe.events(down, "run-url")
        self.assertEqual(len(made), 1)
        self.assertEqual(made[0]["fingerprint"], ["outside-probe", "many"])
        self.assertIn("n0.example.test", made[0]["logentry"]["formatted"])

    def test_first_line_holds_no_live_value(self) -> None:
        first = outside_probe.events([("a.example.test", "TimeoutError")], "run-url")[0]["logentry"]["formatted"].splitlines()[0]
        self.assertEqual(first, "outside probe: a.example.test unreachable")


class MainTests(unittest.TestCase):
    def run_main(self, env: dict[str, str], results: list[tuple[str, bool, str]], posted: bool = True) -> tuple[int, MagicMock]:
        post = MagicMock(return_value=posted)
        with tempfile.TemporaryDirectory() as tmp:
            names = Path(tmp) / "names.txt"
            names.write_text("# header\na.example.test\nb.example.test  # trailing\n")
            with (
                patch.dict(os.environ, env, clear=True),
                patch.object(outside_probe, "NAMES", names),
                patch("outside_probe.probe", side_effect=results),
                patch("alert_sentry.post", post),
                redirect_stdout(io.StringIO()),
                redirect_stderr(io.StringIO()),
            ):
                code = outside_probe.main()
        return code, post

    def test_missing_dsn_fails_loudly(self) -> None:
        code, post = self.run_main({}, [])
        self.assertEqual(code, 2)
        post.assert_not_called()

    def test_all_up_sends_nothing(self) -> None:
        up = [("a.example.test", True, "200"), ("b.example.test", True, "302")]
        code, post = self.run_main({"SENTRY_DSN": DSN}, up)
        self.assertEqual(code, 0)
        post.assert_not_called()

    def test_a_down_name_posts_one_event_and_exits_clean(self) -> None:
        results = [("a.example.test", False, "TimeoutError"), ("b.example.test", True, "200")]
        code, post = self.run_main({"SENTRY_DSN": DSN}, results)
        self.assertEqual(code, 0)
        self.assertEqual(post.call_count, 1)

    def test_a_rejected_alert_fails_the_run(self) -> None:
        code, _ = self.run_main({"SENTRY_DSN": DSN}, [("a.example.test", False, "TimeoutError"), ("b.example.test", True, "200")], posted=False)
        self.assertEqual(code, 1)


class NamesFileTests(unittest.TestCase):
    def test_load_names_skips_comments_and_adds_extras(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "names.txt"
            path.write_text("# c\nb.example.test\n\na.example.test # x\n")
            self.assertEqual(outside_probe.load_names("c.example.test", path), ["a.example.test", "b.example.test", "c.example.test"])

    def test_load_names_rejects_what_is_not_a_host_name(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "names.txt"
            path.write_text("a.example.test\n")
            for bad in ("http://x.example.test", "x.example.test/path", "a b", "-x.example.test", "localhost"):
                with self.assertRaises(ValueError, msg=bad):
                    outside_probe.load_names(bad.replace(" ", "\n") if " " in bad else bad, path)

    def test_the_committed_names_file_is_well_formed(self) -> None:
        names = outside_probe.load_names()
        self.assertGreater(len(names), 0)


class GeneratorTests(unittest.TestCase):
    def test_route53_keeps_only_a_records_at_home(self) -> None:
        export = {
            "ResourceRecordSets": [
                {"Name": "eco.example.test.", "Type": "A", "TTL": 60, "ResourceRecords": [{"Value": HOME}]},
                {"Name": "other.example.test.", "Type": "A", "TTL": 60, "ResourceRecords": [{"Value": "198.51.100.1"}]},
                {"Name": "txt.example.test.", "Type": "TXT", "TTL": 60, "ResourceRecords": [{"Value": HOME}]},
                {"Name": "alias.example.test.", "Type": "A", "AliasTarget": {"DNSName": "d.cloudfront.net."}},
                {"Name": "\\052.example.test.", "Type": "A", "TTL": 60, "ResourceRecords": [{"Value": HOME}]},
            ]
        }
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "zone.json"
            path.write_text(json.dumps(export))
            self.assertEqual(gen_names.route53_names(path, HOME), {"eco.example.test"})

    def test_candidates_split_into_home_and_not_home(self) -> None:
        answers = {"a.example.test": [HOME], "b.example.test": ["198.51.100.1"], "c.example.test": []}
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "c.txt"
            path.write_text("a.example.test\nb.example.test # note\nc.example.test\n\n")
            kept, dropped = gen_names.candidate_names(path, HOME, lambda name: answers[name])
        self.assertEqual((kept, dropped), ({"a.example.test"}, {"b.example.test", "c.example.test"}))

    def test_main_leaves_out_the_excluded_names(self) -> None:
        export = {
            "ResourceRecordSets": [
                {"Name": "keep.example.test.", "Type": "A", "ResourceRecords": [{"Value": HOME}]},
                {"Name": "gone.example.test.", "Type": "A", "ResourceRecords": [{"Value": HOME}]},
            ]
        }
        with tempfile.TemporaryDirectory() as tmp:
            zone, out = Path(tmp) / "zone.json", Path(tmp) / "names.txt"
            zone.write_text(json.dumps(export))
            with (
                patch.dict(os.environ, {"HOME_PUBLIC_IP": HOME}, clear=True),
                patch.object(gen_names, "EXCLUDE", {"gone.example.test"}),
                redirect_stdout(io.StringIO()),
            ):
                gen_names.main(["--route53", str(zone), "--out", str(out)])
            text = out.read_text()
        self.assertIn("keep.example.test\n", text)
        self.assertNotIn("gone.example.test", text)

    def test_an_unreadable_home_address_exits_without_echoing_it(self) -> None:
        with patch.dict(os.environ, {"HOME_PUBLIC_IP": "not-an-address-secret"}, clear=True):
            with self.assertRaises(SystemExit) as caught:
                gen_names.home_ip()
        self.assertNotIn("secret", str(caught.exception))

    def test_main_writes_names_and_never_the_address(self) -> None:
        export = {"ResourceRecordSets": [{"Name": "eco.example.test.", "Type": "A", "ResourceRecords": [{"Value": HOME}]}]}
        with tempfile.TemporaryDirectory() as tmp:
            zone, out = Path(tmp) / "zone.json", Path(tmp) / "names.txt"
            zone.write_text(json.dumps(export))
            stdout = io.StringIO()
            with patch.dict(os.environ, {"HOME_PUBLIC_IP": HOME}, clear=True), redirect_stdout(stdout):
                code = gen_names.main(["--route53", str(zone), "--out", str(out)])
            text = out.read_text()
        self.assertEqual(code, 0)
        self.assertIn("eco.example.test\n", text)
        self.assertNotIn(HOME, text + stdout.getvalue())


if __name__ == "__main__":
    unittest.main()
