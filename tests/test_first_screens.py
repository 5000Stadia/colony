"""Live and gated (COLONY_LIVE_PROGRAM=1; skipped in the ordinary suite): the installed Claude Code, started as a
new machine meets it (a fresh home holding only its sign-in), shows first screens colony reads. Each start-up question
is told as a question and answered as the watcher would, down to an empty typing box that is not taken for a draft.

Why: on 2026-11-21 a newcomer test found two of these screens redrawn by the program (its permission-mode warning
unnumbered, its greyed hint under the cursor's block). Colony read the first as idle and the second as something
half-typed, so a new machine's first agent never spoke. Neither shows on a machine that answered them long ago.
No prompt is sent: it costs no tokens. Run it after the program updates.
"""
import os
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from colony import providers, room


@unittest.skipUnless(os.environ.get("COLONY_LIVE_PROGRAM") == "1" and shutil.which("tmux") and room.bwrap(),
                     "starts the installed program in a fresh home: COLONY_LIVE_PROGRAM=1, with tmux and bubblewrap")
class FirstScreensTest(unittest.TestCase):
    def test_claude_code_on_a_new_machine_comes_to_an_empty_box(self):
        claude = providers.PROVIDERS["claude"]
        tmp = tempfile.mkdtemp(prefix="cfs", dir="/tmp")              # short: a socket's path has a limit
        self.addCleanup(shutil.rmtree, tmp, True)
        own = patch.dict(os.environ, COLONY_BOARD_HOME=f"{tmp}/colony")   # no long-lived token: the sign-in's own file
        own.start()
        self.addCleanup(own.stop)
        home = Path(tmp) / "home"
        (home / ".claude").mkdir(parents=True)
        (home / ".claude.json").write_text('{"hasCompletedOnboarding": true, "theme": "dark"}')   # signed in before
        env, files = claude.room_login()
        for _, rel in files:
            (home / rel).touch()
        args = room.sandbox_args(room.bwrap(), home, claude.program, files, dict(env, TERM="xterm-256color"))
        tmux = ["tmux", "-S", f"{tmp}/s"]
        program = os.path.realpath(shutil.which(claude.program))      # by its path, as the room runs it
        subprocess.run([*tmux, "new-session", "-d", "-x", "120", "-y", "40", "--", *args, program,
                        "--permission-mode", "bypassPermissions"], check=True)
        self.addCleanup(subprocess.run, [*tmux, "kill-server"], capture_output=True)
        shot = lambda *flags: subprocess.run([*tmux, "capture-pane", "-p", *flags], capture_output=True, text=True).stdout
        answered, screen, end = [], "", time.time() + 60
        while time.time() < end:
            screen = shot()
            if claude.choice(screen):
                keys = providers.starting(claude, screen)
                self.assertEqual(claude.classify(screen), "needs you", f"a question on screen read as no question:\n{screen}")
                self.assertTrue(keys, f"a start-up question with no answer found:\n{screen}")
                answered.append(claude.choice(screen)[1])
                subprocess.run([*tmux, "send-keys", *keys], check=True)
                time.sleep(1.5)
                continue
            if claude._box(screen.splitlines()) is not None:
                self.assertEqual(claude.draft(shot("-e")), "", f"its empty box read as a draft:\n{shot('-e')!r}")
                self.assertEqual(claude.classify(screen), "idle")
                return
            time.sleep(0.5)
        self.fail(f"no typing box within a minute, after answering {answered}:\n{screen}")


if __name__ == "__main__":
    unittest.main()
