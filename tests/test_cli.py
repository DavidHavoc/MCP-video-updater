import io
import json
import os
import subprocess
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

from social_upload_mcp import cli, sessions
from support import REPO_ROOT, TempDir, env_for


def run_cli(argv, env):
    out, err = io.StringIO(), io.StringIO()
    with mock.patch.dict(os.environ, env), redirect_stdout(out), redirect_stderr(err):
        code = cli.main(argv)
    return code, out.getvalue(), err.getvalue()


class ParserTests(unittest.TestCase):
    def test_parse_login(self):
        args = cli.build_parser().parse_args(["login", "tiktok", "--account", "brand"])
        self.assertEqual((args.command, args.platform, args.account), ("login", "tiktok", "brand"))
        self.assertIs(args.handler, cli.cmd_login)

    def test_default_account(self):
        args = cli.build_parser().parse_args(["check", "youtube"])
        self.assertEqual(args.account, "default")

    def test_rejects_unknown_platform(self):
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as ctx:
            cli.build_parser().parse_args(["login", "facebook"])
        self.assertEqual(ctx.exception.code, 2)

    def test_command_required(self):
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            cli.build_parser().parse_args([])


class CommandTests(unittest.TestCase):
    def setUp(self):
        self._tmp = TempDir()
        self.tmp = self._tmp.__enter__()
        self.env = env_for(self.tmp / "home", self.tmp / "no-upstream")

    def tearDown(self):
        self._tmp.__exit__(None, None, None)

    def test_login_refuses_non_tty(self):
        with mock.patch.object(cli, "_stdin_is_tty", return_value=False), \
                mock.patch.object(sessions, "login", side_effect=AssertionError("must not run")):
            code, out, err = run_cli(["login", "youtube"], self.env)
        self.assertEqual(code, 2)
        self.assertEqual(out, "")
        self.assertIn("interactive", err)

    def test_accounts_prints_json(self):
        path = self.tmp / "home" / "sessions" / "instagram" / "default.json"
        path.parent.mkdir(parents=True)
        path.write_text("{}")
        code, out, _ = run_cli(["accounts"], self.env)
        self.assertEqual(code, 0)
        data = json.loads(out)
        self.assertEqual([(a["platform"], a["account"]) for a in data], [("instagram", "default")])

    def test_check_missing_session_exit_1(self):
        code, out, _ = run_cli(["check", "tiktok"], self.env)
        self.assertEqual(code, 1)
        self.assertFalse(json.loads(out)["valid"])

    def test_invalid_account_name(self):
        code, out, _ = run_cli(["check", "youtube", "--account", "../x"], self.env)
        self.assertEqual(code, 1)
        self.assertIn("Invalid account name", json.loads(out)["error"])

    def test_doctor_reports_missing_upstream(self):
        code, out, _ = run_cli(["doctor"], self.env)
        report = json.loads(out)
        upstream_item = next(i for i in report["items"] if i["check"] == "upstream")
        self.assertEqual(upstream_item["level"], "error")
        self.assertIn("git submodule update --init", upstream_item["detail"])
        self.assertEqual(code, 1)
        self.assertFalse(report["ok"])
        levels = {i["level"] for i in report["items"]}
        self.assertTrue(levels <= {"ok", "warning", "error", "info"})


class ModuleEntryTests(unittest.TestCase):
    def test_python_dash_m(self):
        env = dict(os.environ, PYTHONPATH=str(REPO_ROOT / "src"))
        proc = subprocess.run(
            [sys.executable, "-m", "social_upload_mcp.cli", "--version"],
            capture_output=True, text=True, env=env, timeout=60, check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("0.1.0", proc.stdout)


if __name__ == "__main__":
    unittest.main()
