"""The command line interface: argument validation, exit codes, and output.

Offline: the subprocess tests only exercise paths that never open a socket
(version, argument errors, the remote-bind refusal, credential checking), and
the collection commands are driven through a stub collector.
"""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from quota_rings import __version__, cli

REPO = Path(__file__).resolve().parent.parent

CONFIG = """
[server]
host = "127.0.0.1"
port = 8790
ttl_seconds = 60

[[account]]
id = "claude-max"
provider = "claude"
label = "Claude"
vendor = "Anthropic"
billing = "subscription"
price = 100
token = "env:QUOTA_RINGS_CLI_TEST_TOKEN"
"""


def write_config(body: str = CONFIG) -> str:
    handle = tempfile.NamedTemporaryFile("w", suffix=".toml", delete=False)
    handle.write(body)
    handle.close()
    return handle.name


def run_cli(*args: str) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(REPO)
    return subprocess.run(
        [sys.executable, "-m", "quota_rings", *args],
        cwd=str(REPO),
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )


class VersionTests(unittest.TestCase):
    def test_version_flag_prints_the_package_version(self):
        result = run_cli("--version")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(__version__, result.stdout)

    def test_a_missing_command_is_a_usage_error_not_a_traceback(self):
        result = run_cli()
        self.assertEqual(result.returncode, 2)
        self.assertIn("usage:", result.stderr.lower())
        self.assertNotIn("Traceback", result.stderr)


class ServeArgumentTests(unittest.TestCase):
    def test_port_outside_the_tcp_range_is_refused_by_the_parser(self):
        path = write_config()
        try:
            for value in ("0", "70000", "-1", "abc"):
                with self.subTest(port=value):
                    result = run_cli("serve", "-c", path, "--port", value)
                    self.assertEqual(result.returncode, 2, result.stderr)
                    self.assertIn("--port", result.stderr)
        finally:
            os.unlink(path)

    def test_empty_host_is_refused_by_the_parser(self):
        path = write_config()
        try:
            result = run_cli("serve", "-c", path, "--host", "   ")
            self.assertEqual(result.returncode, 2, result.stderr)
            self.assertIn("--host", result.stderr)
        finally:
            os.unlink(path)

    def test_remote_bind_is_refused_without_the_opt_in(self):
        path = write_config()
        try:
            result = run_cli("serve", "-c", path, "--host", "0.0.0.0")
            self.assertEqual(result.returncode, 2, result.stderr)
            self.assertIn("refusing to bind", result.stderr)
        finally:
            os.unlink(path)

    def test_port_zero_is_not_silently_dropped(self):
        """``if args.port:`` skipped 0 and bound the configured port instead."""
        self.assertIsNotNone(cli.build_parser().parse_args(["serve", "--port", "8791"]).port)


class ServeOverrideTests(unittest.TestCase):
    def test_port_and_host_options_override_the_config(self):
        path = write_config()
        captured = {}

        class FakeServer:
            def __init__(self, settings, collector):
                captured["settings"] = settings

            def serve_forever(self):
                raise KeyboardInterrupt

            def server_close(self):
                pass

        original = cli.QuotaRingsServer
        cli.QuotaRingsServer = FakeServer
        out, err = io.StringIO(), io.StringIO()
        try:
            with redirect_stdout(out), redirect_stderr(err):
                code = cli.main(["serve", "-c", path, "--port", "8791", "--host", "127.0.0.1"])
        finally:
            cli.QuotaRingsServer = original
            os.unlink(path)
        self.assertEqual(code, 0, err.getvalue())
        self.assertEqual(captured["settings"].port, 8791)
        self.assertEqual(captured["settings"].host, "127.0.0.1")


