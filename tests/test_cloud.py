"""Test runs on the provider's cloud computers (R383, colony/cloud.py), with a scripted `claude` in place of the real one."""
import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from colony import cli, cloud, cloud_there

# A stand-in for Claude Code: its two questions, a session that runs the prepared repository's own runner on this machine,
# and a reading back that shows what the runner printed, wrapped and indented as the real screen does.
FAKE = r'''#!/usr/bin/env python3
import os, re, shutil, subprocess, sys, tty
from pathlib import Path
base, args = Path(__file__).resolve().parent, sys.argv[1:]
said = base / "said"
def there(*a):
    env = {**os.environ, "CLOUD_OUT": str(base / "there"), "PYTHONDONTWRITEBYTECODE": "1"}
    return subprocess.run([sys.executable, "there.py", *a], cwd=base / "copy", env=env, capture_output=True, text=True).stdout
def tell(text):
    with open(said, "a") as f:
        for line in text.splitlines():
            f.write("".join(f"     {line[i:i + 150]}\n" for i in range(0, len(line), 150)))
def ask(question):
    tty.setcbreak(0)
    at = 0
    while True:
        print("\033[2J\033[H" + question + "\n " + "\n ".join(("❯ " if at == i else "  ") + w for i, w in enumerate(["No, exit", "Yes, go on"])), flush=True)
        key = os.read(0, 8)
        if key in (b"\n", b"\r"):
            break
        at = 1
    print("\033[2J\033[H", flush=True)
    if not at:
        sys.exit(1)
if (base / "signed-out").exists():
    sys.exit("Please run /login")
if "-p" in args:
    (base / "nudges").open("a").write(args[args.index("-p") + 1] + "\n")
    again = re.search(r"there.py again ([\d ]+)", args[1])
    tell(there("again", *again[1].split()) if again else there("wait", "20"))
elif "--cloud" in args:
    ask("Trust this folder?")
    ask("Upload this repository to Anthropic?")
    shutil.copytree(".", base / "copy")
    there("begin", re.search(r"begin (\d+)", args[-1])[1])
    if not (base / "quiet").exists():
        tell(there("wait", "20"))
    print("Resume with: claude --teleport session_01Fake", flush=True)
else:
    tty.setraw(0)
    whole = "❯ This repository\n" + (said.read_text() if said.exists() else "") + "∷ Session resumed"
    print(whole[-60:].replace("\n", "\r\n"), flush=True)
    os.read(0, 8)
    print("  Showing detailed transcript · ctrl+e to show all", flush=True)
    os.read(0, 8)
    print("\033[2J\033[H" + (whole + "\n  Showing detailed transcript · ctrl+e to collapse").replace("\n", "\r\n"), flush=True)
    os.read(0, 8)
'''


