"""The subscriptions as one pool (R169): a helper tier runs on whichever program does it best for what it costs of
that program's week; the agent's own start of it is caught, the brief runs there, and the report comes back as a note."""
import io
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from colony import board, hand, pool, providers, selection, tokens, usage


def pick(model, effort, score, cost):
    return {"model": model, "effort": effort, "evidence": {"score": score, "cost": cost}}


class PoolTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        env = patch.dict(os.environ, COLONY_BOARD_HOME=self.tmp.name)
        env.start()
        self.addCleanup(env.stop)
        self.root = Path(self.tmp.name) / "proj"
        (self.root / ".board").mkdir(parents=True)
        self.now = time.time()
        # Nov 17: Claude's week held about $3,000 of work at API prices, Codex's about $680
        self.weeks = {"claude": (50, self.now + 3.5 * 86400), "codex": (50, self.now + 3.5 * 86400)}
        self.holds = {"claude": 3000.0, "codex": 680.0}
        self.home = pick("claude-opus-5-5", "high", 51.8, 3.47)
        self.other = pick("gpt-6.2-sol", "medium", 52.7, 0.41)
        for target, name, value in (
                (providers, "of", lambda root: providers.PROVIDERS["claude"]),
                (providers, "usable", lambda p: True),
                (pool, "week", lambda key: self.weeks[key]),
                (pool, "holds", lambda key, now=None: self.holds.get(key)),
                (usage, "week_limits", lambda root: {}),
                (selection, "helper", lambda root, tier: dict(self.home, own=False)),
                (selection, "pin_of", lambda root, role: None),
                (selection, "auto", lambda family, role, root=None: self.other)):
            p = patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)

    def test_a_routine_helper_goes_where_it_takes_less_of_a_week_at_no_less_intelligence(self):
        got = pool.choose(self.root, "routine", self.now)
        self.assertEqual((got["program"], got["model"], got["effort"]), ("codex", "gpt-6.2-sol", "medium"))
        self.assertIn("as much of its week", got["why"])

    def test_it_stays_home_where_the_other_week_is_dearer_less_smart_or_kept(self):
        self.holds["codex"] = 300.0                      # a week that holds less: the same task is a bigger share
        self.assertEqual(pool.choose(self.root, "routine", self.now)["program"], "claude")
        self.holds["codex"] = 680.0
        self.weeks["codex"] = (92, self.now + 3.5 * 86400)
        self.assertEqual(pool.choose(self.root, "routine", self.now)["program"], "claude", "kept for consultations")
        self.weeks["codex"] = (50, self.now + 3.5 * 86400)
        self.other = pick("gpt-6.2-sol", "low", 49.0, 0.2)
        self.assertEqual(pool.choose(self.root, "routine", self.now)["program"], "claude", "never less smart")
        self.other = pick("gpt-6.2-sol", "medium", 52.7, 0.41)
        with patch.object(usage, "week_limits", lambda root: {"codex": 40}):
            self.assertEqual(pool.choose(self.root, "routine", self.now)["program"], "claude", "the project's own limit")
        self.assertEqual(pool.choose(self.root, "rote", self.now)["program"], "claude", "small tasks stay home")
        with patch.object(selection, "pin_of", lambda root, role: {"model": "claude-opus-5-5"}):
            self.assertEqual(pool.choose(self.root, "routine", self.now)["program"], "claude", "a chosen model is theirs")
        self.holds["claude"] = None
        self.assertEqual(pool.choose(self.root, "routine", self.now)["program"], "claude", "unmeasured: no move")

    def test_a_week_ahead_of_its_pace_weighs_dearer(self):
        start = self.now - 3.5 * 86400
        self.other = pick("gpt-6.2-sol", "high", 53.5, 0.7)     # a little the cheaper by its week, at an even pace
        self.weeks["codex"] = (50, start + pool.WEEK)
        self.assertEqual(pool.choose(self.root, "routine", self.now)["program"], "codex")
        self.weeks["codex"] = (95 - 6, start + pool.WEEK)    # far ahead at half its week, but under the reserve
        self.assertGreater(pool.pressure("codex", self.now), 1.5)
        self.assertEqual(pool.choose(self.root, "routine", self.now)["program"], "claude")
        self.weeks["codex"] = (10, start + pool.WEEK)        # far behind: cheaper still
        self.assertLess(pool.pressure("codex", self.now), 0.5)
        self.assertEqual(pool.choose(self.root, "routine", self.now)["program"], "codex")

    def test_a_weeks_last_minutes_with_room_left_are_nearly_free_and_used(self):
        # Nov 20: Claude's week 99% used, a minute from its reset; Codex's 81% used with nearly six days to go
        self.holds = {"claude": 3139.5, "codex": 1412.5}
        self.weeks = {"claude": (99, self.now + 70), "codex": (81, self.now + 5.76 * 86400)}
        self.assertLess(pool.pressure("claude", self.now), 0.05)
        self.assertGreater(pool.pressure("codex", self.now), 3)
        self.assertEqual(pool.choose(self.root, "routine", self.now)["program"], "claude")
        self.weeks = {"claude": (60, self.now + 2 * 3600), "codex": (50, self.now + 3.5 * 86400)}
        self.assertEqual(pool.choose(self.root, "routine", self.now)["program"], "claude",
                         "two hours left and 40% unused: what's left goes before the reset")
        self.weeks = {"claude": (50, self.now + 3.5 * 86400), "codex": (85, self.now + 3600)}
        self.assertEqual(pool.choose(self.root, "routine", self.now)["program"], "codex",
                         "the other week's last hour, with room it would lose")

    def test_room_is_kept_for_second_opinions_until_a_weeks_last_day_and_the_week_is_used_whole_in_it(self):
        from colony import turbo
        self.weeks["codex"] = (92, self.now + 3.5 * 86400)
        got = pool.choose(self.root, "routine", self.now)
        self.assertEqual(got["program"], "claude")
        self.assertIn("kept for second opinions until its last day", got["passed"]["codex"])
        self.weeks["codex"] = (92, self.now + 12 * 3600)             # its last day: nothing is kept
        with patch.object(turbo, "rate", lambda key, now: 0.2):
            self.assertEqual(pool.choose(self.root, "routine", self.now)["program"], "codex")
        with patch.object(turbo, "rate", lambda key, now: 1.5):      # 92% + 1.5 points an hour: gone hours early
            got = pool.choose(self.root, "routine", self.now)
        self.assertEqual(got["program"], "claude", "what runs there finishes the week; no more is sent")
        self.assertIn("before its reset", got["passed"]["codex"])
        with patch.object(turbo, "rate", lambda key, now: None):     # no rate to forecast by: the week's pace decides
            self.assertEqual(pool.choose(self.root, "routine", self.now)["program"], "codex")
        self.weeks["codex"] = (100, self.now + 600)
        self.assertEqual(pool.choose(self.root, "routine", self.now)["program"], "claude", "a week used up takes nothing")
        self.weeks["codex"] = (99, self.now + 12 * 3600)
        with patch.object(usage, "week_limits", lambda root: {"codex": 95}), patch.object(turbo, "rate", lambda key, now: 0):
            self.assertEqual(pool.choose(self.root, "routine", self.now)["program"], "claude",
                             "the project's own limit holds in the last day too")

    def test_a_week_the_person_resets_right_at_its_limit_takes_builds_to_100_on_credits_or_not(self):
        # Nov 24: Codex 95% used, past its limit it runs on credits; the person's direction: run it to 100, as they reset it then
        self.holds = {"claude": 3047.22, "codex": 1468.81}
        self.weeks = {"claude": (86, self.now + 3.25 * 86400), "codex": (pool.CEILING, self.now + 2 * 86400)}
        with patch.object(usage, "on_credits", lambda key: key == "codex"):
            pool.mark_early("codex", now=self.now)
            self.assertFalse(pool.full("codex", self.now))
            self.assertEqual(pool.choose(self.root, "routine", self.now)["program"], "claude", "short of credits")
            pool.mark_early("codex", now=self.now, full=True)
            self.assertTrue(pool.full("codex", self.now))
            self.assertEqual(pool.choose(self.root, "routine", self.now)["program"], "codex", "to 100%")
            self.weeks["codex"] = (99, self.now + 2 * 86400)
            self.assertEqual(pool.choose(self.root, "routine", self.now)["program"], "codex")
            self.weeks["codex"] = (100, self.now + 2 * 86400)
            self.assertEqual(pool.choose(self.root, "routine", self.now)["program"], "claude", "used up takes nothing")
            self.weeks["codex"] = (3, self.now + 7 * 86400)                # the person's reset, read
            self.assertFalse(pool.full("codex", self.now), "the mark goes with the reset")

    def test_a_projects_own_agent_moves_only_onto_a_program_with_room_short_of_credits(self):
        # R189: a move starts work that lasts, so a program on credits past colony's stops takes no agent, --full or not
        self.weeks = {"claude": (88, self.now + 2 * 86400), "codex": (0, self.now + 7 * 86400)}
        with patch.object(usage, "on_credits", lambda key: key == "codex"), patch.object(usage, "read", lambda key: {}):
            self.assertIsNone(pool.agent_room("codex", self.root))
            self.weeks["codex"] = (pool.CEILING, self.now + 86400)
            pool.mark_early("codex", now=self.now, full=True)
            self.assertIn("credits", pool.agent_room("codex", self.root))
            self.weeks["codex"] = (None, None)
            self.assertEqual(pool.agent_room("codex", self.root), "no reading of its week")
            self.weeks["claude"] = (100, self.now + 3600)
            self.assertEqual(pool.agent_room("claude", self.root), "its week is used up")
        with patch.object(usage, "week_limits", lambda root: {"claude": 85}):
            self.weeks["claude"] = (88, self.now + 2 * 86400)
            self.assertIn("85% limit", pool.agent_room("claude", self.root))

    def test_a_week_the_person_resets_once_used_up_takes_every_build_now_short_of_their_credits(self):
        # Nov 24: Codex 90% used two days from its reset, the person holding a reset of it to use; Claude 85%
        from colony import turbo
        self.holds = {"claude": 3047.22, "codex": 1468.81}
        self.weeks = {"claude": (85, self.now + 3.25 * 86400), "codex": (90, self.now + 2 * 86400)}
        with patch.object(usage, "on_credits", lambda key: key == "codex"):
            self.assertEqual(pool.choose(self.root, "routine", self.now)["program"], "claude", "kept for consultations")
            pool.mark_early("codex", now=self.now)
            got = pool.choose(self.root, "routine", self.now)
            self.assertEqual(got["program"], "codex")
            self.assertIn("used up before the person resets it", got["why"])
            self.assertLess(pool.pressure("codex", self.now), 0.05)
            self.other = pick("gpt-6.2-sol", "low", 49.0, 0.2)
            self.assertEqual(pool.choose(self.root, "routine", self.now)["program"], "claude", "never less smart")
            self.other = pick("gpt-6.2-sol", "medium", 52.7, 0.41)
            self.weeks["codex"] = (pool.CEILING, self.now + 2 * 86400)
            got = pool.choose(self.root, "routine", self.now)
            self.assertEqual(got["program"], "claude", "what runs there lands before credits would be drawn")
            self.assertIn("credits", got["passed"]["codex"])
            self.assertTrue(pool.early("codex", self.now), "still to be used up: the reset hasn't come")
            self.weeks["codex"] = (None, None)
            self.assertTrue(pool.early("codex", self.now), "a missing reading is no reset")
            self.weeks["codex"] = (87, self.now + 2 * 86400 - 60)          # Nov 24: the mark went at 92%, unreset
            self.assertTrue(pool.early("codex", self.now), "nor one a few points or a minute off")
            self.weeks["codex"] = (2, self.now + 7 * 86400)                # the person's reset, read
            self.assertFalse(pool.early("codex", self.now))
            self.assertEqual(json.loads(pool._early_path().read_text()), {}, "the mark goes by itself")
        self.weeks["codex"] = (pool.CEILING, self.now + 3600)              # a last hour: used whole, unless credits
        with patch.object(turbo, "rate", lambda key, now: 0):
            with patch.object(usage, "on_credits", lambda key: True):
                self.assertEqual(pool.choose(self.root, "routine", self.now)["program"], "claude")
            with patch.object(usage, "on_credits", lambda key: False):
                self.assertEqual(pool.choose(self.root, "routine", self.now)["program"], "codex")

    def test_the_person_and_the_agent_are_told_where_a_new_build_starts_and_why(self):
        # Nov 23: Codex 86% used three days from its reset, far ahead of its pace; Claude 30% used, behind its own
        self.holds = {"claude": 3539.21, "codex": 1415.62}
        self.weeks = {"claude": (30, self.now + 4.6 * 86400), "codex": (86, self.now + 3.36 * 86400)}
        said = pool.placing(self.root, self.now)
        self.assertTrue(said.startswith("A new build here starts on Claude Code now, not Codex (86% of its week used"), said)
        self.assertIn("would run out before its reset", said)
        self.weeks["codex"] = (86, self.now + 3600)                  # its last hour, with room it would lose
        said = pool.placing(self.root, self.now)
        self.assertTrue(said.startswith("A new build here starts on Codex now: "), said)
        with patch.object(providers, "of", lambda root: providers.PROVIDERS["codex"]):
            self.assertIn("its own program", pool.placing(self.root, self.now), "no promise where no start is caught")
        with patch.object(board, "projects", lambda *a, **k: [self.root]):
            self.assertTrue(pool.board_line(self.now).startswith("New builds start on Codex now"))

    def test_a_handed_build_whose_start_asked_for_a_worktree_runs_in_one_of_its_own(self):
        import subprocess
        git = lambda *args, cwd=self.root: subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True,
                                                          check=True).stdout.strip()
        git("init", "-q", "-b", "main")
        git("config", "user.email", "t@example.com"); git("config", "user.name", "t")
        (self.root / ".gitignore").write_text(".board/\n")
        (self.root / "app.py").write_text("print('one')\n")
        git("add", "-A"); git("commit", "-q", "-m", "first")
        choice = dict(program="codex", model="gpt-6.2-sol", effort="medium", why="cheaper")
        payload = {"tool_name": "Agent", "cwd": str(self.root), "tool_input": {
            "subagent_type": "colony-routine", "description": "Build", "prompt": "Build it.", "isolation": "worktree"}}
        out, real = io.StringIO(), subprocess.Popen
        only_git = lambda cmd, *a, **kw: real(cmd, *a, **kw) if cmd[0] == "git" else MagicMock()   # the run itself: not started
        with patch.object(board, "root_of", lambda path=".": self.root), patch("subprocess.Popen", only_git):
            hand.hook(io.StringIO(json.dumps(payload)), out)
        job = json.loads(next(hand.folder(self.root).glob("*.json")).read_text())
        tree = Path(job["cwd"])
        self.assertNotEqual(tree, self.root)
        self.assertEqual(git("rev-parse", "--abbrev-ref", "HEAD", cwd=tree), job["branch"])
        self.assertIn(f"in a worktree of its own, {tree} (branch {job['branch']})",
                      json.loads(out.getvalue())["hookSpecificOutput"]["permissionDecisionReason"])

        def codex(change):
            def run(cmd, **kw):
                here = Path(cmd[cmd.index("-C") + 1])
                if change:
                    (here / "app.py").write_text("print('two')\n")
                Path(cmd[cmd.index("-o") + 1]).write_text("Done.")
                return MagicMock(returncode=0)
            return run
        with patch.object(board, "project_settings", lambda root: ({"permissions": "all"}, {})):
            hand.run(self.root, job["id"], popen=codex(True))
            note = board.notes(self.root)[-1]["text"]
            self.assertIn(f"Its work is in its own worktree, {tree}, on branch {job['branch']} (changes not committed)", note)
            self.assertEqual((self.root / "app.py").read_text(), "print('one')\n", "the agent's own folder is untouched")
            self.assertTrue(tree.exists())
            idle = hand.start(self.root, "routine", choice, payload["tool_input"], str(self.root), popen=MagicMock())
            hand.run(self.root, idle["id"], popen=codex(False))
        self.assertFalse(Path(idle["cwd"]).exists(), "an untouched worktree is taken away")
        self.assertNotIn(idle["branch"], git("branch", "--list"))
        self.assertNotIn("worktree", board.notes(self.root)[-1]["text"])
        with patch.object(board, "root_of", lambda path=".": self.root):
            out = io.StringIO()
            hand.hook(io.StringIO(json.dumps(dict(payload, tool_input=dict(payload["tool_input"], isolation="remote")))), out)
        self.assertEqual(out.getvalue(), "", "a start that asked for a remote machine runs as it is")

    def test_the_agents_start_of_the_helper_is_caught_and_the_brief_runs_there(self):
        payload = {"tool_name": "Agent", "cwd": str(self.root), "tool_input": {
            "subagent_type": "colony-routine", "description": "Build the export", "prompt": "Build the CSV export."}}
        started = MagicMock()
        out = io.StringIO()
        with patch.object(board, "root_of", lambda path=".": self.root), patch("subprocess.Popen", started):
            hand.hook(io.StringIO(json.dumps(payload)), out)
        said = json.loads(out.getvalue())["hookSpecificOutput"]
        self.assertEqual(said["permissionDecision"], "deny")
        self.assertIn("ran this routine helper on Codex", said["permissionDecisionReason"])
        self.assertIn("comes to you as a note", said["permissionDecisionReason"])
        self.assertIn("to stop it sooner: colony hand --stop h", said["permissionDecisionReason"])
        job = json.loads(next(hand.folder(self.root).glob("*.json")).read_text())
        self.assertEqual((job["program"], job["model"], job["prompt"]), ("codex", "gpt-6.2-sol", "Build the CSV export."))
        self.assertTrue(started.call_args.kwargs["start_new_session"], "the run outlives the hook")
        for other in ({"subagent_type": "Explore", "prompt": "Look"}, {"subagent_type": "bf-builder", "prompt": "Build"}):
            out = io.StringIO()
            with patch.object(board, "root_of", lambda path=".": self.root):
                hand.hook(io.StringIO(json.dumps(dict(payload, tool_input=other))), out)
            self.assertEqual(out.getvalue(), "", "a project's own helpers run as they are")
        out = io.StringIO()
        hand.hook(io.StringIO("garbage"), out)
        self.assertEqual(out.getvalue(), "", "any error lets the helper start")

    def test_a_handed_run_reports_to_the_agent_as_a_note(self):
        choice = dict(program="codex", model="gpt-6.2-sol", effort="medium", why="cheaper")
        job = hand.start(self.root, "routine", choice, {"prompt": "Build it.", "description": "Build"}, str(self.root),
                         popen=MagicMock())
        seen = {}

        def codex(cmd, **kw):
            seen["cmd"] = cmd
            Path(cmd[cmd.index("-o") + 1]).write_text("Built it; tests pass.")
            proc = MagicMock(returncode=0)
            proc.stdin.write = lambda text: seen.setdefault("brief", text)
            return proc
        with patch.object(board, "project_settings", lambda root: ({"permissions": "all"}, {})):
            done = hand.run(self.root, job["id"], popen=codex)
        self.assertEqual(done["state"], "done")
        self.assertIn("--dangerously-bypass-approvals-and-sandbox", seen["cmd"])
        self.assertEqual(seen["cmd"][seen["cmd"].index("-C") + 1], str(self.root))
        self.assertTrue(seen["brief"].endswith("Build it."))
        self.assertIn("CLAUDE.md", seen["brief"], "the project's instructions, named for the other program")
        note = board.notes(self.root)[-1]
        self.assertEqual(note["kind"], "helper")
        self.assertIn("Built it; tests pass.", note["text"])

    def test_the_agent_can_stop_a_handed_run_and_everything_it_started_ends_with_it(self):
        # a project's report, 2026-11-23: a handed build it had already merged ran on into a long suite that held
        # the machine's browser ports, with no way to stop it; and a run stopped at its time limit left its child
        # (a test run, in a session of its own) going
        import subprocess, sys, threading
        choice = dict(program="codex", model="gpt-6.2-sol", effort="medium", why="cheaper")
        job = hand.start(self.root, "routine", choice, {"prompt": "Build it.", "description": "Build"}, str(self.root),
                         popen=MagicMock())
        child = self.root / "child.pid"
        script = ("import subprocess, sys, time\n"
                  "kid = subprocess.Popen(['sleep', '300'], start_new_session=True)\n"
                  f"open({str(child)!r}, 'w').write(str(kid.pid))\n"
                  "print('running the suite', flush=True)\n"
                  "time.sleep(300)\n")
        fake = MagicMock(hand_command=lambda *a: [sys.executable, "-c", script], label="Codex")
        with patch.object(board, "project_settings", lambda root: ({"permissions": "all"}, {})), \
                patch.object(providers, "get", lambda key: fake), patch.object(hand, "STEP", 0.2):
            ran = threading.Thread(target=lambda: hand.run(self.root, job["id"]))
            ran.start()
            deadline = time.time() + 20
            while not child.exists() and time.time() < deadline:
                time.sleep(0.1)
            kid = int(child.read_text())
            self.assertTrue(Path(f"/proc/{kid}").exists())
            self.assertIn("Stopping job", hand.stop(self.root, job["id"], "its work is merged"))
            ran.join(30)
        self.assertFalse(ran.is_alive())
        gone = time.time() + 5
        while Path(f"/proc/{kid}").exists() and time.time() < gone:
            try:
                os.waitpid(kid, os.WNOHANG)
            except ChildProcessError:
                pass
            time.sleep(0.1)
        state = Path(f"/proc/{kid}/stat")
        self.assertTrue(not state.exists() or state.read_text().rsplit(")", 1)[1].split()[0] == "Z",
                        "the run's own child, in a session of its own, is ended with it")
        done = json.loads((hand.folder(self.root) / f"{job['id']}.json").read_text())
        self.assertEqual(done["state"], "stopped")
        note = board.notes(self.root)[-1]["text"]
        self.assertIn("was stopped: you stopped it (its work is merged); its run and the 1 process it had started were ended", note)
        self.assertIn("running the suite", note, "the run's last lines stand in for the report it never wrote")
        self.assertIn("not running", hand.stop(self.root, job["id"]))
        self.assertFalse((hand.folder(self.root) / f"{job['id']}.stop").exists())

    def test_a_run_that_ends_with_no_report_names_why_and_a_refused_brief_runs_at_home_next(self):
        # a project's report, Nov 25: Codex refused a code review's brief as a cybersecurity risk; the note said only
        # "exit status 1", and a start again by the tier's name would have gone to Codex again
        choice = dict(program="codex", model="gpt-6.2-sol", effort="medium", why="cheaper")
        given = {"prompt": "Review the permission bypass fix.", "description": "Review"}

        def codex(lines):
            def run(cmd, stdin, stdout, stderr, text, cwd, env):
                stdout.write(lines)
                stdout.flush()
                return MagicMock(returncode=1)
            return run
        refusal = ("session id: 01a2121d-c01b-7222-86d8-21f69ae1f323\nprint('Hand check:', facts(i))\nPY\" in /tmp\n"
                   "ERROR: This content was flagged for possible cybersecurity risk. If this seems wrong, try rephrasing "
                   "your request. If you're doing authorized security work, apply via https://platform.example before "
                   "retrying.\n2026-11-25T09:52:49Z ERROR codex_core::session: failed to record rollout items\n")
        payload = {"tool_name": "Agent", "cwd": str(self.root), "tool_input": dict(given, subagent_type="colony-routine")}
        with patch.object(board, "project_settings", lambda root: ({"permissions": "all"}, {})):
            other = hand.start(self.root, "routine", choice, given, str(self.root), popen=MagicMock())
            hand.run(self.root, other["id"], popen=codex("ERROR: Quota exceeded. Check your plan.\n"))
            note = board.notes(self.root)[-1]["text"]
            self.assertIn("gave no report: it ended with exit status 1. Codex said: “Quota exceeded.”", note)
            self.assertIn("start the helper again if the task still needs doing", note, "any other cause: as before")
            job = hand.start(self.root, "routine", choice, given, str(self.root), popen=MagicMock())
            done = hand.run(self.root, job["id"], popen=codex(refusal))
        note = board.notes(self.root)[-1]["text"]
        self.assertIn("Codex said: “This content was flagged for possible cybersecurity risk.”", note)
        self.assertNotIn("platform.example", note, "its first sentence only")
        self.assertIn("runs your next start of the routine helper here, on Claude", note)
        self.assertTrue(done["refused"])
        for runs_here in (True, False):
            out = io.StringIO()
            with patch.object(board, "root_of", lambda path=".": self.root), patch("subprocess.Popen", MagicMock()):
                hand.hook(io.StringIO(json.dumps(payload)), out)
            self.assertEqual(out.getvalue() == "", runs_here, "the next start runs at home, once; the one after is placed again")

    def test_a_run_past_its_time_is_paused_and_asked_for_its_report_not_ended(self):
        # a project's report, Nov 24: a build stopped at four hours had spent two of them waiting for a test slot,
        # its work done and committed, and its report went with it
        choice = dict(program="codex", model="gpt-6.2-sol", effort="medium", why="cheaper")
        job = hand.start(self.root, "routine", choice, {"prompt": "Build it.", "description": "Build"}, str(self.root),
                         popen=MagicMock())
        runs, signals = [], []

        class Run:
            def __init__(self, cmd, stdin, stdout, stderr, text, cwd, env):
                runs.append(self)
                self.cmd, self.pid, self.said, self.stdin = cmd, 4242, [], self
                self.returncode = 0 if "resume" in cmd else None
                if "resume" in cmd:
                    Path(cmd[cmd.index("-o") + 1]).write_text("Built it and committed; its suite was waiting for a slot.")
                else:
                    stdout.write("session id: 01a20a68-bfa3-7491-aa05-2c117cd0d906\nwaiting for the test ports\n")
                    stdout.flush()

            def write(self, text):
                self.said.append(text)

            def close(self):
                pass

            def wait(self, timeout=None):
                if self.returncode is None:
                    raise __import__("subprocess").TimeoutExpired("codex", timeout)
                return self.returncode

        def kill(pid, sig):
            signals.append(sig)
            runs[-1].returncode = 1                         # "turn interrupted", its conversation kept

        with patch.object(board, "project_settings", lambda root: ({"permissions": "all"}, {})), \
                patch.object(hand, "STEP", 0.01), patch.object(hand, "LONGEST", 0.05), patch.object(hand.os, "kill", kill):
            done = hand.run(self.root, job["id"], popen=Run)
        self.assertEqual(signals, [hand.signal.SIGINT], "paused by its program's own interrupt, nothing harder")
        self.assertEqual(runs[1].cmd[:3], ["codex", "exec", "resume"])
        self.assertIn("01a20a68-bfa3-7491-aa05-2c117cd0d906", runs[1].cmd, "in its own conversation")
        self.assertEqual(runs[1].said, [hand.WRAP_UP])
        self.assertEqual(done["state"], "stopped")
        note = board.notes(self.root)[-1]["text"]
        self.assertIn("hours, so colony stopped it there and asked for its report", note)
        self.assertIn("Built it and committed", note)

        # one that gives no report in the time it is given is ended, and its last lines stand in for the report
        job = hand.start(self.root, "routine", choice, {"prompt": "Build it.", "description": "Build"}, str(self.root),
                         popen=MagicMock())
        runs.clear(), signals.clear()

        class Silent(Run):
            def __init__(self, cmd, *a, **kw):
                super().__init__(cmd, *a, **kw)
                if "resume" in cmd:
                    Path(cmd[cmd.index("-o") + 1]).unlink()
                    self.returncode = None

        with patch.object(board, "project_settings", lambda root: ({"permissions": "all"}, {})), \
                patch.object(hand, "STEP", 0.01), patch.object(hand, "LONGEST", 0.05), patch.object(hand, "WRAP", 0.05), \
                patch.object(hand.os, "kill", kill), patch.object(hand, "end", lambda proc: 1):
            done = hand.run(self.root, job["id"], popen=Silent)
        self.assertEqual(len(runs), 2, "asked once, not again")
        self.assertEqual(done["state"], "stopped")
        note = board.notes(self.root)[-1]["text"]
        self.assertIn("gave no report in the", note)
        self.assertIn("waiting for the test ports", note)