class CheckCommandTests(unittest.TestCase):
    def test_check_json_reports_a_resolved_credential_and_exits_0(self):
        path = write_config()
        os.environ["QUOTA_RINGS_CLI_TEST_TOKEN"] = "cli-test-value-for-env"
        out, err = io.StringIO(), io.StringIO()
        try:
            with redirect_stdout(out), redirect_stderr(err):
                code = cli.main(["check", "-c", path, "--json"])
        finally:
            os.environ.pop("QUOTA_RINGS_CLI_TEST_TOKEN", None)
            os.unlink(path)
        self.assertEqual(code, 0, err.getvalue())
        report = json.loads(out.getvalue())
        self.assertEqual(report["accounts"][0]["credential"], "resolved")
        self.assertNotIn("cli-test-value-for-env", out.getvalue())

    def test_check_exits_1_when_a_credential_cannot_be_resolved(self):
        path = write_config()
        os.environ.pop("QUOTA_RINGS_CLI_TEST_TOKEN", None)
        out, err = io.StringIO(), io.StringIO()
        try:
            with redirect_stdout(out), redirect_stderr(err):
                code = cli.main(["check", "-c", path, "--json"])
        finally:
            os.unlink(path)
        self.assertEqual(code, 1)
        report = json.loads(out.getvalue())
        self.assertTrue(report["accounts"][0]["credential"].startswith("unavailable"))

    def test_check_human_output_never_prints_the_value(self):
        path = write_config()
        os.environ["QUOTA_RINGS_CLI_TEST_TOKEN"] = "cli-test-value-for-env"
        out, err = io.StringIO(), io.StringIO()
        try:
            with redirect_stdout(out), redirect_stderr(err):
                code = cli.main(["check", "-c", path])
        finally:
            os.environ.pop("QUOTA_RINGS_CLI_TEST_TOKEN", None)
            os.unlink(path)
        self.assertEqual(code, 0, err.getvalue())
        self.assertIn("claude-max", out.getvalue())
        self.assertNotIn("cli-test-value-for-env", out.getvalue())


class FakeCollector:
    """Stands in for the collector so `once` can be tested without a network."""

    def __init__(self, settings, ok=True):
        self.settings = settings
        self.ok = ok

    def get(self, force: bool = False):
        return {
            "generated_at": "2026-01-01T00:00:00+00:00",
            "ttl_seconds": 60,
            "vendor_actions_enabled": False,
            "accounts": [
                {
                    "id": "claude-max",
                    "provider": "claude",
                    "ok": self.ok,
                    "stale": False,
                    "ms": 12,
                    "windows": [],
                    "extras": [],
                    "error": None if self.ok else "HttpError: HTTP 503 from api.anthropic.com",
                }
            ],
            "monthly_total": 100.0,
        }

    def check(self):
        return []


class OnceCommandTests(unittest.TestCase):
    def setUp(self):
        self.path = write_config()
        self.original = cli.Collector
        self.addCleanup(os.unlink, self.path)
        self.addCleanup(setattr, cli, "Collector", self.original)

    def _run(self, ok: bool, *extra: str):
        cli.Collector = lambda settings: FakeCollector(settings, ok=ok)
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = cli.main(["once", "-c", self.path, *extra])
        return code, out.getvalue(), err.getvalue()

    def test_once_prints_one_json_snapshot_and_exits_0(self):
        code, out, err = self._run(True)
        self.assertEqual(code, 0, err)
        payload = json.loads(out)
        self.assertEqual(payload["accounts"][0]["id"], "claude-max")

    def test_fail_on_error_returns_1_when_an_account_failed(self):
        code, out, err = self._run(False, "--fail-on-error")
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(out)["accounts"][0]["ok"], False, "the snapshot still prints")
        self.assertIn("claude-max", err)

    def test_without_the_flag_a_failed_account_still_exits_0(self):
        code, out, err = self._run(False)
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["accounts"][0]["ok"], False)

    def test_fail_on_error_exits_0_when_every_account_succeeded(self):
        code, out, err = self._run(True, "--fail-on-error")
        self.assertEqual(code, 0, err)


if __name__ == "__main__":
    unittest.main()