@unittest.skipUnless(shutil.which("tmux") and shutil.which("git"), "needs tmux and git")
class CloudRun(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.where = Path(tmp.name)
        self.fake = self.where / "bin"
        self.fake.mkdir()
        (self.fake / "claude").write_text(FAKE)
        (self.fake / "claude").chmod(0o755)
        self.tree, self.out = self.where / "tree", self.where / "out"
        self.tree.mkdir()
        (self.tree / "code.py").write_text("x = 1\n")
        (self.tree / "plans").mkdir()
        (self.tree / "plans/secret.md").write_text("not for others\n")
        self.git("init", "-q")
        self.commit()
        (self.where / "setup.sh").write_text("touch ../ready-made\n")
        (self.where / "pieces").write_text("good\t5\ttest -e ../ready-made && test ! -e plans && cat code.py\n"
                                           "bad\t\techo 'FAILED tests/t.py::test_a[1 2] - no'; echo '1 failed in 2s'; exit 1\n")
        for p in (patch.dict(os.environ, {"PATH": f"{self.fake}:{os.environ['PATH']}"}), patch.object(cloud, "EVERY", 0.2), patch.object(cloud, "BLINK", 0.2)):
            p.start()
            self.addCleanup(p.stop)

    def git(self, *args):
        subprocess.run(["git", "-C", str(self.tree), "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
                       check=True, capture_output=True)

    def commit(self):
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "a private message")

    def colony(self, *args):
        said = io.StringIO()
        with contextlib.redirect_stdout(said), patch.object(cloud.signal, "signal"):
            code = cli.main(["cloud", *map(str, args)])
        return code, said.getvalue()

    def run_it(self, *more):
        leave = [] if "--history" in more else ["--leave", "plans"]
        return self.colony("run", "--tree", self.tree, "--setup", self.where / "setup.sh", "--pieces", self.where / "pieces",
                           "--machines", 1, *leave, "--out", self.out, *more)

    def test_a_run_brings_every_result_back_and_sends_no_history_and_nothing_left_out(self):
        code, said = self.run_it()
        self.assertEqual(code, 1, said)
        got = json.loads((self.out / "results.json").read_text())
        self.assertTrue(got["complete"])
        self.assertEqual({n: p["exit"] for n, p in got["pieces"].items()}, {"good": 0, "bad": 1})
        self.assertEqual(got["pieces"]["bad"]["failed"], ["tests/t.py::test_a[1 2]"])
        self.assertIn("1 failed in 2s", (self.out / "logs/bad.log").read_text())
        self.assertEqual((self.out / "passed/good.log").read_text(), "x = 1\n")
        log = subprocess.run(["git", "-C", str(self.out / "sent"), "log", "--all", "--format=%ae %s"], capture_output=True, text=True)
        self.assertEqual(log.stdout.split("\n")[0], "colony@users.noreply.github.com A prepared test run")
        self.assertEqual(log.stdout.count("\n"), 1)

    def test_a_machine_gone_quiet_is_spoken_to_and_a_read_goes_on_where_it_stopped(self):
        (self.fake / "quiet").touch()
        with patch.object(cloud, "follow", side_effect=KeyboardInterrupt):
            code, said = self.run_it()
        self.assertEqual(code, 2)
        self.assertIn("colony cloud read", said)
        self.assertFalse((self.fake / "nudges").exists())
        with patch.object(cloud, "QUIET", 0):
            code, said = self.colony("read", self.out)
        self.assertEqual(code, 1, said)
        self.assertIn("there.py wait", (self.fake / "nudges").read_text())

    def test_a_key_stops_the_run_unless_its_file_is_named_as_made_up(self):
        (self.tree / "conf.py").write_text("KEY = 'sk_live_" + "a1B2" * 6 + "'\n")
        self.commit()
        code, said = self.run_it()
        self.assertEqual(code, 2)
        self.assertIn("conf.py", said)
        self.assertFalse((self.out / "sent").exists())
        self.assertEqual(self.run_it("--allow", "conf.py")[0], 1)

    def test_history_keeps_the_named_commits_and_trees_without_their_parents(self):
        def head():
            return cloud.git(self.tree, "rev-parse", "HEAD").decode().strip()

        parent = head()
        (self.tree / "old").write_text("then")
        self.commit()
        old = head()
        (self.tree / "old").unlink()
        (self.tree / "code.py").write_text("x = 2")
        self.commit()
        command = (f'test "$(git rev-parse HEAD)" = {head()} && test ! -f old && '
                   f'test "$(git show {old}:old)" = then && git archive {old} | tar -xO old && '
                   f'test "$(git rev-list --count HEAD)" = 1 && ! git cat-file -e {parent} && '
                   f'git clone -q --shared . "$TMPDIR/copy" && git -C "$TMPDIR/copy" checkout -q {old}')
        (self.where / "pieces").write_text(f"history\t1\t{command}\n")
        code, said = self.run_it("--history", old[:9], old)
        self.assertEqual(code, 0, said)
        self.assertEqual(json.loads((self.out / "results.json").read_text())["pieces"]["history"]["last"], "then")

    def test_history_checks_old_blobs_and_each_name_even_if_the_data_is_also_in_head(self):
        (self.tree / "fixture").write_text("KEY = 'sk_live_" + "a1B2" * 6 + "'\n")
        (self.tree / ".env").write_text("x = 1\n")
        (self.tree / ".gitattributes").write_text("fixture export-ignore\n")
        self.commit()
        for name in ("fixture", ".env"):
            (self.tree / name).unlink()
        self.commit()
        code, said = self.run_it("--history", "HEAD~")
        self.assertEqual(code, 2, said)
        self.assertIn("fixture", said)
        self.assertIn(".env", said)
        self.assertFalse((self.out / "sent").exists())
        self.assertEqual(self.run_it("--history", "HEAD~", "--allow", "fixture", ".env")[0], 1)

    def test_the_cloud_user_defaults_to_the_local_name(self):
        (self.where / "pieces").write_text('who\t1\ttest "$USER" = runner && test "$LOGNAME" = runner\n')
        with patch("getpass.getuser", return_value="runner"):
            code, said = self.run_it()
        self.assertEqual(code, 0, said)

    def test_root_and_partial_history_are_refused_before_upload(self):
        for args in (("--user", "root"), ("--history", "HEAD", "--leave", "plans")):
            code, said = self.run_it(*args)
            self.assertEqual(code, 2, said)
            self.assertFalse((self.out / "sent").exists())

    def test_a_program_that_will_not_start_is_said_and_leaves_nothing_running(self):
        (self.fake / "signed-out").touch()
        opened, make = [], tempfile.mkdtemp
        with patch.object(cloud.tempfile, "mkdtemp", side_effect=lambda **k: opened.append(make(**k)) or opened[-1]):
            code, said = self.run_it()
        self.assertEqual(code, 2)
        self.assertIn("Please run /login", said)
        self.assertEqual(opened and [h for h in opened if Path(h).exists()], [])


class Parts(unittest.TestCase):
    def test_the_longest_pieces_are_spread_first(self):
        shares = cloud.split([("a", 10, ""), ("b", 9, ""), ("c", 5, ""), ("d", 0, ""), ("e", 3, "")], 2)
        self.assertEqual([[p[0] for p in s] for s in shares], [["a", "c", "e"], ["b", "d"]])
        self.assertEqual(len(cloud.split([("a", 1, "")], 4)), 1)

    def test_a_result_cut_on_the_way_is_asked_for_again_and_the_run_is_not_complete(self):
        block = cloud_there.packed([{"name": "a", "exit": 0, "seconds": 1, "last": ""}])
        said = io.StringIO()
        with contextlib.redirect_stdout(said):
            cloud_there.say(1, block)
        whole = said.getvalue().strip()
        m = {"blocks": {}, "seen": 0, "changed": 0, "nudged": 0, "pieces": ["a"]}
        cut = whole[:-3] + "\n"
        end = "finished blocks=1\n"
        self.assertIsNone(cloud.take(m, cut + end, 1000))
        self.assertIn("again 1", cloud.take(m, cut + end, 1000 + cloud.EVERY))
        self.assertFalse(m["done"])
        with tempfile.TemporaryDirectory() as out:
            got = cloud.save(Path(out), {"commit": "c", "label": "", "began": 0, "machines": [m]})
            self.assertEqual((got["complete"], got["missing"]), (False, ["a"]))
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(cloud.report(Path(out), got), 3)
        wrapped = "\n".join(textwrap.wrap("  ⎿  " + whole, 60, subsequent_indent="     ", drop_whitespace=False))
        for n in range(2, 9):                          # the same cut line printed again is no news: the asking comes to an end
            cloud.take(m, cut * n + end, 1000 + n * cloud.QUIET)
        self.assertGreater(m["nudged"], cloud.NUDGES)
        cloud.take(m, wrapped + "\n     finished blocks=1\n", 2000)
        self.assertTrue(m["done"])

    def test_a_header_alone_on_its_line_keeps_the_whole_block(self):
        rows = [{"name": "a", "exit": 1, "tail": os.urandom(3300).hex()}]
        block = cloud_there.packed(rows)
        said = io.StringIO()
        with contextlib.redirect_stdout(said):
            cloud_there.say(8, block)
        header = said.getvalue().split(block)[0].rstrip()
        data = "\n".join("     " + row for row in textwrap.wrap(block, 390))
        for spaces in ("", " " * 40):
            self.assertEqual(cloud.blocks("  ⎿  " + header + spaces + "\n" + data), {8: rows})

    def stalled(self, text):
        machine = {"id": "s", "blocks": {}, "seen": 0, "changed": 0, "nudged": 0, "pieces": ["slow"]}
        state = {"commit": "c", "label": "", "began": 0, "machines": [machine]}
        said = io.StringIO()
        with tempfile.TemporaryDirectory() as out, contextlib.redirect_stdout(said), patch.object(cloud, "time") as clock, \
                patch.object(cloud, "conversation") as read, patch.object(cloud, "nudge") as ask:
            clock.time.return_value = 0

            def tick(seconds):
                clock.time.return_value += seconds
                self.assertLessEqual(clock.time(), 34 * 60)

            clock.sleep.side_effect = tick
            read.side_effect = lambda *_: (None, "no connection") if text is None else (text * (ask.call_count + 1), "")
            result = cloud.follow(Path(out), state)
            self.assertEqual(cloud.report(Path(out), result), 3)
            self.assertLessEqual(ask.call_count, cloud.NUDGES)
            if text is not None:
                self.assertTrue(ask.called)
        return said.getvalue()

    def test_a_block_damaged_every_time_stops_even_if_the_machine_repeats_it(self):
        said = self.stalled("@@ 1 123 8 abc\nfinished blocks=1\n")
        self.assertEqual(said.count("computer 1 finished"), 1)
        self.assertRegex(said, r"computer 1.*block 1.*unread")

    def test_a_machine_gone_silent_stops_with_its_missing_piece(self):
        self.assertRegex(self.stalled(""), r"computer 1.*slow.*silent")
        self.assertRegex(self.stalled(None), r"computer 1.*slow.*no connection")

    def test_a_machine_stopped_by_a_limit_is_left_alone_and_a_later_read_speaks_to_it_at_once(self):
        limit = "  ⎿  You've hit your weekly limit · resets 11pm (UTC)\n"
        said = io.StringIO()
        machine = {"id": "s", "blocks": {}, "seen": 0, "changed": time.time(), "nudged": 0, "pieces": ["slow"]}
        with tempfile.TemporaryDirectory() as out, contextlib.redirect_stdout(said), patch.object(cloud.signal, "signal"), \
                patch.object(cloud, "conversation", return_value=("waiting: 0 of 1 pieces\n" + limit, "")) as read, \
                patch.object(cloud, "nudge") as ask, patch.object(cloud, "EVERY", 0):
            cloud.follow(Path(out), {"commit": "c", "label": "", "began": 0, "machines": [machine]})
            self.assertRegex(said.getvalue(), r"slow: Claude's limit stopped it .*resets 11pm")
            ask.assert_not_called()
            ask.side_effect = lambda *_: setattr(read, "return_value", ("waiting: 0 of 1 pieces\n" + limit * 2, ""))
            self.assertEqual(cli.main(["cloud", "read", out]), 3)
            self.assertEqual(ask.call_count, 1, "asked once, and told again that the limit stands")
        m = {"blocks": {}, "seen": 1, "changed": 0, "nudged": 0, "pieces": ["slow"]}
        cloud.take(m, "waiting: 0 of 1 pieces\n" + limit + "waiting: 0 of 1 pieces\n", 9)
        self.assertEqual((m.get("stopped"), m["changed"]), (None, 9), "it went on by itself")

    def test_a_new_block_is_a_sign_of_work_when_the_count_of_waits_is_cut(self):
        said = io.StringIO()
        with contextlib.redirect_stdout(said):
            cloud_there.say(1, cloud_there.packed([{"name": "a", "exit": 0, "seconds": 1, "last": ""}]))
        m = {"blocks": {}, "seen": 13, "changed": 0, "nudged": 0, "pieces": ["a", "b"]}
        self.assertIsNone(cloud.take(m, said.getvalue() + "waiting: 1 of 2 pieces\n", cloud.QUIET + 1))
        self.assertIn("isn't finished", cloud.take(m, said.getvalue(), 2 * cloud.QUIET + 2))

    def test_one_silent_machine_doesnt_end_the_reading_of_the_others(self):
        block = cloud_there.packed([{"name": "late", "exit": 0, "seconds": 1, "last": ""}])
        said = io.StringIO()
        with contextlib.redirect_stdout(said):
            cloud_there.say(1, block)
        machines = [{"id": i, "blocks": {}, "seen": 0, "changed": 0, "nudged": 0, "pieces": [p]} for i, p in (("a", "gone"), ("b", "late"))]
        state = {"commit": "c", "label": "", "began": 0, "machines": machines}
        with tempfile.TemporaryDirectory() as out, contextlib.redirect_stdout(io.StringIO()), patch.object(cloud, "time") as clock, \
                patch.object(cloud, "conversation") as read, patch.object(cloud, "nudge"):
            clock.time.return_value = 0
            clock.sleep.side_effect = lambda s: setattr(clock.time, "return_value", clock.time.return_value + s)

            def screen(_, session):
                now = clock.time()
                over = said.getvalue() + "finished blocks=1\n" if now > 2 * 3600 else ""
                return ("" if session == "a" else "waiting: 0 of 1 pieces\n" * int(now // 540) + over), ""

            read.side_effect = screen
            result = cloud.follow(Path(out), state)
        self.assertEqual(result["missing"], ["gone"])
        self.assertEqual(result["pieces"]["late"]["exit"], 0)

    def test_as_root_there_the_commands_run_as_the_ordinary_user(self):
        with patch.object(cloud_there.os, "geteuid", return_value=0):
            line = cloud_there.as_user("id -u", "/t", {"HOME": "/h"})
        self.assertEqual(line[:4], ["runuser", "-u", "tester", "--"])
        with patch.dict(os.environ, {"CLAUDE_X": "1", "ANTHROPIC_X": "1", "HTTPS_PROXY": "p"}):
            env = cloud_there.user_env()
        self.assertEqual((env.get("CLAUDE_X"), env.get("ANTHROPIC_X"), env["HTTPS_PROXY"]), (None, None, "p"))


if __name__ == "__main__":
    unittest.main()