class LedgerTest(unittest.TestCase):
    def test_a_programs_spend_is_priced_by_model(self):
        with tempfile.TemporaryDirectory() as home, patch.dict(os.environ, COLONY_BOARD_HOME=home), \
                patch.object(selection.bench, "token_price", lambda m: {"claude-opus-5-5": (4, 20), "gpt-6.2-sol": (1, 8)}.get(m)):
            hour = int(time.time()) // 3600 * 3600
            state = {"files": {}, "hours": {}, "v": 3}
            tokens._add_model(state, hour, "claude", "claude-opus-5-5", 1_000_000, 10_000_000, 1_000_000, 100_000)
            tokens._add_model(state, hour, "codex", "gpt-6.2-sol", 1_000_000, 0, 0, 1_000_000)
            tokens._save(state)
            self.assertAlmostEqual(tokens.dollars("claude", hour - 10), 4 + 4 + 5 + 2)
            self.assertAlmostEqual(tokens.dollars("codex", hour - 10), 1 + 8)
            self.assertEqual(tokens.dollars("claude", hour - 10, model="fable"), 0)

    @patch.dict(os.environ, COLONY_BOARD_HOME="/nonexistent-colony-test-home")
    def test_claude_consoles_get_the_helper_hook_beside_the_shell_one(self):
        entries = providers.hook_entries(providers.get("claude"))["PreToolUse"]
        self.assertEqual({e["matcher"] for e in entries}, {"Bash", "Agent|Task"})
        self.assertEqual(providers.get("codex").hand_command("m", "low", "/w", "/o", "plan")[:2], ["codex", "exec"])


if __name__ == "__main__":
    unittest.main()
