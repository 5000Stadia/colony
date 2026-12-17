import argparse
from contextlib import ExitStack, redirect_stdout
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from colony import board, cli, handover, hosted_setup, providers


class SetupLinksTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        env = patch.dict(os.environ, COLONY_BOARD_HOME=str(self.base / "board"),
                         CLAUDE_CONFIG_DIR=str(self.base / "claude"))
        env.start()
        self.addCleanup(env.stop)

    def start(self, installed):
        args = argparse.Namespace(foreground=False, port=8877, lan=False, local=False)
        with ExitStack() as stack:
            stack.enter_context(patch.object(providers, "installed", lambda p: providers.key(p) in installed))
            for key in installed:
                cls = type(providers.get(key))
                stack.enter_context(patch.object(cls, "signed_in", return_value=True))
                stack.enter_context(patch.object(cls, "answers", return_value=dict(ok=True)))
            stack.enter_context(patch.object(cli.subprocess, "run", return_value=subprocess.CompletedProcess([], 1)))
            stack.enter_context(patch.object(cli.sys.stdin, "isatty", return_value=False))
            stack.enter_context(patch.object(handover, "started", return_value=False))
            stack.enter_context(patch.object(cli, "_free", return_value=True))
            stack.enter_context(patch.object(cli, "_launch", return_value=False))
            stack.enter_context(redirect_stdout(io.StringIO()))
            self.assertEqual(cli.cmd_board(args), 1, "stop before launching a server")

    def assert_program_settled(self, key):
        self.assertEqual(board.registry()["settings"]["provider"], key)

    def test_only_codex_is_settled_at_start(self):
        self.start(["codex"])
        self.assert_program_settled("codex")

    def test_only_claude_is_settled_at_start(self):
        self.start(["claude"])
        self.assert_program_settled("claude")

    def test_both_installed_settle_on_the_default_with_no_terminal_to_ask(self):
        self.start(["claude", "codex"])
        self.assert_program_settled("claude")


    def test_hosted_check_is_optional_once_and_does_not_change_startup_or_restore(self):
        with patch.object(hosted_setup, "report", return_value="Hosted sign-ins are off.") as check, \
                patch.object(cli.subprocess, "run", return_value=subprocess.CompletedProcess([], 1)), \
                patch.object(cli, "first_program", return_value=("codex", [])), \
                patch.object(board, "settle_provider"), patch.object(cli, "_free", return_value=True), \
                patch.object(cli, "_launch", return_value=True) as launch, patch.object(board, "urls", return_value=[]), \
                patch.object(handover, "started", side_effect=[False, True, False]), redirect_stdout(io.StringIO()) as out:
            self.assertEqual(cli.main(["board", "--check-hosted"]), 0)
            self.assertIn("Hosted sign-ins are off", out.getvalue())
            self.assertNotIn("--check-hosted", (board.home() / "server.json").read_text())
            self.assertEqual(cli.main(["board", "--check-hosted"]), 0)
            self.assertIn("restored from a copy", out.getvalue())
            self.assertEqual(cli.main(["board"]), 0)
            self.assertEqual(check.call_count, 2)
            self.assertEqual(launch.call_count, 3)

    def test_deployment_check_reports_admin_rule_without_printing_policy_or_asking_for_a_password(self):
        policy = b"private policy data\n    (ALL : ALL) ALL\n    (ALL) NOPASSWD: ALL\n"
        with patch.object(hosted_setup.sys, "platform", "linux"), patch.object(os, "geteuid", return_value=1000), \
                patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 0, policy)) as run, \
                redirect_stdout(io.StringIO()) as out:
            self.assertEqual(cli.main(["doctor", "--hosted"]), 1)
            self.assertIn("without a password", out.getvalue())
            self.assertNotIn("private policy", out.getvalue())
            self.assertEqual(run.call_args.args[0], ["/usr/bin/sudo", "-n", "-l"])
            self.assertEqual(run.call_args.kwargs["stdin"], subprocess.DEVNULL)
            self.assertFalse(board.home().exists())

    def test_unknown_platform_missing_permissions_and_negative_results_never_clear_the_host(self):
        with patch.object(subprocess, "run") as run, patch.object(os, "geteuid", return_value=0) as uid, \
                patch.object(hosted_setup.sys, "platform", "linux"):
            self.assertIn("already has administrator", hosted_setup.report())
            with patch.object(hosted_setup.sys, "platform", "win32"):
                self.assertIn("no verified", hosted_setup.report())
            run.assert_not_called()
            uid.return_value = 1000
            for result in (FileNotFoundError(), subprocess.TimeoutExpired("sudo", 3),
                           subprocess.CompletedProcess([], 1), subprocess.CompletedProcess([], 0, b"(ALL) ALL")):
                run.side_effect = [result]
                message = hosted_setup.report()
                self.assertIn("Hosted sign-ins are off", message)
                self.assertNotIn("has a rule", message)


if __name__ == "__main__":
    unittest.main()
