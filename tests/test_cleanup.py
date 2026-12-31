"""The cleanup check (R139): transcripts read on from a cursor for both programs, reading counted per file and carried
until compaction, the payback arithmetic and its bar, and the check at finished items: once, at the seam, recorded."""
import json
import os
import shutil
import socket
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from colony import board, cleanup, providers

DAY = 86400
PLAN = """# Garden

## M1 — Start

- [x] R1 Seeds
- [ ] R2 Soil
- [ ] R3 Water
- [ ] R4 Light
- [ ] R5 Pots

## M2 — Grow

- [ ] R6 Prune
- [ ] R7 Harvest
- [ ] R8 Store
"""


def stamp(t):
    return time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(t))


def claude_rows(cwd, t, path, reads):
    """A Claude Code session: one reply (written as two parts carrying one usage), then a Read and a Bash per read."""
    rows = [{"type": "user", "cwd": cwd, "timestamp": stamp(t), "message": {"content": "start"}}]
    for k, (inp, tool) in enumerate(reads):
        mid = f"m{k}"
        for part in range(2):
            content = [{"type": "tool_use", "id": f"t{k}", "name": tool[0], "input": tool[1]}] if part and tool else []
            rows.append({"type": "assistant", "cwd": cwd, "timestamp": stamp(t + k), "message": {
                "id": mid, "model": "claude-opus-5-5", "content": content,
                "usage": {"input_tokens": inp, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0}}})
        if tool:
            rows.append({"type": "user", "cwd": cwd, "timestamp": stamp(t + k), "message": {"content": [
                {"type": "tool_result", "tool_use_id": f"t{k}", "content": "x" * tool[2]}]}})
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text("".join(json.dumps(r) + "\n" for r in rows))


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        env = patch.dict(os.environ, {"COLONY_BOARD_HOME": str(self.base / "home"), "CLAUDE_CONFIG_DIR": str(self.base / "claude"),
                                      "CODEX_HOME": str(self.base / "codex"), "COLONY_CODEX_SOURCE_HOME": str(self.base / "codex")})
        env.start()
        self.addCleanup(env.stop)
        self.root = self.base / "garden"
        (self.root / ".board").mkdir(parents=True)
        (self.root / "docs").mkdir()
        (self.root / "docs" / "guide.md").write_text("guide line\n" * 400)
        (self.root / "app.py").write_text("x = 1\n" * 2000)
        (self.root / "ROADMAP.md").write_text(PLAN)
        board.save_registry(dict(roots=[], projects=[str(self.root)], settings={"messaging": False}))
        for args in (("init", "-q", "-b", "main"), ("config", "user.name", "Fixture"),
                     ("config", "user.email", "fixture@users.noreply.github.com"), ("add", "-A"), ("commit", "-qm", "Foundation")):
            subprocess.run(["git", "-C", str(self.root), *args], check=True, capture_output=True)


class TranscriptStepsTest(Base):
    def test_claude_steps_count_a_reply_once_and_read_on_from_the_cursor(self):
        path = self.base / "claude" / "projects" / "-garden" / "s.jsonl"
        claude_rows(str(self.root), 1000, path, [(100, ("Read", {"file_path": str(self.root / "app.py")}, 400)),
                                                 (200, ("Bash", {"command": "cat docs/guide.md"}, 800))])
        st = {}
        steps = providers.get("claude").transcript_steps(path, st)
        self.assertEqual([s for s in steps if s[0] == "call"], [("call", 1000.0, 100), ("call", 1001.0, 200)])
        self.assertEqual([s[2:] for s in steps if s[0] == "tool"],
                         [("read", str(self.root / "app.py"), 400), ("shell", "cat docs/guide.md", 800)])
        self.assertEqual(providers.get("claude").transcript_steps(path, st), [])    # nothing new
        with path.open("a") as fh:
            fh.write(json.dumps({"type": "assistant", "timestamp": stamp(1005), "message": {
                "id": "m9", "content": [], "usage": {"input_tokens": 5}}}) + "\n" + '{"type": "assist')   # half a line
        self.assertEqual(providers.get("claude").transcript_steps(path, st), [("call", 1005.0, 5)])

    def test_codex_steps_skip_a_forked_childs_inherited_history(self):
        path = self.base / "codex" / "sessions" / "r.jsonl"
        path.parent.mkdir(parents=True)

        def row(kind, payload, t=2000):
            return json.dumps({"timestamp": stamp(t), "type": kind, "payload": payload}) + "\n"
        tc = lambda n: row("event_msg", {"type": "token_count", "info": {"last_token_usage": {"input_tokens": n}}})
        call = lambda cid, cmd: row("response_item", {"type": "custom_tool_call", "name": "exec", "call_id": cid,
                                                      "input": f'text(await tools.exec_command({{cmd:"{cmd}"}}))'})
        out = lambda cid, n: row("response_item", {"type": "custom_tool_call_output", "call_id": cid,
                                                   "output": [{"type": "input_text", "text": "y" * n}]})
        path.write_text(row("session_meta", {"cwd": str(self.root), "forked_from_id": "parent"}) + call("a", "cat app.py")
                        + out("a", 999) + tc(50_000)
                        + row("response_item", {"type": "message", "role": "developer", "content": [
                            {"type": "input_text", "text": "You are a newly spawned child agent."}]})
                        + call("b", "sed -n 1,20p docs/guide.md") + out("b", 120) + tc(700))
        steps = providers.get("codex").transcript_steps(path, {})
        self.assertEqual(steps, [("cwd", str(self.root)), ("tool", 2000.0, "shell", "sed -n 1,20p docs/guide.md", 120),
                                 ("call", 2000.0, 700)])


class FeedTest(Base):
    def test_reading_is_carried_until_compaction_and_start_reads_are_counted(self):
        st, data, paths = {"cwd": str(self.root)}, {"days": {}, "hours": {}}, cleanup._Paths()
        t = 10 * DAY
        root = str(self.root)
        steps = [("call", t, 1000), ("tool", t, "read", f"{root}/.claude/worktrees/w1/docs/guide.md", 400),
                 ("call", t + 1, 2000), ("call", t + 2, 3000),
                 ("tool", t + 2, "shell", "python3 -m unittest tests.test_x", 4000),       # a test run reads nothing
                 ("tool", t + 2, "search", "", 80),                                        # a search over the tree
                 ("call", t + 3, 1000),                                                    # compacted
                 ("call", t + 4, 1200)]
        cleanup.feed(st, data, steps, root, paths)
        day = data["days"][str(t)]
        self.assertEqual(day["files"]["docs/guide.md"][0], 100)        # 400 chars, 100 tokens, read once
        self.assertEqual(day["files"]["docs/guide.md"][1], 200)        # carried by the two calls before compaction
        self.assertEqual(day["files"]["docs/guide.md"][2], 1)          # read at the session's start
        self.assertEqual(day["tree"], 0)                               # the search was dropped at compaction, unread
        self.assertEqual((day["input"], day["sessions"]), (8200, 1))
        cleanup.feed(st, data, [("call", t + 5, 1500)], root, paths)   # the next look: nothing carried from before
        self.assertEqual(data["days"][str(t)]["files"]["docs/guide.md"][1], 200)

    def test_carried_cost_spans_looks_and_lands_on_the_day_it_was_paid(self):
        st, data, paths = {"cwd": str(self.root)}, {"days": {}, "hours": {}}, cleanup._Paths()
        t, root = 20 * DAY, str(self.root)
        cleanup.feed(st, data, [("call", t, 100), ("tool", t, "shell", "head -50 app.py && cat docs/guide.md", 800)], root, paths)
        cleanup.feed(st, data, [("call", t + DAY, 200), ("call", t + DAY + 1, 300)], root, paths)
        self.assertEqual(data["days"][str(t + DAY)]["files"]["app.py"][1], 200)     # 100 tokens x 2 later calls
        self.assertEqual(data["days"][str(t)]["files"]["app.py"][1], 0)


def fake_measure(sessions=40, weeks=2.0, files=None, tree=0.0):
    files = files or {}
    return {"files": files, "tree": tree, "carried": tree + sum(v[1] for v in files.values()), "input": 5e9,
            "sessions": sessions, "weeks": weeks}


class ArithmeticTest(unittest.TestCase):
    def test_start_up_documents_pay_and_a_big_busy_file_does_not(self):
        m = fake_measure(files={"NOW.md": [1e6, 60e6, 20], "method.md": [1e6, 40e6, 15], "board.py": [5e6, 300e6, 30]},
                         tree=600e6)
        sizes = {"NOW.md": (450, 21_000), "method.md": (1100, 18_000), "board.py": (12_000, 207_000)}
        size = lambda fs: tuple(map(sum, zip(*(sizes[f] for f in fs))))
        found = cleanup.assess(m, size, 30_000, ahead=50)
        by = {h["key"]: h for h in found}
        self.assertEqual(by["startup"]["files"], ["NOW.md", "method.md"])        # code read at start is no start-up doc
        self.assertTrue(by["startup"]["pays"])
        self.assertFalse(by["file:board.py"]["pays"])
        self.assertLess(by["file:board.py"]["weeks"][0], by["file:board.py"]["weeks"][1])
        self.assertEqual(found[0]["key"], "startup")
        self.assertFalse(cleanup.assess(m, size, 30_000, ahead=0.5)[0]["pays"])   # the work ends before it pays back

    def test_too_little_evidence_or_too_small_a_saving_says_nothing(self):
        files = {"NOW.md": [1e6, 60e6, 20]}
        size = lambda fs: (450, 21_000)
        self.assertTrue(cleanup.assess(fake_measure(files=files, tree=600e6), size, 30_000, 50)[0]["pays"])
        self.assertEqual(cleanup.assess(fake_measure(files=files, tree=600e6, weeks=0.5), size, 30_000, 50), [])
        self.assertEqual(cleanup.assess(fake_measure(files=files, tree=600e6, sessions=5), size, 30_000, 50), [])
        tiny = {"NOW.md": [1e6, 10e6, 20]}                                           # 1.6% of reading: 0.7% saved
        self.assertFalse(cleanup.assess(fake_measure(files=tiny, tree=600e6), size, 30_000, 50)[0]["pays"])

    def test_a_burst_of_reading_in_one_half_of_the_window_is_no_pace_to_count_on(self):
        files = {"NOW.md": [1e6, 60e6, 20]}
        size = lambda fs: (450, 21_000)
        even = dict(fake_measure(files=files, tree=600e6), halves=[{"files": {"NOW.md": 30e6}, "weeks": 1.0}] * 2)
        self.assertTrue(cleanup.assess(even, size, 30_000, 50)[0]["pays"])
        burst = dict(even, halves=[{"files": {}, "weeks": 1.0}, {"files": {"NOW.md": 60e6}, "weeks": 1.0}])
        found = cleanup.assess(burst, size, 30_000, 50)[0]
        self.assertFalse(found["pays"], "one item's helpers, all in its last days")
        self.assertEqual(found["weeks"][1], cleanup.assess(even, size, 30_000, 50)[0]["weeks"][1], "the central case is the window's")
        now = 1_800_000_000
        days = {str(int(now - k * DAY) // DAY * DAY): {"input": 1, "sessions": 2, "tree": 0, "files": {"NOW.md": [1, 5, 1]}}
                for k in range(14)}
        days[str(int(now - 13 * DAY) // DAY * DAY)]["files"]["brief.md"] = [1, 99, 1]
        m = cleanup.measure({"days": days}, now)
        self.assertEqual(sum(h["files"]["NOW.md"] for h in m["halves"]), 70)
        self.assertEqual([h["files"].get("brief.md", 0) for h in m["halves"]], [99, 0])

    def test_horizon_grows_with_the_plan_and_a_growing_plan_lasts_as_long_again(self):
        self.assertAlmostEqual(cleanup.horizon(10, 8, 4), 10 / 0.5 / 2)            # half an item added per item done
        self.assertAlmostEqual(cleanup.horizon(10, 8, 40), 10 / 0.2 / 2)           # growth counted at most 5x
        self.assertAlmostEqual(cleanup.horizon(2, 40, 38, age=6 * 7 * DAY), 6)     # few open, still growing: its age
        self.assertAlmostEqual(cleanup.horizon(2, 40, 0, age=6 * 7 * DAY), 0.2)    # winding down: what's open
        self.assertEqual(cleanup.per_line(1e9, 50), cleanup.PER_LINE)
        self.assertEqual(cleanup.per_line(1e9, 10_000), 100_000)


class CheckTest(Base):
    def ledger(self, now, guide=60e6, rest=600e6, complete=True):
        days = {}
        for k in range(14):
            d = int((now - (k + 1) * DAY) // DAY * DAY)
            days[str(d)] = {"input": 1e7, "sessions": 4, "tree": rest / 14, "files": {"docs/guide.md": [1e5, guide / 14, 2]}}
        hours = {str(int(now // 3600 * 3600)): 7_000_000, str(int(now - 3600 * 5)): 9_000_000}   # in the pass, before it
        state = {"files": {}, "projects": {str(self.root): {"days": days, "hours": hours}}}
        if complete:
            state["complete"] = now
        board.save_json(cleanup.ledger_path(), state)

    def finish(self, *ids):
        text = (self.root / "ROADMAP.md").read_text()
        for i in ids:
            text = text.replace(f"- [ ] {i} ", f"- [x] {i} ")
        (self.root / "ROADMAP.md").write_text(text)

    def notes(self):
        return [n for n in board.notes(self.root) if n.get("kind") == "cleanup"]

    def test_it_speaks_once_at_a_finished_item_and_records_the_suggestion(self):
        now = time.time()
        self.ledger(now)
        self.assertIsNone(cleanup.check(self.root, now))                # first look: what was done isn't news
        self.finish("R2")
        pick = cleanup.check(self.root, now)
        self.assertEqual(pick["files"], ["docs/guide.md"])
        [note] = self.notes()
        self.assertTrue(note.get("quiet"))
        for part in ("docs/guide.md", "of this project's reading", "pay back in about", "between items",
                     "without a gate", "leaving the Vision as it is", "tell them in a line with these numbers"):
            self.assertIn(part, note["text"])
        self.assertNotIn("skip it for now", note["text"], "a pass that pays at worst is taken, not put to the person")
        said = cleanup.history(self.root)["startup"]
        self.assertEqual((said["note"], said["after"], said["files"]), (note["id"], "R2", ["docs/guide.md"]))
        self.finish("R3")
        self.assertIsNone(cleanup.check(self.root, now + 60))           # said once until it changes
        self.assertEqual(len(self.notes()), 1)

    def test_a_milestones_end_a_few_items_away_is_the_seam_it_waits_for(self):
        now = time.time()
        self.ledger(now)
        cleanup.check(self.root, now)
        self.finish("R2", "R3")                                          # two left in M1: wait for its end
        self.assertIsNone(cleanup.check(self.root, now))
        self.assertEqual(self.notes(), [])
        self.finish("R4", "R5")
        self.assertIsNotNone(cleanup.check(self.root, now))
        self.assertIn("now, at M1's end", self.notes()[0]["text"])

    def test_quiet_where_nothing_pays_and_until_the_transcripts_are_read(self):
        now = time.time()
        self.ledger(now, complete=False)
        cleanup.check(self.root, now)
        self.finish("R2")
        self.assertIsNone(cleanup.check(self.root, now))                 # the ledger is still catching up
        self.ledger(now, guide=2e6)                                      # 0.3% of reading: nothing worth a pass
        self.finish("R3")
        self.assertIsNone(cleanup.check(self.root, now))
        self.assertEqual(self.notes(), [])

    def test_generated_instructions_do_not_make_a_project_cleanup_pass_pay(self):
        now = time.time()
        self.ledger(now)
        shared = "## This project is part of a colony\n" + ("Shared Colony guidance.\n" * 40)
        (self.root / "AGENTS.md").write_text(shared)
        (self.root / "CLAUDE.md").write_text(shared)
        state = cleanup.load()
        for day in state["projects"][str(self.root)]["days"].values():
            day["files"] = {"AGENTS.md": [1e5, 500e6 / 14, 2], "CLAUDE.md": [1e5, 500e6 / 14, 2]}
        board.save_json(cleanup.ledger_path(), state)
        cleanup.check(self.root, now)
        self.finish("R2")
        self.assertIsNone(cleanup.check(self.root, now))
        self.assertEqual(self.notes(), [])

        own = "Use the garden's plot map first.\n" * 10
        (self.root / "AGENTS.md").write_text(own + shared)
        self.finish("R3", "R4", "R5")
        pick = cleanup.check(self.root, now)
        raw = cleanup.measure(state["projects"][str(self.root)], now)
        self.assertEqual(pick["files"], ["AGENTS.md"])
        self.assertEqual(pick["lines"], 10)
        self.assertAlmostEqual(pick["weekly"], raw["files"]["AGENTS.md"][1] / raw["weeks"] * len(own) / len(own + shared))
        self.assertIn("the project's own instructions", self.notes()[0]["text"])

    def test_the_persons_answer_a_taken_pass_and_its_measured_payback_are_kept(self):
        now = time.time()
        self.ledger(now)
        cleanup.check(self.root, now)
        self.finish("R2")
        cleanup.check(self.root, now)
        note = self.notes()[0]
        gate = board.add_gate(self.root, "Take a cleanup pass on docs/guide.md first?", why=f"cleanup {note['id']}",
                              default="Skip for now and carry on")
        board.answer_gate(self.root, gate["id"], "Take it", tell=False)
        t0 = board.epoch(board.gates(self.root)[-1]["answered_at"])
        state = cleanup.load()                                       # every session's input: 1,000 tokens a second
        state["projects"][str(self.root)]["hours"] = {str(int(t0 // 3600 * 3600 + 3600 * k)): 3_600_000 for k in range(-3, 4)}
        board.save_json(cleanup.ledger_path(), state)
        guide = self.root / "docs" / "guide.md"
        def commit(text, message, after):
            guide.write_text(text)
            env = dict(os.environ, GIT_COMMITTER_DATE=f"@{int(t0 + after)} +0000", GIT_AUTHOR_DATE=f"@{int(t0 + after)} +0000")
            subprocess.run(["git", "-C", str(self.root), "commit", "-qam", message], check=True, capture_output=True, env=env)
        commit(guide.read_text() + "one more line\n", "An unrelated edit", 300)      # the file's commits go on around it
        commit("guide line\n" * 200, "Trim the guide", 1800)                      # the pass: half the size
        commit("guide line\n" * 201, "Another edit", 3000)
        self.finish("R3")
        cleanup.check(self.root, now + 60)
        rec = cleanup.history(self.root)["startup"]
        self.assertEqual((rec["chose"]["answer"], rec["chose"]["by"]), ("Take it", "person"))
        self.assertEqual(rec["taken"]["tokens"], len("guide line\n") * 201 // 4)
        self.assertEqual(rec["taken"]["when"], int(t0 + 1800), "the pass's own commit, not the file's last")
        self.assertAlmostEqual(rec["taken"]["cost"], 1_800_000, delta=1000, msg="its half hour, not the hours around it")
        later = now + 8 * DAY                                                       # a week of reading after the pass
        days = {}
        for k in range(7):
            d = int((later - (k + 1) * DAY) // DAY * DAY)
            days[str(d)] = {"input": 1e7, "sessions": 4, "tree": 600e6 / 14, "files": {"docs/guide.md": [1e5, 30e6 / 14, 2]}}
        state = cleanup.load()
        state["projects"][str(self.root)]["days"].update(days)
        board.save_json(cleanup.ledger_path(), state)
        self.finish("R4")
        cleanup.check(self.root, later)
        rec = cleanup.history(self.root)["startup"]
        self.assertLess(rec["measured"]["after"], rec["measured"]["before"])
        self.assertAlmostEqual(rec["measured"]["cost"], 1_800_000, delta=1000)
        self.assertIn("measured since it shrank", self.notes()[-1]["text"])
        self.assertIn("calib", json.loads((self.root / ".board" / "cleanup.json").read_text()))


    def test_a_hotspot_that_shrank_in_other_work_gives_no_pass_cost(self):
        now = time.time()
        self.ledger(now)
        cleanup.check(self.root, now)
        board.append(self.root, "cleanup.jsonl", {"type": "suggested", "key": "startup", "note": "n0", "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now - 10 * DAY)),
                                                  "files": ["docs/guide.md"], "tokens": 1100, "weekly": 30e6, "cost": 5e6})
        (self.root / "docs" / "guide.md").write_text("guide line\n" * 100)
        subprocess.run(["git", "-C", str(self.root), "commit", "-qam", "Rewrite"], check=True, capture_output=True)
        self.finish("R2")
        cleanup.check(self.root, now)
        self.assertIsNone(cleanup.history(self.root)["startup"]["taken"]["cost"])
        self.assertNotIn("calib", json.loads((self.root / ".board" / "cleanup.json").read_text()))


class UpdateTest(Base):
    def test_update_files_each_sessions_reading_under_its_project_and_reads_on(self):
        now = time.time()
        path = self.base / "claude" / "projects" / "-garden" / "s.jsonl"
        claude_rows(str(self.root), now - 3600, path, [(100, ("Read", {"file_path": str(self.root / "docs/guide.md")}, 400)),
                                                       (200, None), (300, None)])
        other = self.base / "claude" / "projects" / "-elsewhere" / "o.jsonl"
        claude_rows(str(self.base / "elsewhere"), now - 3600, other, [(100, ("Read", {"file_path": "/etc/hosts"}, 400))])
        self.assertTrue(cleanup.update(budget=30, now=now))
        state = cleanup.load()
        data = state["projects"][str(self.root)]
        m = cleanup.measure(data, now)
        self.assertEqual(m["files"]["docs/guide.md"][:2], [100, 200])
        self.assertEqual(set(state["projects"]), {str(self.root)})
        self.assertTrue(state["complete"])
        with path.open("a") as fh:
            fh.write(json.dumps({"type": "assistant", "cwd": str(self.root), "timestamp": stamp(now - 60), "message": {
                "id": "late", "content": [], "usage": {"input_tokens": 400}}}) + "\n")
        cleanup.update(budget=30, now=now)
        m = cleanup.measure(cleanup.load()["projects"][str(self.root)], now)
        self.assertEqual(m["files"]["docs/guide.md"][1], 300)                     # one more call carried it
        self.assertEqual(cleanup.load()["files"][str(other)]["root"], "")              # a session outside any project


class SweepTest(Base):
    """The daily maintenance check's scratch sweep (R210): a project's temp folder and Claude Code's scratch for it,
    an entry due when nothing in it changed for days and no program is inside; removed only once the person allows."""

    def setUp(self):
        super().setUp()
        from colony import maintenance, scratch
        self.m = maintenance
        self.enterContext(patch.object(scratch, "user_services", return_value={}))
        temp = patch.object(maintenance, "TEMP", self.base / "tmp" / f"colony-{os.getuid()}")   # never /tmp's own
        temp.start()
        self.addCleanup(temp.stop)
        (self.base / "tmp").mkdir()
        self.now = time.time() + 10 * DAY           # what is written now is ten days old then (a ctime can't be set back)
        self.temp = maintenance.temp_dir(self.root, make=True)
        for name in ("old", "new", "busy"):
            (self.temp / name).mkdir()
            (self.temp / name / "f").write_bytes(b"x" * 9000)
        os.utime(self.temp / "new" / "f", (self.now - DAY, self.now - DAY))      # touched a day ago
        self.outside = self.base / "outside"
        self.outside.mkdir()
        (self.outside / "keep").write_text("not the sweep's")
        (self.temp / "away").symlink_to(self.outside)
        from colony.migrate import claude_key
        cc = self.base / "tmp" / f"claude-{os.getuid()}"
        self.session = cc / claude_key(board.workdir(self.root)) / "s1"
        (self.session / "scratchpad").mkdir(parents=True)
        (self.session / "scratchpad" / "out").write_bytes(b"x" * 9000)
        (cc / "-elsewhere" / "s2").mkdir(parents=True)          # another folder's: no project's
        held = subprocess.Popen(["sleep", "60"], cwd=self.temp / "busy")   # a program working inside
        self.addCleanup(held.wait)
        self.addCleanup(held.kill)

    def test_only_untouched_entries_with_no_program_inside_are_due_and_nothing_goes_while_removal_is_off(self):
        got = self.m.sweep(self.now)
        row = got["projects"][str(self.root)]
        self.assertEqual(row["due"]["count"], 3, "old, the link (as itself) and Claude's old session")
        self.assertGreaterEqual(row["due"]["bytes"], 18000)
        self.assertEqual((row["freed"], got["removal"]), ({"bytes": 0, "count": 0}, 0))
        for p in ("old", "new", "busy", "away"):
            self.assertTrue(os.path.lexists(self.temp / p), f"{p}: nothing removed while the setting is off")
        self.assertTrue(self.session.exists())
        self.assertEqual(json.loads((board.home() / "maintenance.json").read_text())["due"], got["due"])
        self.assertFalse(self.m.due(self.now + 60), "run tonight: not again until the next night")

    def test_a_project_folder_outside_tmp_is_made_and_swept_and_the_one_it_had_in_tmp_drains(self):
        was = self.temp
        with patch.object(self.m, "WORK", self.base / "home" / ".colony"):
            self.assertEqual(self.m.temp_dirs(self.root), [was], "none made yet")
            now = self.m.temp_dir(self.root, make=True)
            self.assertEqual((now.parent, now.name), (self.base / "home" / ".colony", was.name))
            self.assertEqual([os.stat(d).st_mode & 0o777 for d in (now.parent, now)], [0o700, 0o700])
            self.assertEqual(self.m.temp_dirs(self.root), [now, was])
            (now / "stale").write_bytes(b"x" * 9000)
            from colony.migrate import claude_key
            ran = now / f"claude-{os.getuid()}" / claude_key(self.root) / "s9"
            ran.mkdir(parents=True)
            (ran / "out").write_text("x")
            board.set_setting("scratch_clear", "3")
            self.m.sweep(self.now)
            self.assertFalse((now / "stale").exists() or ran.exists() or (was / "old").exists())
            self.assertTrue((was / "busy").exists() and (was / "new").exists(), "what is in use there stays")
            shutil.rmtree(was)
            self.assertEqual(self.m.temp_dirs(self.root), [now])
            shutil.rmtree(now.parent)
            now.parent.symlink_to(self.base / "home")
            self.assertIsNone(self.m.temp_dir(self.root, make=True), "never through a link")

    def test_with_removal_on_only_the_due_entries_go(self):
        board.set_setting("scratch_clear", "3")
        got = self.m.sweep(self.now)
        self.assertEqual(got["freed"]["count"], 3)
        self.assertEqual(got["due"]["count"], 0)
        self.assertFalse(os.path.lexists(self.temp / "old"))
        self.assertFalse(os.path.lexists(self.temp / "away"))
        self.assertFalse(self.session.exists())
        self.assertTrue((self.temp / "new" / "f").exists() and (self.temp / "busy" / "f").exists())
        self.assertEqual((self.outside / "keep").read_text(), "not the sweep's", "a link's target is never followed")
        self.assertTrue((self.base / "tmp" / f"claude-{os.getuid()}" / "-elsewhere" / "s2").exists())

    def test_an_idle_project_that_finished_nothing_and_has_nothing_due_is_skipped(self):
        from colony import hibernate
        board.set_setting("scratch_clear", "3")
        self.m.sweep(self.now)
        (self.temp / "later").mkdir()                  # due by the next night, but the project did nothing since
        with patch.object(hibernate, "last_turn", return_value=0.0):
            self.m.sweep(self.now + DAY)
            self.assertTrue((self.temp / "later").exists(), "skipped: no work at all")
            self.assertEqual(self.m.state()["projects"][str(self.root)]["at"], self.now)
            (self.root / "ROADMAP.md").write_text(PLAN.replace("- [ ] R2 Soil", "- [x] R2 Soil"))
            self.m.sweep(self.now + 2 * DAY)
        self.assertFalse((self.temp / "later").exists(), "an item finished since: swept")

    def spares(self):
        """An entry an open item's notes name, one holding a worktree with uncommitted work and one holding a clean
        one (both of a repository elsewhere), and the session its console would resume."""
        (self.temp / "evidence").mkdir()
        (self.temp / "evidence" / "run.log").write_text("measured")
        (self.root / "roadmap").mkdir()
        (self.root / "roadmap" / "R2.md").write_text(f"# R2 Soil\n\nThe log: {self.temp / 'evidence' / 'run.log'}\n")
        (self.root / "roadmap" / "R1.md").write_text(f"# R1 Seeds\n\n{self.temp / 'old'}\n")   # done: not a spare
        for name in ("dirty", "clean"):
            subprocess.run(["git", "-C", str(self.root), "worktree", "add", "-q", "-b", name, str(self.temp / name / "wt")],
                           check=True, capture_output=True)
        (self.temp / "dirty" / "wt" / "draft.txt").write_text("not committed")
        then = time.time() + 10 * DAY
        self.now = then + DAY                     # the worktrees, just made, ten days old by then too
        import json as _json
        (board.home() / "conversations.json").write_text(_json.dumps({str(self.root): {
            "conversation": "s1", "transcript": str(self.base / "t.jsonl"), "provider": "claude"}}))
        (self.base / "t.jsonl").write_text(_json.dumps({"type": "user", "message": {"content": "hi"}}) + "\n")

    def test_the_live_session_what_open_notes_name_and_uncommitted_worktrees_are_spared(self):
        self.spares()
        board.set_setting("scratch_clear", "3")
        got = self.m.sweep(self.now)["projects"][str(self.root)]
        self.assertEqual({k: v["paths"] for k, v in got["spared"].items()},
                         {"live": [str(self.session)], "cited": [str(self.temp / "evidence")],
                          "dirty": [str(self.temp / "dirty")]})
        self.assertTrue(self.session.exists() and (self.temp / "evidence" / "run.log").exists())
        self.assertTrue((self.temp / "dirty" / "wt" / "draft.txt").exists())
        self.assertFalse((self.temp / "clean").exists() or (self.temp / "old").exists(), "a clean worktree goes")
        listed = subprocess.run(["git", "-C", str(self.root), "worktree", "list"], capture_output=True, text=True).stdout
        self.assertNotIn(str(self.temp / "clean"), listed, "git's list put right after")
        self.assertIn(str(self.temp / "dirty"), listed)

    def test_a_worktree_whose_commits_are_on_no_branch_is_spared_until_one_has_them(self):
        from colony import mail
        self.spares()
        board.set_setting("scratch_clear", "3")
        board.set_setting("messaging", "on")
        tree = self.temp / "clean" / "wt"
        git = lambda *a: subprocess.run(["git", "-C", str(tree), "-c", "user.name=t", "-c", "user.email=t@t", *a],
                                        check=True, capture_output=True)
        git("checkout", "-q", "--detach")
        git("commit", "-q", "--allow-empty", "-m", "only here")
        got = self.m.sweep(self.now)["projects"][str(self.root)]
        self.assertIn(str(self.temp / "clean"), got["spared"]["dirty"]["paths"])
        self.assertIn("commits on no branch", "".join(m["text"] for m in mail.inbox(self.root)))
        git("branch", "kept")
        with patch.object(self.m, "_idle_since", return_value=False):
            self.m.sweep(self.now)
        self.assertFalse((self.temp / "clean").exists())

    def test_the_agent_is_told_once_of_each_spared_path_while_removal_is_off_too(self):
        from colony import mail
        self.spares()
        board.set_setting("messaging", "on")
        self.m.sweep(self.now)
        said = [m for m in mail.inbox(self.root) if m["from"] == "colony"]
        self.assertEqual(len(said), 1)
        self.assertTrue(said[0]["quiet"])
        for p in (self.temp / "evidence", self.temp / "dirty"):
            self.assertIn(str(p), said[0]["text"])
        self.assertIn("R2's notes", said[0]["text"])
        self.assertIn("24 hours", said[0]["text"])
        self.assertIn(".board/work/", said[0]["text"])
        self.assertNotIn(str(self.session), said[0]["text"], "the live session is the agent's own: nothing to say")
        self.m.sweep(self.now + DAY)
        self.assertEqual(len([m for m in mail.inbox(self.root) if m["from"] == "colony"]), 1, "said once")
        self.assertEqual(self.m.state()["told"][str(self.root)], sorted([str(self.temp / "dirty"), str(self.temp / "evidence")]))

    def test_notice_uses_the_cleanup_age_without_suggesting_permission_is_pending(self):
        from colony import mail
        with patch.object(mail, "send") as send:
            for days, age in [(1, "24 hours"), (7, "7 days")]:
                self.m._tell(self.root, [("draft", "uncommitted work")], days)
                text = send.call_args.args[1]
                self.assertIn(age, text)
                self.assertNotIn("once the person allows", text)


class SharedSweepTest(Base):
    def setUp(self):
        super().setUp()
        from colony import maintenance, scratch
        self.m = maintenance
        self.s = scratch
        self.services_reader = scratch.user_services
        self.enterContext(patch.object(scratch, "user_services", return_value={}))
        self.temp = self.base / "tmp"
        self.temp.mkdir()
        swap = patch.object(maintenance, "TEMP", self.temp / f"colony-{os.getuid()}")
        swap.start()
        self.addCleanup(swap.stop)
        self.now = time.time() + 10 * DAY

    def scratch(self, name):
        path = self.temp / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x" * 9000)
        return path

    def test_unclaimed_counts_only_with_removal_off_then_clears_only_untouched_entries(self):
        old = self.scratch("old")
        new = self.scratch("new/deep/file")
        os.utime(new, (self.now - DAY, self.now - DAY))
        target = self.base / "outside"
        target.mkdir()
        link = self.temp / "link"
        link.symlink_to(target)
        dangling = self.temp / "dangling"
        dangling.symlink_to(target / "missing")
        expected = {"count": 3, "bytes": sum(p.lstat().st_blocks * 512 for p in (old, link, dangling))}
        got = self.m.sweep(self.now)
        self.assertEqual(got["due"], expected)
        self.assertEqual(got["unclaimed"]["due"], expected)
        self.assertEqual(got["projects"][str(self.root)]["due"]["count"], 0)
        self.assertEqual(self.m.state()["unclaimed"], got["unclaimed"])
        self.assertTrue(old.exists() and link.is_symlink() and dangling.is_symlink())
        board.set_setting("scratch_clear", "3")
        got = self.m.sweep(self.now + 60)
        self.assertEqual(got["freed"], expected)
        self.assertEqual(got["unclaimed"]["freed"], expected)
        self.assertFalse(old.exists() or link.is_symlink() or dangling.is_symlink())
        self.assertTrue(new.exists() and target.is_dir())
        self.assertEqual(got["temp_skipped"]["recent"], 1)

    def test_what_is_still_read_waits_but_a_worktrees_reads_and_a_runs_own_do_not_count(self):
        subprocess.run(["git", "-C", str(self.root), "worktree", "add", "-q", "-b", "side", str(self.temp / "tree")],
                       check=True, capture_output=True)
        (self.root / "f").write_text("x")
        script, run = self.scratch("checks/join.py"), self.scratch("run/out")
        beside = self.scratch("mixed/checks/join.py")
        subprocess.run(["git", "-C", str(self.root), "worktree", "add", "-q", "-b", "mixed", str(self.temp / "mixed" / "wt")],
                       check=True, capture_output=True)
        written = time.time()
        self.now = written + 3 * DAY

        def read(path, at):
            os.utime(path, (at, path.stat().st_mtime))
        read(script, self.now - 1.5 * DAY)               # relatime: the last read may be a day later than it says
        read(beside, self.now - 0.5 * DAY)
        for f in (self.temp / "tree").iterdir():
            read(f, self.now - 0.5 * DAY)                # the backup
        read(run, written + 600)
        board.set_setting("scratch_clear", "1")
        got = self.m.sweep(self.now)
        rows = [*got["shared"].values(), got["unclaimed"]]
        self.assertEqual({p for row in rows for p in row["spared"].get("read", {}).get("paths", ())},
                         {str(self.temp / "checks"), str(self.temp / "mixed")})
        self.assertFalse((self.temp / "tree").exists() or (self.temp / "run").exists())
        self.m.sweep(self.now + 2 * DAY)
        self.assertFalse((self.temp / "checks").exists() or (self.temp / "mixed").exists(), "no longer read: goes")

    def test_age_uses_ctime_and_the_configured_days(self):
        old_mtime = self.scratch("old-mtime")
        os.utime(old_mtime, (self.now - 30 * DAY, self.now - 30 * DAY))
        board.set_setting("scratch_clear", "14")
        self.assertEqual(self.m.sweep(self.now)["temp_skipped"], {"recent": 1})
        self.assertTrue(old_mtime.exists())
        board.set_setting("scratch_clear", "7")
        self.assertEqual(self.m.sweep(self.now + DAY)["unclaimed"]["freed"]["count"], 1)

    def test_system_names_managed_containers_and_sockets_stay(self):
        names = (".X11-unix", ".hidden", "systemd-private-a", "snap-private-tmp", "ssh-agent", "tmux-1000",
                 "codex-bwrap-lock", "pulse-runtime", "dbus-agent", "runtime-user")
        reserved = [self.scratch(name + "/data") for name in names]
        reserved += [self.scratch(self.m.TEMP.name + "/unknown/data"),
                     self.scratch(f"claude-{os.getuid()}/unknown/data")]
        with socket.socket(socket.AF_UNIX) as sock:
            sock.bind(str(self.temp / "socket"))
        board.set_setting("scratch_clear", "3")
        got = self.m.sweep(self.now)
        self.assertEqual(got["temp_skipped"], {"reserved": len(names), "managed": 2, "socket": 1})
        self.assertEqual(got["freed"]["count"], 0)
        self.assertTrue(all(p.exists() for p in reserved) and (self.temp / "socket").exists())

    def test_foreign_owner_is_excluded(self):
        path = self.scratch("foreign")
        board.set_setting("scratch_clear", "3")
        with patch.object(self.m.os, "getuid", return_value=os.getuid() + 1):
            got = self.m.sweep(self.now)
        self.assertEqual(got["temp_skipped"], {"foreign": 1})
        self.assertEqual(got["freed"]["count"], 0)
        self.assertTrue(path.exists())

    def test_process_working_in_an_entry_or_holding_a_file_spares_it(self):
        cwd = self.scratch("cwd/child/data").parent
        opened = self.scratch("open-file/child/data")
        with subprocess.Popen(["python3", "-I", "-c", "import sys\nwith open(sys.argv[1]):\n print('ready', flush=True)\n sys.stdin.read()",
                               str(opened)], cwd=cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as child:
            try:
                self.assertEqual(child.stdout.readline(), "ready\n")
                board.set_setting("scratch_clear", "3")
                got = self.m.sweep(self.now)["unclaimed"]
                self.assertEqual(got["spared"]["held"]["paths"], [str(self.temp / p) for p in ("cwd", "open-file")])
                self.assertEqual(got["freed"]["count"], 0)
            finally:
                child.stdin.close()

    def test_open_notes_from_an_idle_project_protect_shared_paths(self):
        other = self.base / "other"
        (other / "roadmap").mkdir(parents=True)
        (other / "ROADMAP.md").write_text(PLAN)
        board.save_registry(dict(roots=[], projects=[str(self.root), str(other)], settings={"scratch_clear": 3}))
        self.m.sweep(self.now)
        cited = self.scratch("with space/data")
        similar = self.scratch("with space-too")
        shorter = self.scratch("path")
        longer = self.scratch("path-other")
        done = self.scratch("done")
        (other / "roadmap" / "R2.md").write_text(f"Evidence `{cited}` and `{longer}`\n")
        (other / "roadmap" / "R1.md").write_text(str(done))
        with patch.object(self.m, "_idle_since", return_value=True):
            got = self.m.sweep(self.now + DAY)
        self.assertEqual(got["shared"][str(other)]["spared"]["cited"]["paths"], [str(longer), str(cited.parent)])
        self.assertTrue(cited.exists() and longer.exists())
        self.assertFalse(similar.exists() or shorter.exists() or done.exists())
        self.assertEqual(got["projects"][str(other)]["at"], self.now)

    def test_dirty_worktrees_survive_and_clean_linked_worktrees_are_pruned(self):
        for name in ("dirty", "clean"):
            subprocess.run(["git", "-C", str(self.root), "worktree", "add", "-qb", name, str(self.temp / name / "wt")],
                           check=True, capture_output=True)
        dirty = self.scratch("dirty/wt/untracked")
        standalone = self.temp / "standalone"
        subprocess.run(["git", "init", "-q", str(standalone)], check=True, capture_output=True)
        self.scratch("standalone/untracked")
        board.set_setting("scratch_clear", "3")
        got = self.m.sweep(self.now)
        owned = got["shared"][str(self.root)]
        self.assertEqual(owned["spared"]["dirty"]["paths"], [str(self.temp / "dirty")])
        self.assertEqual(owned["freed"]["count"], 1)
        self.assertEqual(got["unclaimed"]["spared"]["dirty"]["paths"], [str(standalone)])
        self.assertTrue(dirty.exists() and standalone.exists())
        self.assertFalse((self.temp / "clean").exists())
        listed = subprocess.check_output(["git", "-C", str(self.root), "worktree", "list"], text=True)
        self.assertNotIn(str(self.temp / "clean"), listed)

    def test_an_old_copy_with_unsaved_changes_is_asked_about_weekly_then_kept_in_the_project_and_cleared(self):
        from colony import mail
        git = lambda *a, at=self.root: subprocess.run(["git", "-C", str(at), *a], check=True, capture_output=True, text=True).stdout
        (self.root / "told.txt").write_text("before")
        (self.root / ".gitignore").write_text("ignored\n")
        git("add", "told.txt", ".gitignore"); git("commit", "-qm", "base")
        wt = self.temp / "copy" / "wt"
        git("worktree", "add", "-qb", "copy", str(wt))
        (wt / "told.txt").write_text("staged"); git("add", "told.txt", at=wt)
        (wt / "told.txt").write_text("changed")
        (wt / "new").mkdir(); (wt / "new" / "file").write_bytes(b"\0whole\n"); (wt / "new" / "run").write_text("#!/bin/sh")
        (wt / "new" / "run").chmod(0o755)
        (wt / "ignored").write_text("x")
        big = self.temp / "big" / "wt"
        git("worktree", "add", "-qb", "big", str(big))
        (big / "data").write_bytes(b"x" * 5000)
        board.set_setting("scratch_clear", "1")
        sent = []
        with patch.object(mail, "send", side_effect=lambda to, text, **kw: sent.append((text, kw))), \
                patch.object(self.m, "KEEP_MOST", 4000):
            t = time.time()
            self.m.sweep(t + 2 * DAY)
            self.assertFalse(any("colony scratch --clear" in s for s, _ in sent), "not old yet")
            sent.clear()
            self.m.sweep(t + 8 * DAY)
            self.assertEqual(len(sent), 1, sent)
            self.assertTrue(str(self.temp / "copy") in sent[0][0] and str(self.temp / "big") in sent[0][0])
            self.assertTrue(sent[0][1]["quiet"], "it wakes no one")
            for d in (9, 15, 21):
                self.m.sweep(t + d * DAY)
            self.assertEqual(len(sent), 1, "each is asked about once")
            self.assertTrue(wt.exists())
            got = self.m.sweep(t + 22 * DAY + 60)
        self.assertFalse((self.temp / "copy").exists())
        kept, = got["shared"][str(self.root)]["kept"]
        ref, = kept["refs"]
        self.assertTrue(ref.startswith("refs/colony/kept/") and ref.endswith("/copy-wt"))
        back = self.base / "back"
        git("worktree", "add", "-q", "--detach", str(back), ref)
        self.assertEqual((back / "told.txt").read_text(), "changed")
        self.assertEqual((back / "new" / "file").read_bytes(), b"\0whole\n")
        self.assertTrue(os.access(back / "new" / "run", os.X_OK))
        self.assertFalse((back / "ignored").exists())
        self.assertEqual(git("show", f"{ref}^2:told.txt"), "staged", "what was staged apart is kept too")
        self.assertEqual(git("rev-parse", f"{ref}^1"), git("rev-parse", "copy"))
        self.assertTrue(big.exists(), "too much for a repository: it stays")
        self.assertIn(str(self.temp / "big"), got["shared"][str(self.root)]["spared"]["dirty"]["paths"])

    def test_a_kept_copy_is_neither_asked_about_nor_cleared_and_clear_deletes_only_the_projects_own(self):
        from colony import mail
        for name in ("mine", "leased"):
            subprocess.run(["git", "-C", str(self.root), "worktree", "add", "-qb", name, str(self.temp / name)],
                           check=True, capture_output=True)
            (self.temp / name / "new").write_text("x")
        board.set_setting("scratch_clear", "1")
        t = time.time()
        self.s.keep(self.temp / "leased", self.root, "14d", "still comparing", now=t)
        with patch.object(mail, "send") as send:
            self.m.sweep(t + 8 * DAY)
        self.assertIn(str(self.temp / "mine"), send.call_args[0][1])
        self.assertNotIn(str(self.temp / "leased"), send.call_args[0][1])
        with self.assertRaisesRegex(ValueError, "lease"):
            self.s.clear(self.temp / "leased", self.root)
        with self.assertRaisesRegex(ValueError, "not in a scratch folder"):
            self.s.clear(self.root, self.root)
        other = self.base / "other"
        other.mkdir()
        board.track(other)
        with self.assertRaisesRegex(ValueError, "work copy of"):
            self.s.clear(self.temp / "mine", other)
        with self.assertRaisesRegex(ValueError, "another project's"):
            self.s.clear(self.m.temp_dir(self.root, make=True), other)
        busy = subprocess.Popen(["sleep", "60"], cwd=self.temp / "mine")
        with self.assertRaisesRegex(ValueError, "working in"):
            self.s.clear(self.temp / "mine", self.root)
        busy.kill(); busy.wait()
        self.s.clear(self.temp / "mine", self.root)
        self.assertFalse((self.temp / "mine").exists())
        listed = subprocess.check_output(["git", "-C", str(self.root), "worktree", "list"], text=True)
        self.assertNotIn(str(self.temp / "mine"), listed)

    def test_current_conversation_scratch_inside_a_shared_entry_is_spared(self):
        scratch = self.scratch("conversation/session-1/scratchpad/data")
        (board.home() / "conversations.json").write_text(json.dumps({str(self.root): {
            "conversation": "session-1", "provider": "claude", "transcript": str(self.base / "chat.jsonl")}}))
        (self.base / "chat.jsonl").write_text('{"type":"user","message":{"content":"hi"}}\n')
        board.set_setting("scratch_clear", "3")
        got = self.m.sweep(self.now)["shared"][str(self.root)]
        self.assertEqual(got["spared"]["live"]["paths"], [str(self.temp / "conversation")])
        self.assertTrue(scratch.exists())

    def test_removal_setting_is_rechecked_before_unlinking(self):
        path = self.scratch("old")
        with patch.object(self.m, "allowed", side_effect=[3, 0]):
            got = self.m.sweep(self.now)["unclaimed"]
        self.assertEqual(got["due"]["count"], 1)
        self.assertEqual(got["freed"]["count"], 0)
        self.assertTrue(path.exists())

    def test_default_24_hours_and_migration_of_the_previous_allowance(self):
        direct = self.scratch("direct")
        private = self.m.temp_dir(self.root, make=True) / "private"
        private.write_text("scratch")
        now = time.time()
        with patch.object(self.m, "_idle_since", return_value=False):
            self.assertEqual(self.m.sweep(now + DAY - 60)["due"]["count"], 0)
            self.assertEqual(self.m.sweep(now + DAY + 60)["due"]["count"], 2)
        board.save_registry(dict(roots=[], projects=[str(self.root)], settings={"scratch_clear": 3}))
        self.assertEqual(self.m.allowed(), 1)
        self.assertEqual(self.m.sweep(now + DAY + 120)["freed"]["count"], 2)
        self.assertFalse(direct.exists() or private.exists())
        board.set_setting("scratch_clear", "3")
        self.assertEqual(self.m.allowed(), 3, "a new explicit setting is kept")

    def test_a_renewed_lease_protects_nested_scratch_and_expires_while_idle(self):
        direct = self.scratch("shared/data")
        private = self.m.temp_dir(self.root, make=True) / "private"
        private.write_text("scratch")
        board.set_setting("scratch_clear", "1")
        for path in (direct, private):
            self.s.keep(path, self.root, "1d", "first pass", now=self.now - DAY)
            self.s.keep(path, self.root, "3d", "rerun", now=self.now)
        got = self.m.sweep(self.now + DAY)
        self.assertEqual({row["why"] for row in got["leases"]}, {"rerun"})
        self.assertEqual(len(got["leases"]), 2)
        self.assertEqual(got["shared"][str(self.root)]["spared"]["lease"]["paths"], [str(direct.parent)])
        self.assertEqual(got["projects"][str(self.root)]["spared"]["lease"]["paths"], [str(private)])
        self.assertEqual(self.m.state()["leases"], got["leases"])
        with patch.object(self.m, "_idle_since", return_value=True):
            expired = self.m.sweep(self.now + 3 * DAY)
        self.assertEqual(expired["leases"], [])
        self.assertEqual(expired["freed"]["count"], 2)
        self.assertFalse(direct.exists() or private.exists())

    def test_lease_command_records_requester_and_reason_lists_and_releases(self):
        import contextlib
        import io
        from colony import cli
        path = self.scratch("held-by-lease")
        output = io.StringIO()
        with patch.object(board, "root_of", return_value=self.root), patch.dict(os.environ, {"COLONY_HAND": "helper-id"}), \
                contextlib.redirect_stdout(output):
            self.assertEqual(cli.main(["scratch", "--keep", str(path), "--for", "14d", "--why", "keep the figures"]), 0)
            self.assertEqual(cli.main(["scratch", "--list"]), 0)
            for args in (("--for", "15d", "--why", "too long"), ("--for", "3d"), ("--why", "missing duration")):
                with self.assertRaises(SystemExit):
                    cli.main(["scratch", "--keep", str(path), *args])
            self.assertEqual(cli.main(["scratch", "--release", str(path)]), 0)
        self.assertIn("helper-id", output.getvalue())
        self.assertIn("keep the figures", output.getvalue())
        self.assertEqual(self.s.leases(), [])
        board.set_setting("scratch_clear", "1")
        self.assertEqual(self.m.sweep(self.now)["freed"]["count"], 1)

    def test_a_lease_created_during_the_scan_prevents_removal(self):
        path = self.scratch("late-lease")
        real_held = self.m._held
        board.set_setting("scratch_clear", "1")

        def held(folders):
            if isinstance(folders, list):
                self.s.keep(path, self.root, "1d", "late protection", now=self.now)
            return real_held(folders)

        with patch.object(self.m, "_held", side_effect=held):
            got = self.m.sweep(self.now)
        self.assertEqual(got["freed"]["count"], 0)
        self.assertEqual(got["unclaimed"]["spared"]["lease"]["paths"], [str(path)])
        self.assertEqual([row["path"] for row in got["leases"]], [str(path)])
        self.assertTrue(path.exists())

    def test_showcase_library_and_service_references_survive_and_are_named_once(self):
        from colony import mail, pins, showcase
        shown = self.scratch("shown/copy.html")
        pinned = self.scratch("library/path with space")
        working = self.scratch("working-deploy/data")
        command = self.scratch("command-deploy assets/app.py")
        unrelated = self.scratch("unrelated")
        board.append(self.root, showcase.FILE, dict(type="entry", id="s1", link=str(shown) + "#section"))
        pin = pins.add(self.root, pinned.as_uri(), title="Reference")
        pins.archive(self.root, pin["id"])
        unit = ["demo.service", "", "loaded", "active", "running", "", "/unit/demo"]
        commands = [str(working.parent), [["/bin/sh", ["/bin/sh", "-c", f'run "{command}" {self.root / "app.py"}']]]]
        board.set_setting("scratch_clear", "1")
        board.set_setting("messaging", "on")
        with patch.object(self.s, "user_services", wraps=self.services_reader), \
                patch.object(self.s, "_bus", side_effect=[[[[unit]]], commands] * 2):
            got = self.m.sweep(self.now)
            self.m.sweep(self.now + DAY)
        spared = got["shared"][str(self.root)]["spared"]
        self.assertEqual(spared["showcase"]["paths"], [str(shown.parent)])
        self.assertEqual(spared["library"]["paths"], [str(pinned.parent)])
        self.assertEqual(spared["service"]["paths"], [str(command.parent), str(working.parent)])
        self.assertTrue(all(p.exists() for p in (shown, pinned, working, command)))
        self.assertFalse(unrelated.exists())
        notices = mail.inbox(self.root)
        self.assertEqual(len(notices), 1)
        self.assertIn("Keep the linked files in the project folder", notices[0]["text"])
        self.assertIn("Keep demo files in the project folder", notices[0]["text"])

    def test_project_folders_inside_temp_keep_their_contents(self):
        path = self.scratch("workspace/project/data")
        archived = self.scratch("archive/project/data")
        root = path.parent
        board.save_registry(dict(roots=[], projects=[str(self.root), str(root)], settings={"scratch_clear": 1}))
        board._archived(archived.parent, {"at": board.now(), "why": "finished"})
        self.assertEqual(self.m.sweep(self.now)["temp_skipped"], {"managed": 1, "project": 1})
        self.assertTrue(path.exists() and archived.exists())

    def test_failed_service_check_defers_removal(self):
        path = self.scratch("old")
        board.set_setting("scratch_clear", "1")
        with patch.object(self.s, "user_services", return_value=None):
            got = self.m.sweep(self.now)
        self.assertFalse(got["services_checked"])
        self.assertEqual(got["due"]["count"], 1)
        self.assertTrue(path.exists())


class FactsTest(Base):
    """The program facts colony rests on (R238): each probe's reading kept night to night in colony's home; a changed
    one is one note to colony's own agent, said once; a probe that errs is unknown, never a change. No program runs
    here: each probe's program side is stood in for."""

    def setUp(self):
        super().setUp()
        from colony import maintenance
        self.m = maintenance
        self.colony = self.base / "colony"
        (self.colony / ".board").mkdir(parents=True)
        board.save_registry(dict(roots=[], projects=[str(self.root), str(self.colony)], settings={"messaging": False}))
        for p in (patch.object(providers, "SOURCE", self.colony), patch.object(providers, "installed", return_value=True)):
            p.start()
            self.addCleanup(p.stop)
        self.readings = {}                            # {fact key: a reading other than it was built on, or an error}
        self.stand_ins = [patch.object(prov, name, side_effect=self.reading(name, key))
                          for key, prov in providers.PROVIDERS.items()
                          for name in {f.probe for f in providers.FACTS if f.program == key and f.probe}]
        for key, prov in providers.PROVIDERS.items():
            self.stand_ins.append(patch.object(prov, "version", return_value=f"{key} 1.0"))
        for p in self.stand_ins:
            p.start()
        self.addCleanup(self.unstand)

    def unstand(self):
        """The probes as they are, with nothing stood in for them."""
        for p in self.stand_ins:
            p.stop()
        self.stand_ins = []

    def reading(self, name, program):
        def probe():
            f = next(f for f in providers.FACTS if f.probe == name and f.program == program)
            got = self.readings.get(f.key, f.expect)
            if isinstance(got, Exception):
                raise got
            return got, f"saw {json.dumps(got)}"
        return probe

    def notes(self):
        try:
            return [json.loads(line) for line in (self.colony / ".board" / "notes.jsonl").read_text().splitlines()]
        except OSError:
            return []

    def test_every_fact_has_a_probe_or_says_why_not_and_what_rests_on_it(self):
        keys = [f.key for f in providers.FACTS]
        self.assertEqual(len(keys), len(set(keys)))
        self.assertGreaterEqual(len(keys), 7, "the six found by accident, and R223's control")
        for f in providers.FACTS:
            self.assertTrue(f.says and f.rests and f.source and f.program in providers.PROVIDERS, f.key)
            self.assertTrue(bool(f.probe) != bool(f.unprobed), f"{f.key}: a probe, or why there is none")
            if f.probe:
                self.assertTrue(callable(getattr(providers.get(f.program), f.probe)), f.key)
                self.assertEqual(json.loads(json.dumps(f.expect)), f.expect, f"{f.key}: its reading is kept as JSON")

    def test_each_changed_reading_is_one_note_naming_it_and_not_again_the_next_night(self):
        self.m.facts(1000)
        self.assertEqual(self.notes(), [], "all as colony was built on: nothing to say")
        changed = {"claude-hook-shown": {"whole": True, "cut": False},             # its limit raised
                   "codex-hook-shown": {"whole": False, "cut": True},              # its limit lowered
                   "codex-compaction": {"told": False, "at_88": False, "at_92": True},
                   "codex-credits-reported": {"credits": True, "hasCredits": False},  # its key renamed
                   "codex-start-controls": ["TurnStartParams.creditLimit"],
                   "codex-repeated-count": {"same_total": False}}
        self.assertEqual(set(changed), {f.key for f in providers.FACTS if f.probe}, "every probe is made to change")
        for night, (key, value) in enumerate(changed.items(), start=2):
            self.readings[key] = value
            self.m.facts(1000 * night)
            said = [n for n in self.notes() if key in n["text"]]
            self.assertEqual(len(said), 1, key)
            fact = next(f for f in providers.FACTS if f.key == key)
            self.assertEqual((said[0]["author"], said[0]["kind"]), ("colony", "fact"))
            for words in (fact.says, fact.rests, json.dumps(value), json.dumps(fact.expect)):
                self.assertIn(words, said[0]["text"], key)
            self.m.facts(1000 * night + 500)
            self.assertEqual(len([n for n in self.notes() if key in n["text"]]), 1, f"{key}: said once")
        self.assertEqual(len(self.notes()), len(changed))
        self.assertFalse((self.root / ".board" / "notes.jsonl").exists(), "a project's own agent hears none of it")
        self.assertEqual(self.m.facts_state()["facts"]["codex-start-controls"]["value"], ["TurnStartParams.creditLimit"])

    def test_a_probe_that_errs_is_unknown_and_never_a_change(self):
        self.m.facts(1000)
        self.readings["claude-hook-shown"] = OSError("no such file: settings.json")
        self.readings["codex-compaction"] = KeyError("path")
        self.m.facts(2000)
        self.assertEqual(self.notes(), [])
        kept = self.m.facts_state()["facts"]
        self.assertIn("no such file", kept["claude-hook-shown"]["unknown"])
        self.assertEqual(kept["claude-hook-shown"]["value"], {"whole": True, "cut": True}, "the last reading stands")
        del self.readings["claude-hook-shown"], self.readings["codex-compaction"]
        self.m.facts(3000)
        self.assertEqual(self.notes(), [], "back as it was: no change")
        self.assertNotIn("unknown", self.m.facts_state()["facts"]["claude-hook-shown"])

    def test_a_program_not_here_is_unknown_and_its_first_reading_against_what_colony_was_built_on(self):
        with patch.object(providers, "installed", side_effect=lambda p: p is providers.get("claude")):
            self.m.facts(1000)
        kept = self.m.facts_state()["facts"]
        self.assertIn("not installed", kept["codex-compaction"]["unknown"])
        self.assertNotIn("value", kept["codex-compaction"])
        self.readings["codex-compaction"] = {"told": True, "at_88": True, "at_92": True}
        self.m.facts(2000)
        self.assertEqual(len(self.notes()), 1, "Codex arrives already changed from what colony was built on")

    def test_with_no_colony_agent_on_the_board_a_change_waits_on_record(self):
        self.m.facts(1000)
        self.readings["codex-compaction"] = {"told": False, "at_88": False, "at_92": True}
        board.save_registry(dict(roots=[], projects=[str(self.root)], settings={"messaging": False}))
        self.m.facts(2000)
        self.assertTrue(self.m.facts_state()["facts"]["codex-compaction"]["value"]["told"])
        board.save_registry(dict(roots=[], projects=[str(self.root), str(self.colony)], settings={"messaging": False}))
        self.m.facts(3000)
        self.assertEqual(len(self.notes()), 1)

    def test_a_hook_size_probe_is_inconclusive_when_either_hook_is_missing(self):
        texts = {100: "colony-probe-0 " + "a" * 85, 101: "colony-probe-1 " + "b" * 86}
        for present in texts:
            with self.subTest(present=present):
                requests = [("/v1/messages", json.dumps({"messages": [{"content": texts[present]}]}).encode())]
                with self.assertRaises(LookupError):
                    providers._hook_reading(requests, texts)

    def test_the_probes_read_a_changed_limit_a_changed_key_and_a_missing_file(self):
        """The probes' own reading, with only the program's side stood in for."""
        self.unstand()
        claude, codex = providers.get("claude"), providers.get("codex")
        texts = {10_000: "colony-probe-0 " + "a" * 9_985, 10_001: "colony-probe-1 " + "b" * 9_986}
        sent = lambda *shown: [("/v1/messages", json.dumps({"messages": [{"content": "\n".join(shown)}]}).encode())]
        self.assertEqual(providers._hook_reading(sent(texts[10_000], texts[10_001][:2_000]), texts)[0],
                         {"whole": True, "cut": True})
        self.assertEqual(providers._hook_reading(sent(texts[10_000], texts[10_001]), texts)[0],
                         {"whole": True, "cut": False}, "a raised limit")
        self.assertEqual(providers._hook_reading(sent(texts[10_000][:2_000], texts[10_001][:2_000]), texts)[0],
                         {"whole": False, "cut": True}, "a lowered limit")
        with self.assertRaises(LookupError):
            providers._hook_reading(sent("nothing of it"), texts)
        schema = {"RateLimitSnapshot": {"properties": {"credits": {}}}, "CreditsSnapshot": {"properties": {"balance": {}}},
                  "TurnStartParams": {"properties": {"input": {}, "spendLimit": {}}}, "ThreadStartParams": {"properties": {}}}
        with patch.object(codex, "_app_schema", return_value=schema):
            self.assertEqual(codex.probe_credit_report()[0], {"credits": True, "hasCredits": False}, "a changed key")
            self.assertEqual(codex.probe_start_controls()[0], ["TurnStartParams.spendLimit"])
        with self.assertRaises((KeyError, OSError, ValueError, StopIteration)):
            codex.probe_compaction()                            # no model catalog here: a missing file is no reading
        with patch.object(codex, "version", return_value="codex-cli 9.9.9"):
            with self.assertRaises(LookupError):
                codex.probe_repeated_count()                    # no transcripts of the installed version
            day = Path(os.environ["CODEX_HOME"]) / "sessions" / "2026" / "12" / "07"
            day.mkdir(parents=True)
            count = lambda total, last: json.dumps({"type": "event_msg", "payload": {"type": "token_count", "info": {
                "total_token_usage": {"total_tokens": total}, "last_token_usage": {"total_tokens": last}}}})
            rows = [json.dumps({"type": "session_meta", "payload": {"cli_version": "9.9.9"}})]
            rows += [count(100 * k, k) for k in range(1, 30)] + [count(2_900, 29)]       # each step its own usage
            (day / "rollout-a.jsonl").write_text("\n".join(rows) + "\n")
            self.assertEqual(codex.probe_repeated_count()[0], {"same_total": True}, "a repeat with its total")
            (day / "rollout-a.jsonl").write_text("\n".join(rows + [count(3_000, 29)]) + "\n")
            self.assertEqual(codex.probe_repeated_count()[0], {"same_total": False}, "a repeat the ledger would count")

    def test_a_start_text_past_what_its_program_shows_is_one_note_while_it_stays_past(self):
        texts = {}
        with patch.object(self.m, "_session_start", side_effect=lambda r: texts.get(Path(r).name, "short")):
            self.m.start_texts(1000)
            self.assertEqual(self.notes(), [], "every text within")
            texts["garden"] = "x" * (providers.get("claude").hook_shown + 1)
            self.m.start_texts(2000)
            self.assertEqual(len(self.notes()), 1)
            self.assertIn("garden's session start", self.notes()[0]["text"])
            self.assertIn("10,001 bytes, past Claude Code's 10,000", self.notes()[0]["text"])
            self.assertEqual(self.notes()[0]["kind"], "start-text")
            self.m.start_texts(3000)
            self.assertEqual(len(self.notes()), 1, "said once while it stays past")
            texts["garden"] = "short"
            self.m.start_texts(4000)
            texts["garden"] = "x" * 12_000
            self.m.start_texts(5000)
            self.assertEqual(len(self.notes()), 2, "back past after it came within: said again")
            self.assertEqual(self.m.facts_state()["texts"][f"start:{self.root}"], 12_000)
        from colony import context
        with patch.object(context, "OUTPUT_BUDGET", 10_500):
            self.m.start_texts(6000)
        self.assertIn("context.OUTPUT_BUDGET", self.notes()[-1]["text"], "the most any hook hands, past both programs")
        self.assertIn("past Codex's 10,000", self.notes()[-1]["text"])

    def test_the_nightly_check_runs_them_after_the_sweep(self):
        self.assertEqual(self.m.ELEMENTS, [self.m.sweep, self.m.facts, self.m.start_texts, self.m.reckon])


class ReckoningTest(Base):
    """A milestone's count (R244): each open milestone's open items now and weeks back, from the plan's history in git,
    once a night with no model, kept for the page and the plan reading; growth alone sends no one anything (some
    milestones are long by design); Later, and a milestone nobody works on, aside."""

    def setUp(self):
        super().setUp()
        from colony import reckoning
        self.r = reckoning
        self.now = time.time()

    def plan(self, weeks_ago, open_, done=0, later=0):
        items = [f"- [x] R{k} Done {k}" for k in range(1, done + 1)]
        items += [f"- [{'~' if k == done + 1 else ' '}] R{k} Open {k}" for k in range(done + 1, done + open_ + 1)]
        text = "# Garden\n\n## M1 — First use\n\nPurpose: the first version someone uses.\n\n" + "\n".join(items) + "\n"
        text += "\n## Later\n\n" + "".join(f"- [ ] R{900 + k} Some day {k}\n" for k in range(later))
        (self.root / "ROADMAP.md").write_text(text)
        at = f"@{int(self.now - weeks_ago * 7 * DAY)} +0000"
        subprocess.run(["git", "-C", str(self.root), "commit", "-qam", f"plan {weeks_ago}"], check=True, capture_output=True,
                       env=dict(os.environ, GIT_AUTHOR_DATE=at, GIT_COMMITTER_DATE=at))

    def notes(self):
        return [n for n in board.notes(self.root) if n.get("kind") == "maintenance"]

    def test_a_milestone_is_counted_from_its_history_and_growth_alone_tells_no_one(self):
        for weeks, open_, done in ((4.5, 3, 1), (2.5, 6, 2), (1.5, 9, 3)):
            self.plan(weeks, open_, done, later=weeks > 2)
        self.plan(0, 14, 4, later=5)
        got = self.r.count(self.root, self.now)
        self.assertEqual(list(got), ["M1"], "Later aside")
        self.assertEqual(got["M1"]["open"], [14, 9, 6, 3])
        self.assertEqual((got["M1"]["added"], got["M1"]["finished"]), (10, 2))
        self.assertEqual(self.r.line(got["M1"]), "Open items: 4 weeks ago 3 · 2 weeks ago 6 · a week ago 9 · now 14; "
                                                 "over two weeks 10 added, 2 finished")
        self.r.check(self.now)
        self.assertEqual(self.notes(), [], "grown two weeks running, and still nothing sent")
        self.assertEqual(self.r.figures(self.root)["M1"]["open"][0], 14, "kept for the page and the brief")

    def test_one_nobody_works_on_is_not_counted(self):
        for weeks, open_, done in ((2.5, 6, 2), (1.5, 9, 3)):
            self.plan(weeks, open_, done)
        self.plan(0, 7, 6)
        self.assertEqual(self.r.count(self.root, self.now)["M1"]["open"][:3], [7, 9, 6])
        (self.root / "ROADMAP.md").write_text("# Garden\n\n## M1 — First use\n\n"
                                              + "".join(f"- [ ] R{k} Open {k}\n" for k in range(1, 9)))
        self.assertEqual(self.r.count(self.root, self.now), {}, "nothing under way, added or finished in two weeks: parked")

    def test_a_close_hands_a_vision_past_one_screen_its_move_once_and_a_short_one_nothing(self):
        from colony import nest

        def write(vision, m1, m2, days=0):
            text = f"# Garden\n\n## Vision\n\n{vision}\n\n## M1 — First use\n\n{m1}\n\n## M2 — Second use\n\n{m2}\n"
            (self.root / "ROADMAP.md").write_text(text)
            at = f"@{int(self.now + days * DAY)} +0000"
            subprocess.run(["git", "-C", str(self.root), "commit", "-qam", "plan"], check=True, capture_output=True,
                           env=dict(os.environ, GIT_AUTHOR_DATE=at, GIT_COMMITTER_DATE=at))

        short, long = "A garden people use.", " ".join(["far"] * 800)
        write(short, "- [x] R1 One\n- [~] R2 Two", "- [ ] R3 Three")
        self.r.check(self.now)
        write(short, "- [x] R1 One\n- [x] R2 Two", "- [~] R3 Three\n- [ ] R4 Four", days=1)
        self.r.check(self.now + DAY)
        self.assertEqual(self.notes(), [], "a vision on one screen: a close tells no one")
        write(long, "- [x] R1 One\n- [x] R2 Two", "- [x] R3 Three\n- [~] R4 Four", days=2)
        self.r.check(self.now + 2 * DAY)
        self.assertEqual(self.notes(), [], "not closed while an item is open")
        write(long, "- [x] R1 One\n- [x] R2 Two", "- [x] R3 Three\n- [x] R4 Four", days=3)
        with patch.object(nest, "nest_of", return_value="fleet"), \
                patch.object(nest, "flagship", return_value=Path("/elsewhere/Keel")):
            self.r.check(self.now + 3 * DAY)
            self.r.check(self.now + 4 * DAY)
        told = self.notes()
        self.assertEqual(len(told), 1, "once, at the close")
        self.assertIn("M2 (Second use) closed", told[0]["text"])
        self.assertIn("this close is when it moves, with the person, after their try", told[0]["text"])
        self.assertIn("Keel, its flagship, first goes through the chart's next leg", told[0]["text"])

    def test_a_paused_project_is_left_as_it_is(self):
        for weeks, open_, done in ((2.5, 6, 2), (1.5, 9, 3)):
            self.plan(weeks, open_, done)
        self.plan(0, 14, 4)
        with patch.object(board, "paused", return_value={"at": 1}):
            self.r.check(self.now)
        self.assertEqual(self.r.figures(self.root), {})


class ArchitectTest(unittest.TestCase):
    """The architect (R211, R215): one plan reading due by money at stake, a look at the items it names, trouble on
    one item; two brakes; every third plan reading compared with the workhorse. Never a model call to decide, never a
    weaker stand-in. No model is called here."""
    SEAT = {"program": "claude", "model": "claude-opus-5-5", "effort": "high"}

    def setUp(self):
        from colony import architect
        self.a = architect
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        env = patch.dict(os.environ, {"COLONY_BOARD_HOME": str(self.base / "home"), "CLAUDE_CONFIG_DIR": str(self.base / "claude"),
                                      "CODEX_HOME": str(self.base / "codex"), "COLONY_CODEX_SOURCE_HOME": str(self.base / "codex")})
        env.start()
        self.addCleanup(env.stop)
        self.root = self.base / "orchard"
        (self.root / ".board").mkdir(parents=True)
        board.save_registry(dict(roots=[], projects=[str(self.root)], settings={"messaging": False, "architect": True}))
        for p in (patch.object(architect, "seat", return_value=dict(self.SEAT)),
                  patch("colony.usage.spent", return_value={}),
                  patch("colony.jobs.jobs", return_value=[])):
            p.start()
            self.addCleanup(p.stop)
        self.t0 = 1_800_000_000.0
        self.answer = {"text": "1. Merge R3 and R4: both rebuild the same index (src/index.py).", "cost": 2.5,
                       "usage": {"input_tokens": 9000}, "error": None}

    def plan(self, *milestones):
        """Each milestone a list of (id, mark, extra): mark ' ', '~' or 'x'."""
        out = ["# Orchard", "", "## Vision", "", "An orchard that feeds the street.", ""]
        for n, its in enumerate(milestones, 1):
            out += [f"## M{n} — Part {n}", ""] + [f"- [{m}] {i} Step {i}{x}" for i, m, x in its] + [""]
        (self.root / "ROADMAP.md").write_text("\n".join(out))

    def items(self, a, b, mark=" ", extra=""):
        return [(f"R{k}", mark, extra) for k in range(a, b + 1)]

    def mark(self, iid, mark):
        board.set_mark(self.root, iid, mark)

    def seen_all(self, at=None):
        """As after an answered plan reading long ago: every item now on the roadmap seen, every finished one counted."""
        self.a.due(self.root, self.t0 if at is None else at)
        st = self.a.state(self.root)
        road = board.roadmap(self.root)
        every = [i for m in road["milestones"] for i in m["items"]]
        st.update(seen=[i["id"] for i in every], counted=[i["id"] for i in every if i["state"] in self.a.FINISHED],
                  unseen=[], had_done=False, read=True, answered_at=self.t0 - 86400)
        board.save_json(self.a.state_path(self.root), st)

    def use(self, **dollars):
        """What finished items used, as jobs.keep_use keeps it: half the agent's, half its helpers'."""
        path = self.root / ".board" / "item-use.json"
        kept = json.loads(path.read_text()) if path.is_file() else {}
        for iid, d in dollars.items():
            kept[iid] = {"lead": {"claude": d / 2}, "helpers": {"codex": d / 2}, "weeks": {}, "finished": self.t0, "read": self.t0}
        path.write_text(json.dumps(kept))

    def said(self, job, item, outcome):
        board.append(self.root, "job-outcomes.jsonl", {"job": job, "outcome": outcome, "by": "review", "item": item,
                                                      "why": f"{job} missed the edge", "at": board.now()})

    def reply(self, nid, text):
        board.append(self.root, "notes.jsonl", {"type": "addressed", "of": nid, "at": board.now(), "text": text})

    def visit(self, at, answer=None):
        with patch("colony.consult.ask", return_value=dict(answer or self.answer)) as ask:
            rec = self.a.visit(self.root, now=at)
        return rec, ask

    def notes(self):
        return [n for n in board.notes(self.root) if n.get("kind") == "architect"]

    def test_a_fresh_plan_is_read_once_settled_then_again_only_past_the_level(self):
        self.plan(self.items(1, 3))
        self.assertIsNone(self.a.due(self.root, self.t0), "just laid out: it settles first")
        what = self.a.due(self.root, self.t0 + self.a.SETTLE + 1)
        self.assertEqual((what["kind"], what["items"], what["first"]), ("plan", ["R1", "R2", "R3"], True),
                         "any fresh plan, however short")
        rec, ask = self.visit(self.t0 + self.a.SETTLE + 1)
        self.assertEqual(rec["kind"], "plan")
        brief = ask.call_args[0][1]
        for part in ("architect · orchard · one reading", "a plan before it is built", "An orchard that feeds the street.",
                     "### M1 — Part 1 (sequence)", "R1 [todo] Step R1",
                     "Step back and show the project's agent its project as one thing", "at most two questions",
                     "End with one line of its own: `Before building: R4, R7`",
                     "`Before building: none`", "its conversations with the person"):
            self.assertIn(part, brief)
        self.assertNotIn("what the work finished since your last reading shows", brief, "nothing finished since a reading")
        self.assertNotIn("← new to you", brief, "a first reading: all of it is new")
        self.assertEqual(ask.call_args[0][0], "claude")
        self.assertEqual(ask.call_args[0][2:4], ("claude-opus-5-5", "high"))
        [note] = self.notes()
        self.reply(note["id"], "changed: merged R3 into R4")
        later = self.t0 + 30 * 86400
        self.assertIsNone(self.a.due(self.root, later), "read: nothing at stake, however long since")
        [line] = self.a.visits(self.root)
        for k in ("id", "at", "kind", "items", "model", "effort", "cost", "usage", "error", "notes", "stake", "named"):
            self.assertIn(k, line)
        self.assertEqual((line["cost"], line["error"]), (2.5, None))
        # its milestone still open, what the items finished since used is the backstop: $599 none, $601 one
        self.mark("R1", "x")
        self.mark("R2", "x")
        self.use(R1=299, R2=300)
        self.assertIsNone(self.a.due(self.root, later + 1))
        self.use(R2=302)
        what = self.a.due(self.root, later + 2)
        self.assertEqual((what["kind"], what["done"], what["first"], what["stake"]["dollars"], what["closed"]),
                         ("plan", ["R1", "R2"], False, 601.0, []))
        rec, ask = self.visit(later + 2)
        brief = ask.call_args[0][1]
        for part in ("what was finished since your last reading, and what is still to build",
                     "R1 [done] Step R1   ← finished since your last reading",
                     "- what the work finished since your last reading shows that the plan ahead has not taken in."):
            self.assertIn(part, brief)
        self.assertIn("the 2 items finished since its last reading", self.notes()[-1]["text"])

    def test_twenty_five_new_unread_items_at_a_25_dollar_median_give_one(self):
        self.plan(self.items(1, 3, "x") + self.items(4, 5))
        self.use(R1=20, R2=25, R3=30)
        self.seen_all()
        self.plan(self.items(1, 3, "x") + self.items(4, 28))       # twenty-three new: $575
        self.a.due(self.root, self.t0)
        self.assertIsNone(self.a.due(self.root, self.t0 + self.a.SETTLE + 1))
        self.plan(self.items(1, 3, "x") + self.items(4, 30))       # twenty-five new: $625, settled first
        self.assertIsNone(self.a.due(self.root, self.t0 + self.a.SETTLE + 2))
        what = self.a.due(self.root, self.t0 + 2 * self.a.SETTLE + 3)
        self.assertEqual((what["kind"], what["items"], what["stake"]),
                         ("plan", [f"R{k}" for k in range(6, 31)], {"dollars": 625.0, "spent": 0.0, "unseen": 25, "median": 25.0}))
        rec, ask = self.visit(self.t0 + 2 * self.a.SETTLE + 3)
        self.assertIn("R6 [todo] Step R6   ← new to you", ask.call_args[0][1])

    def test_a_milestone_closing_brings_a_reading_as_the_next_is_chosen(self):
        self.plan(self.items(1, 2), self.items(3, 4))
        self.use(R1=5, R2=5)
        self.seen_all()
        self.mark("R1", "x")
        self.assertIsNone(self.a.due(self.root, self.t0 + 1), "M1 still open, $5 far below the backstop")
        self.mark("R2", "x")
        what = self.a.due(self.root, self.t0 + 2)
        self.assertEqual((what["kind"], what["done"], what["closed"], what["stake"]["dollars"]),
                         ("plan", ["R1", "R2"], ["M1"], 10.0), "M1 closed: read now, whatever is at stake")
        rec, ask = self.visit(self.t0 + 2)
        self.assertIn("- M1 closed since your last reading, so the next milestone is being chosen: what it could "
                      "serve, and what it could leave out.", ask.call_args[0][1])
        [note] = self.notes()
        self.reply(note["id"], "changed: M2 now leaves the jam out")
        self.assertIsNone(self.a.due(self.root, self.t0 + 3), "read: a milestone closed before counts once")

    def test_after_a_reading_the_next_waits_the_spacing_and_then_reads_everything_finished_since(self):
        # the person's pick, Dec 13: at most one plan reading a project every six hours, and that one reads all the
        # items finished since the last, across every milestone that closed between
        self.plan(self.items(1, 2), self.items(3, 4), self.items(5, 6), self.items(7, 8))
        self.use(R1=1, R2=1, R3=1, R4=1, R5=1, R6=1)
        self.seen_all()
        self.mark("R1", "x")
        self.mark("R2", "x")
        self.assertEqual(self.a.due(self.root, self.t0 + 2)["closed"], ["M1"], "the last reading was a day ago: read now")
        self.visit(self.t0 + 2)
        [note] = self.notes()
        self.reply(note["id"], "changed: nothing")
        answered = self.a.state(self.root)["answered_at"]
        for iid in ("R3", "R4", "R5", "R6"):
            self.mark(iid, "x")
        self.assertIsNone(self.a.due(self.root, answered + 3600), "M2 and M3 closed within six hours: held")
        self.assertEqual(self.a.state(self.root)["wake"], answered + self.a.SPACED, "and looked at again once it passes")
        what = self.a.due(self.root, answered + self.a.SPACED + 1)
        self.assertEqual((what["kind"], what["done"], what["closed"]), ("plan", ["R3", "R4", "R5", "R6"], ["M2", "M3"]))
        _, ask = self.visit(answered + self.a.SPACED + 1)
        brief = ask.call_args[0][1]
        for iid in ("R3", "R4", "R5", "R6"):
            self.assertIn(f"{iid} [done] Step {iid}   ← finished since your last reading", brief)
        self.assertIn("- M2, M3 closed since your last reading, and the plan went on without one: how the milestones "
                      "chosen since serve the vision, and what the next could serve and leave out.", brief)

    def test_a_milestones_own_lines_and_its_count_reach_the_page_and_the_brief(self):
        (self.root / "ROADMAP.md").write_text(
            "# Orchard\n\n## Vision\n\nAn orchard that feeds the street.\n\n## M1 — First harvest\n\n"
            "Purpose: a first basket someone takes home.\nShown by: a neighbour's basket.\n\n"
            "- [x] R1 Plant\n- [~] R2 Water\n- [ ] R3 Pick\n\n### Notes\n\n## Later\n\n- [ ] R9 Jam\n")
        road = board.roadmap(self.root)
        self.assertEqual(road["milestones"][0]["about"], "Purpose: a first basket someone takes home.\nShown by: a neighbour's basket.")
        self.assertEqual(road["milestones"][1]["about"], "")
        from colony import reckoning
        count = {"title": "First harvest", "open": [2, 1, 1, None], "added": 2, "finished": 1}
        (Path(os.environ["COLONY_BOARD_HOME"])).mkdir(parents=True, exist_ok=True)
        reckoning._path().write_text(json.dumps({str(self.root): {"milestones": {"M1": count}}}))
        road["milestones"][0]["count"] = count
        page = board.journey_html(road)
        self.assertIn("<p class='mpurpose'>a first basket someone takes home.</p>", page)
        self.assertIn("<p class='mproof'><b>Shown by</b> · a neighbour&#x27;s basket.</p>", page)
        # (R263) finished and added over two weeks, as two bars on one scale, each with its number
        self.assertIn("<div class='mactivity'><div>Over two weeks</div>", page)
        self.assertRegex(page, r"<span>finished</span>.*?<b>1</b><span>added</span>.*?<b>2</b>")
        wrapped = board._roadmap("## Vision\n\n**The aim.** An orchard that feeds the street. More.\n\n## M1 — First harvest\n\n"
                                 "Purpose: a first basket\nsomeone takes home.\nShown by: a neighbour's\nbasket.\nNote: kept.\n\n"
                                 "- [~] R2 Water\n", None)
        drawn = board.journey_html(wrapped)
        self.assertIn("<p class='mpurpose'>a first basket someone takes home.</p>", drawn, "a wrapped line joins its field")
        self.assertIn("· a neighbour&#x27;s basket.</p>", drawn)
        self.assertIn("Note: kept.", drawn.split("Plan notes")[1], "another line goes to the plan notes")
        self.assertNotIn("An orchard that feeds the street.", drawn, "(R262) the vision is the Overview's")
        self.assertNotIn("Open items: 2 weeks ago", page, "the line that rose as a milestone grew is gone")
        text = self.a.brief(self.root, {"kind": "plan", "items": ["R1", "R2", "R3"], "done": [], "open": ["R2", "R3"],
                                        "first": True})
        self.assertIn("### M1 — First harvest (sequence)\nPurpose: a first basket someone takes home.\nShown by: a "
                      "neighbour's basket.\n(colony's nightly count) Open items: 2 weeks ago 1", text)
        self.assertIn("(for the open milestone: what its arrival does not need)", text)
        self.assertIn("- how the work has gone: the counts above, for what was added against finished", text,
                      "a count is shown: the overview reads it")

    def test_with_fewer_than_three_finished_the_colonys_median_stands_in(self):
        other = self.base / "grove"
        (other / ".board").mkdir(parents=True)
        (other / ".board" / "item-use.json").write_text(json.dumps(
            {f"R{k}": {"lead": {"claude": 30.0}, "helpers": {"codex": 10.0}} for k in range(1, 6)}))
        board.save_registry(dict(roots=[], projects=[str(self.root), str(other)],
                                 settings={"messaging": False, "architect": True}))
        self.plan(self.items(1, 2, "x"))
        self.use(R1=10, R2=0)
        self.assertEqual(self.a.median(self.root), 10.0, "the colony's median counts helper costs only")
        self.assertEqual(self.a.median(self.root, include_lead=True), 40.0, "plan stake uses the recorded total")
        self.use(R2=12, R3=14)
        self.assertEqual(self.a.median(self.root), 6.0)

    def test_an_unsettled_plan_waits_until_one_of_its_items_starts(self):
        self.plan(self.items(1, 8))
        self.assertIsNone(self.a.due(self.root, self.t0))
        self.plan(self.items(1, 9))                                    # still being laid out: the timer starts again
        self.assertIsNone(self.a.due(self.root, self.t0 + self.a.SETTLE - 60))
        self.assertIsNone(self.a.due(self.root, self.t0 + self.a.SETTLE + 1))
        self.mark("R1", "~")
        self.assertEqual(self.a.due(self.root, self.t0 + self.a.SETTLE + 2)["kind"], "plan")

    def test_a_running_project_is_read_when_it_next_moves_and_one_read_before_never_again_first(self):
        self.plan(self.items(1, 6, "x") + self.items(7, 15))
        self.assertIsNone(self.a.due(self.root, self.t0), "no reading for what was finished before")
        self.assertIsNone(self.a.due(self.root, self.t0 + 10 * self.a.SETTLE), "its open plan waits until it moves")
        self.assertEqual(self.a.state(self.root)["counted"], [f"R{k}" for k in range(1, 7)])
        self.mark("R7", "~")
        what = self.a.due(self.root, self.t0 + 10 * self.a.SETTLE + 1)
        self.assertEqual((what["kind"], what["first"]), ("plan", True))
        # a project read before (R211's phase reading on record), first seen by R215: read, so nothing until money
        other = self.base / "grove"
        (other / ".board").mkdir(parents=True)
        self.root, kept = other, self.root
        board.append(other, "architect.jsonl", {"id": "a1", "kind": "phase", "items": ["R1"], "error": None})
        self.plan(self.items(1, 6, "x") + self.items(7, 15))
        self.a.due(self.root, self.t0)
        self.mark("R7", "~")
        self.assertIsNone(self.a.due(self.root, self.t0 + 60))
        self.assertTrue(self.a.state(self.root)["read"])
        # and one whose state was kept before R215 with an answered visit
        board.save_json(self.a.state_path(self.root), dict(self.a._first(board.roadmap(self.root), self.t0),
                                                           answered_at=self.t0 - 99, moved=True))
        (other / ".board" / "architect.jsonl").unlink()
        self.assertIsNone(self.a.due(self.root, self.t0 + 120))
        # one kept before R215 that moved but was never read (R211 waited for eight unseen): read when it next moves
        old = self.a._first(board.roadmap(self.root), self.t0)
        old.update(moved=True, start={})
        board.save_json(self.a.state_path(self.root), old)
        self.assertIsNone(self.a.due(self.root, self.t0 + 180))
        self.assertTrue(self.a.state(self.root)["had_done"], "not a fresh plan now")
        self.mark("R8", "~")
        self.assertEqual(self.a.due(self.root, self.t0 + 240)["first"], True)
        self.root = kept

    def test_a_reading_names_at_most_two_items_to_look_at_once_as_each_starts(self):
        self.plan(self.items(1, 9))
        (self.root / "roadmap").mkdir(exist_ok=True)
        (self.root / "roadmap" / "R4.md").write_text("# R4\n")
        self.a.due(self.root, self.t0)
        rec, _ = self.visit(self.t0 + self.a.SETTLE + 1,
                            dict(self.answer, text="1. Merge R3 and R4.\n\nBefore building: R4, R99, R7, R8"))
        self.assertEqual(rec["named"], ["R4", "R7"], "one not on the roadmap skipped, a third ignored")
        [note] = self.notes()
        self.assertIn("It asked to see R4, R7 before they are built. Write each one's plan first, then mark it `[~]`: "
                      "the reading begins at that mark.", note["text"])
        self.assertIn(f'colony noted {note["id"]} "changed: … (or nothing)"', note["text"])
        self.assertIsNone(self.a.due(self.root, self.t0 + 4000))
        self.mark("R5", "~")
        self.assertIsNone(self.a.due(self.root, self.t0 + 4001), "not named: no look")
        self.mark("R8", "~")
        self.assertIsNone(self.a.due(self.root, self.t0 + 4002), "the third named: ignored")
        self.mark("R4", "~")
        what = self.a.due(self.root, self.t0 + 4003)
        self.assertEqual((what["kind"], what["items"], what["reading"]), ("look", ["R4"], rec["id"]))
        look, ask = self.visit(self.t0 + 4003, dict(self.answer, text="1. R4's index needs a lock (src/index.py)."))
        self.assertEqual(look["kind"], "look")
        brief = ask.call_args[0][1]
        for part in ("architect · orchard · one look", "named R4 as one to see before it is built", "## The item",
                     "R4 [doing] Step R4", "Its details: roadmap/R4.md", f"What you said of the plan then: .board/architect/{rec['id']}.md",
                     "Look: build nothing", "`Go.`", "At most three points", "An orchard that feeds the street."):
            self.assertIn(part, brief)
        self.assertNotIn("## The roadmap", brief)
        self.assertIn("You started R4, which colony's architect asked to see before it is built", self.notes()[-1]["text"])
        self.assertIn("taken up N of M", self.notes()[-1]["text"], "a look's note keeps its tally")
        self.assertIsNone(self.a.due(self.root, self.t0 + 4004), "once")
        self.mark("R4", " ")
        self.mark("R4", "~")
        self.assertIsNone(self.a.due(self.root, self.t0 + 4005), "once an item, however it moves")
        self.mark("R7", "~")
        self.assertEqual(self.a.due(self.root, self.t0 + 4006)["items"], ["R7"])
        go, _ = self.visit(self.t0 + 4006, dict(self.answer, text="Go."))
        self.assertTrue(go["nothing"])
        self.assertEqual(len(self.notes()), 2, "a look that says Go tells no one")

    def test_a_reading_cut_off_by_a_restart_is_taken_up_again_at_once(self):
        # Dec 22: a board restart ended a look, and the item waited out the hour a lost one is given
        self.plan(self.items(1, 9))
        self.a.due(self.root, self.t0)
        what = {"kind": "look", "items": ["R4"], "open": ["R4"], "reading": None}
        def running(**run):
            st = self.a.state(self.root)
            st["running"] = {"id": "a1", "at": self.t0, **run}
            self.a._save(self.root, st)
        with patch.object(self.a, "_trouble", return_value=what):
            running(pid=os.getpid())
            self.assertIsNone(self.a.due(self.root, self.t0 + 60), "its process still runs")
            self.assertEqual(self.a.state(self.root)["wake"], self.t0 + 60 + self.a.LOOKED)
            gone = subprocess.Popen(["true"]); gone.wait()
            running(pid=gone.pid)
            self.assertEqual(self.a.due(self.root, self.t0 + 60), what, "its process is gone")
            running()
            self.assertIsNone(self.a.due(self.root, self.t0 + 60), "one marked before the process was kept waits the hour")
            self.assertEqual(self.a.due(self.root, self.t0 + self.a.LOST + 1), what)

    def test_a_pick_stands_through_later_readings_until_its_item_starts(self):
        """Nov 30 to Dec 8: two of eleven picked items that started had lost their look to the next reading's picks."""
        self.plan(self.items(1, 9))
        self.a.due(self.root, self.t0)
        st = self.a.state(self.root)
        st.update(named={"R4": "a0"})
        board.save_json(self.a.state_path(self.root), st)
        rec, _ = self.visit(self.t0 + self.a.SETTLE + 1, dict(self.answer, text="1. Merge R3.\n\nBefore building: R7"))
        self.assertEqual(self.a.state(self.root)["named"], {"R4": "a0", "R7": rec["id"]}, "the earlier pick kept")
        self.mark("R4", "~")
        what = self.a.due(self.root, self.t0 + 4000)
        self.assertEqual((what["kind"], what["items"], what["reading"]), ("look", ["R4"], "a0"))

    def come_back(self, iid):
        """The item finished, then taken up again, each move seen by the board."""
        for m in ("x", "~"):
            self.mark(iid, m)
            board.item_times(self.root)

    def test_moved_counts_a_return_from_finished_to_doing_and_only_that(self):
        recs = {}
        for t, state in enumerate(("todo", "doing", "verify", "doing", "doing", "done", "todo", "doing"), 1):
            recs = board.moved(recs, {"R1": {"state": state}}, t)
            if t == 2:
                self.assertNotIn("returns", recs["R1"], "first taken up: no return")
            if t == 4:
                self.assertEqual((recs["R1"]["returns"], recs["R1"]["returned_at"]), (1, 4))
            if t == 6:
                self.assertEqual((recs["R1"]["returns"], recs["R1"]["returned_at"]), (1, 4), "kept as it moves on")
        self.assertEqual((recs["R1"]["returns"], recs["R1"]["returned_at"]), (1, 4), "done to todo to doing: not a return")
        self.assertEqual(recs["R1"]["first"], 2)
        recs = board.moved(recs, {"R1": {"state": "verify"}}, 12)
        recs = board.moved(recs, {"R1": {"state": "doing"}}, 13)
        self.assertEqual((recs["R1"]["returns"], recs["R1"]["returned_at"]), (2, 13))
        old = {"R2": {"state": "done", "since": "", "at": 0, "worked": 0, "created": 0, "dated": 1}}
        self.assertNotIn("returns", board.moved(old, {"R2": {"state": "doing"}}, 5, returns=False)["R2"],
                         "the roadmap's history in git is never counted")
        self.assertEqual(board.moved(old, {"R2": {"state": "doing"}}, 5)["R2"]["returns"], 1)
        self.plan(self.items(1, 3))
        board.item_times(self.root)
        for m in ("x", "~", "?", "~"):
            self.mark("R1", m)
            board.item_times(self.root)
        rec = board.item_times(self.root)["R1"]
        self.assertEqual((rec["state"], rec["returns"]), ("doing", 2))
        self.assertIn("started", rec)
        self.assertNotIn("returns", board.item_times(self.root)["R2"])

    def test_the_second_return_makes_a_diagnosis_due_once_and_the_third_once_more_leaving_the_plan_as_it_was(self):
        from colony import parked
        self.plan(self.items(1, 9))
        self.seen_all()
        board.item_times(self.root)
        self.mark("R7", "~")
        board.item_times(self.root)
        self.come_back("R7")
        self.assertIsNone(self.a.due(self.root, self.t0 + 100), "one return: none")
        self.come_back("R7")
        before = {k: self.a.state(self.root)[k] for k in ("seen", "counted", "answered_at", "unseen")}
        what = self.a.due(self.root, self.t0 + 120)
        self.assertEqual((what["kind"], what["items"], what["returns"]), ("failure", ["R7"], 2))
        (self.root / "roadmap").mkdir(exist_ok=True)
        (self.root / "roadmap" / "R7.md").write_text("# R7\n")
        (self.root / ".board" / "worknotes").mkdir(parents=True, exist_ok=True)
        (self.root / ".board" / "worknotes" / "R7.md").write_text("# notes\n")
        parked.add(self.root, "Is the orchard on track?", now=self.t0)
        rec, ask = self.visit(self.t0 + 120, dict(self.answer, text="1. Its check reads the wrong file (src/x.py)."))
        self.assertEqual((rec["kind"], rec["items"], rec["returns"]), ("failure", ["R7"], 2))
        brief = ask.call_args[0][1]
        for part in ("one read-only diagnosis of one item that keeps coming back",
                     "R7 has come back to in progress 2 times", "An orchard that feeds the street.",
                     "## The item", "R7 [doing] Step R7", "Its details: roadmap/R7.md",
                     "Its running notes, kept by everyone who worked on it: .board/worknotes/R7.md",
                     "Diagnose: build nothing, and change no file.",
                     "Why does this item keep failing its check, as far as the evidence shows?", "What is the next step?",
                     "What are you unsure of, and what fact would settle it?", "at most three points",
                     "its conversations with the person"):
            self.assertIn(part, brief)
        for part in ("## The roadmap", "Is the orchard on track?", "five points"):
            self.assertNotIn(part, brief, "one item, not the plan; never the person's messages left for the agent")
        self.assertEqual([m["text"] for m in parked.waiting(self.root)], ["Is the orchard on track?"])
        note = self.notes()[-1]
        self.assertIn("R7 has come back from finished to in progress 2 times, so colony's architect read it once", note["text"])
        self.assertIn("Take up the next step it names, or say what it lacked.", note["text"])
        self.assertIn("taken up N of M", note["text"])
        self.assertIn(rec["notes"], note["text"])
        st = self.a.state(self.root)
        self.assertEqual({k: st[k] for k in before}, before, "what is seen and counted as they were")
        self.assertEqual(st["diagnosed"], {"R7": 2})
        self.assertIsNone(self.a.due(self.root, self.t0 + 180), "read at that count")
        self.come_back("R7")
        self.said("j1", "R7", "corrected")
        self.said("j2", "R7", "redone")
        self.assertIsNone(self.a.due(self.root, self.t0 + 240), "just diagnosed: it rests, whatever the next cause")
        self.assertLessEqual(self.a.state(self.root)["wake"], self.t0 + 121 + self.a.SPACED, "looked at again then")
        (self.root / ".board" / "job-outcomes.jsonl").unlink()
        later = self.t0 + 121 + self.a.SPACED
        what = self.a.due(self.root, later)
        self.assertEqual((what["kind"], what["returns"]), ("failure", 3))
        rec, _ = self.visit(later, {"text": "", "cost": None, "error": "Timeout"})
        self.assertIsNone(self.a.due(self.root, later + 1 + self.a.RETRY - 60), "a failed attempt: RETRY holds it")
        self.assertEqual(self.a.due(self.root, later + 1 + self.a.RETRY)["kind"], "failure")
        self.visit(later + 1 + self.a.RETRY)
        self.assertEqual(self.a.state(self.root)["diagnosed"], {"R7": 3})

    def test_a_reading_waits_while_throttle_slows_its_programs_week_and_is_due_again_after(self):
        self.plan(self.items(1, 9))
        self.seen_all()
        self.mark("R7", "~")
        board.item_times(self.root)
        self.come_back("R7")
        self.come_back("R7")
        with patch("colony.throttle.slows", return_value=True) as slows:
            self.assertIsNone(self.a.due(self.root, self.t0 + 120))
        self.assertEqual(slows.call_args[0], ("claude", self.root, self.t0 + 120))
        self.assertEqual(self.a.state(self.root)["wake"], self.t0 + 120 + self.a.HOURLY)
        self.assertEqual(self.a.due(self.root, self.t0 + 120 + self.a.HOURLY)["items"], ["R7"], "kept, not dropped")

    def test_two_corrected_jobs_on_one_item_give_one_diagnosis(self):
        self.plan(self.items(1, 6))
        self.seen_all()
        self.mark("R5", "~")
        self.said("j1", "R5", "corrected")
        self.said("j2", "R4", "redone")
        self.said("j3", "R5", "accepted")
        self.assertIsNone(self.a.due(self.root, self.t0 + 60), "one each: none")
        self.said("j4", "R5", "redone")
        what = self.a.due(self.root, self.t0 + 61)
        self.assertEqual((what["kind"], what["items"], what["count"]), ("corrected", ["R5"], 2))
        rec, ask = self.visit(self.t0 + 61)
        brief = ask.call_args[0][1]
        for part in ("one item whose helpers' work keeps needing correction",
                     "said corrected or redone 2 times (the agent's word on each job): corrected (found by review), "
                     "j1 missed the edge; redone (found by review), j4 missed the edge.",
                     "Why does its work keep needing correction", "what would go wrong without it?", "What is the next step?", "at most three points"):
            self.assertIn(part, brief)
        self.assertIn("Helper work on R5 has been said corrected or redone 2 times, so colony's architect read it once",
                      self.notes()[-1]["text"])
        self.said("j5", "R5", "corrected")
        self.assertIsNone(self.a.due(self.root, self.t0 + 62), "once an item for this cause")
        self.assertEqual(self.a.state(self.root)["troubled"], {"corrected": ["R5"]})

    def test_unallocated_project_lead_usage_does_not_make_an_item_costly(self):
        from colony import jobs

        self.plan(self.items(1, 3, "x") + self.items(4, 5))
        board.save_json(jobs.use_path(self.root), {
            f"R{i}": {"lead": {}, "helpers": {"codex": 6.0}} for i in range(1, 4)
        })
        self.seen_all()
        self.mark("R4", "~")
        st = self.a.state(self.root)
        board.save_json(self.a.state_path(self.root), dict(st, costly_at=self.t0 - 60, costly_seen={"R4": 155.0}))
        buckets = {(int(self.t0) - days * 86400, "claude"): 47.0 for days in (1, 3, 6)}
        times = {"R4": {"state": "doing", "first": self.t0 - 7 * 86400}}
        helpers = [{"item": "R4", "program": "codex", "dollars": 0.7} for _ in range(20)]
        with patch.object(jobs, "_lead_costs", return_value=buckets), patch.object(jobs, "jobs", return_value=helpers), \
                patch.object(board, "item_times", return_value=times):
            self.assertIsNone(self.a.due(self.root, self.t0))
        self.assertEqual(self.a.state(self.root)["costly_helpers"]["totals"], {"R4": 14.0})

    def test_helper_cost_above_the_median_and_floor_triggers_one_reading_checked_hourly(self):
        from colony import jobs

        self.plan(self.items(1, 3, "x") + self.items(4, 6))
        self.use(R1=20, R2=20, R3=24)
        self.seen_all()
        self.mark("R5", "~")
        helpers = [{"item": "R5", "program": "codex", "dollars": 45.0}]
        with patch.object(jobs, "jobs", return_value=helpers), patch.object(jobs, "item_use", wraps=jobs.item_use) as read:
            self.assertIsNone(self.a.due(self.root, self.t0), "past four times the median, under the floor ($50): none")
        self.assertEqual(read.call_args[0][1], ["R5"], "only what is in progress is read")
        self.assertEqual(self.a.state(self.root)["wake"], self.t0 + self.a.HOURLY, "looked at again within the hour")
        with patch("colony.jobs.item_use", side_effect=AssertionError("read again within the hour")):
            self.assertIsNone(self.a.due(self.root, self.t0 + 600))
        helpers.append({"item": "R5", "program": "claude", "dollars": 15.0})
        with patch.object(jobs, "jobs", return_value=helpers):
            what = self.a.due(self.root, self.t0 + self.a.HOURLY)
        self.assertEqual((what["kind"], what["items"], what["use"], what["median"]), ("costly", ["R5"], 60.0, 10.0))
        rec, ask = self.visit(self.t0 + self.a.HOURLY)
        brief = ask.call_args[0][1]
        for part in ("one item costing far more than this project's others", "R5 is in progress and has used $60 in helper work",
                     "exceeds 4 times the median helper cost of $10", "Why is it costing this much", "what would go wrong without it?"):
            self.assertIn(part, brief)
        with patch.object(jobs, "jobs", return_value=helpers):
            self.assertIsNone(self.a.due(self.root, self.t0 + 3 * self.a.HOURLY), "once an item for this cause")
        self.mark("R5", "x")
        self.mark("R6", "~")
        with patch("colony.jobs.item_use", return_value={}):
            self.a.due(self.root, self.t0 + 4 * self.a.HOURLY)

    def test_an_item_on_hold_is_never_read_as_costly(self):
        self.plan(self.items(1, 3, "x") + [("R4", "~", " — built; on hold: its reading, Dec 2"), ("R5", "~", "")])
        self.use(R1=10, R2=10, R3=12)
        self.seen_all()
        with patch("colony.jobs.item_use", return_value={"R5": {"lead": {}, "helpers": {"claude": 1.0}}}) as read:
            self.assertIsNone(self.a.due(self.root, self.t0 + self.a.HOURLY))
        self.assertEqual(read.call_args[0][1], ["R5"], "the one on hold is not even read")
        with patch("colony.jobs.item_use", return_value={"R4": {"lead": {}, "helpers": {"claude": 130.0}}}):
            self.assertIsNone(self.a.due(self.root, self.t0 + 3 * self.a.HOURLY), "held past the line: no reading")

    def test_trouble_comes_before_a_look_and_a_look_before_the_plan(self):
        self.plan(self.items(1, 3, "x") + self.items(4, 20))
        self.use(R1=50, R2=50, R3=50)                              # fifteen unseen at $50: past the backstop
        self.seen_all()
        st = self.a.state(self.root)
        st.update(named={"R4": "a0"}, seen=["R1", "R2", "R3", "R4", "R5"])
        board.save_json(self.a.state_path(self.root), st)
        self.mark("R4", "~")
        self.said("j1", "R6", "corrected")
        self.said("j2", "R6", "corrected")
        self.a.due(self.root, self.t0)
        at = self.t0 + self.a.SETTLE + 1
        self.assertEqual(self.a.due(self.root, at)["kind"], "corrected")
        self.visit(at)
        self.assertEqual(self.a.due(self.root, at + 1)["kind"], "look")
        self.visit(at + 1)
        self.assertEqual(self.a.due(self.root, at + 2)["kind"], "plan")

    def test_an_unanswered_note_holds_the_next_plan_reading_and_changing_nothing_stops_none(self):
        self.plan(self.items(1, 3, "x") + self.items(4, 5))
        self.use(R1=75, R2=75, R3=75)
        self.seen_all()
        clock = [self.t0]

        def more(a, b):
            """Nine new items, $675 at stake: due once settled."""
            text = (self.root / "ROADMAP.md").read_text().rstrip("\n")
            (self.root / "ROADMAP.md").write_text(text + "\n" + "\n".join(f"- [ ] R{k} Step R{k}" for k in range(a, b + 1)) + "\n")
            clock[0] += 1
            self.a.due(self.root, clock[0])
            clock[0] += self.a.SETTLE + self.a.SPACED + 1          # past the spacing too: the brakes are what is tried
            return self.a.due(self.root, clock[0])

        self.assertEqual(more(6, 14)["kind"], "plan")
        rec, _ = self.visit(clock[0])
        [note] = self.notes()
        self.assertIsNone(more(15, 23), "the last note unanswered: held")
        self.assertEqual(self.a.state(self.root)["wake"], clock[0] + self.a.HELD, "and looked at again")
        self.reply(note["id"], "changed: nothing; the overview matched the plan as I had it")
        clock[0] += 1
        self.assertEqual(self.a.due(self.root, clock[0])["kind"], "plan", "answered: it goes")
        self.visit(clock[0])
        second = self.notes()[-1]
        self.assertNotEqual(second["id"], note["id"], "an overview always goes to the lead")
        self.reply(second["id"], "changed: nothing")
        # R301: with an overview, changing nothing is a normal answer; two in a row once stopped plan readings
        self.assertEqual(more(24, 32)["kind"], "plan", "two in a row with nothing changed: read on as before")
        self.assertNotIn("plans", self.a.state(self.root))

    def test_a_rewritten_vision_makes_the_open_plan_new_again(self):
        hold = " — built; on hold: its reading, Dec 2"
        self.plan([(f"R{k}", "~", hold) for k in range(1, 3)] + self.items(3, 5, "x") + self.items(6, 14))
        self.use(R3=75, R4=75, R5=75)                              # nine unseen at $75: past the backstop
        self.seen_all()
        road = (self.root / "ROADMAP.md").read_text()
        (self.root / "ROADMAP.md").write_text(road.replace("An orchard that feeds the street.", "A vineyard that pays for itself."))
        self.assertIsNone(self.a.due(self.root, self.t0), "new to it again: it settles first")
        what = self.a.due(self.root, self.t0 + self.a.SETTLE + 1)
        self.assertEqual((what["kind"], what["items"]), ("plan", [f"R{k}" for k in range(6, 15)]))
        self.assertIn("R1", what["open"], "what is on hold stays in view as context, never what is at stake")
        self.assertEqual(what["stake"]["unseen"], 9)

    def test_what_finishes_while_a_reading_runs_is_left_for_the_next(self):
        # Dec 14: an item finished during a reading was counted as read, though the reading never saw it
        self.plan(self.items(1, 4))

        def ask(program, text, model, effort, root):
            self.mark("R4", "x")
            return dict(self.answer)
        with patch("colony.consult.ask", side_effect=ask):
            self.a.visit(self.root, "plan", now=self.t0)
        st = self.a.state(self.root)
        self.assertNotIn("R4", st["counted"], "finished after the reading began: not read")

    def test_a_finished_plan_is_read_as_built(self):
        self.plan(self.items(1, 3, "x") + self.items(4, 5))
        self.use(R1=50, R2=50, R3=50)
        self.seen_all()
        self.mark("R4", "x")
        self.mark("R5", "x")
        self.use(R4=120, R5=90)
        what = self.a.due(self.root, self.t0 + 60)
        self.assertEqual((what["kind"], what["done"], what["open"]), ("plan", ["R4", "R5"], []))
        rec, ask = self.visit(self.t0 + 60)
        brief = ask.call_args[0][1]
        for part in ("a finished plan, looked back on as built", "Every item is finished: the roadmap above is the plan as built",
                     "Step back and show the project's agent its project as one thing",
                     "- what the vision now has from this plan, and what it still lacks;",
                     "- what was built that the vision did not need;",
                     "- what held and what failed (an idea, an assumption, something left half-done);",
                     "- how the work went: what was added against finished, from where, and what has waited longest, "
                     "as far as the plan's files show.", "at most two questions"):
            self.assertIn(part, brief)
        for part in ("Before building", "Plan upkeep", "Nothing to change", "five points"):
            self.assertNotIn(part, brief)
        self.assertIn("your finished plan as built, against the vision", self.notes()[-1]["text"])

    def test_a_reading_is_never_handed_the_messages_the_person_left_for_the_agents_next_turn(self):
        # R214: they belong to the agent's own next turn, whichever model takes it, not to the architect's readings
        from colony import parked
        parked.add(self.root, "Should the orchard sell its apples?", now=self.t0 - 3600)
        self.plan(self.items(1, 8))
        self.a.due(self.root, self.t0)
        rec, ask = self.visit(self.t0 + self.a.SETTLE + 1, dict(self.answer, text="The plan serves one street.\n"
                                                                                  "Before building: none"))
        brief = ask.call_args[0][1]
        for part in ("Should the orchard sell its apples?", "To the person", "The person's messages to you"):
            self.assertNotIn(part, brief)
        self.assertEqual(rec["named"], [])
        self.assertNotIn("parked", rec)
        self.assertEqual(len(self.notes()), 1, "its overview goes to the agent, whatever waits for it")
        self.assertEqual([m["text"] for m in parked.waiting(self.root)], ["Should the orchard sell its apples?"])

    def test_the_brief_names_where_the_persons_words_are_kept_only_where_they_are(self):
        self.plan(self.items(1, 8))
        what = {"kind": "plan", "items": ["R1"], "open": ["R1"]}
        self.assertNotIn("own words are on record", self.a.brief(self.root, what))
        (self.root / "roadmap").mkdir(exist_ok=True)
        (self.root / "roadmap" / "R1.words.md").write_text("their words")
        (self.root / ".board" / "gates.jsonl").write_text("")
        said = self.a.brief(self.root, what)
        self.assertIn("roadmap/R#.words.md", said)
        self.assertIn(".board/gates.jsonl", said)
        self.assertNotIn("notes.jsonl", said)
        self.assertIn("What you still lack, and the project's agent has, is its conversations with the person", said)
        self.assertNotIn("Kept beside the vision", said)
        (self.root / "roadmap" / "vision-notes.md").write_text("- “Custom work goes around a module” (Nov 27)\n")
        said = self.a.brief(self.root, what)
        self.assertIn("### Kept beside the vision (roadmap/vision-notes.md)\n- “Custom work goes around a module”", said,
                      "what left the vision is read with it")

    def test_a_program_at_the_point_its_builds_pause_gets_no_reading_and_no_consultant(self):
        from colony import consult, providers
        self.plan(self.items(1, 6))
        self.mark("R1", "~")
        self.assertEqual(self.a.due(self.root, self.t0 + 60)["kind"], "plan")
        with patch("colony.usage.builds_stop", return_value="its week is at its stop"):
            self.assertIsNone(self.a.due(self.root, self.t0 + 61), "the person's credits are never what a reading draws")
            self.assertIsNone(self.visit(self.t0 + 61)[0])
        with patch.object(providers, "usable", return_value=True), patch.object(providers, "supplies", return_value=True), \
                patch.object(consult, "pick", side_effect=lambda k: ("m-" + k, "high", "why")), \
                patch("colony.usage.builds_stop", side_effect=lambda k, *a, **kw: "at its stop" if k == "codex" else None):
            who, note = consult.consultants()
        self.assertEqual([w[0] for w in who], ["claude"])
        self.assertIn("so one consultant", note)

    def test_a_program_past_the_projects_own_week_limit_gives_it_no_reading_and_no_consultant(self):
        # Dec 14: a project told to use Codex only (its Claude limit near nothing) would have had both on Claude
        from colony import consult, pool, providers
        picks = {"claude": {"model": "tall", "effort": "max"}, "codex": {"model": "shorter", "effort": "high"}}
        scored = {"claude": {"tall": [{"index": 70, "effort": "max"}]}, "codex": {"shorter": [{"index": 60, "effort": "high"}]}}
        board.project_settings(self.root, {"week_pause": "claude=0.01"})
        with patch.object(providers, "usable", return_value=True), patch.object(providers, "supplies", return_value=True), \
                patch("colony.selection.resolve", side_effect=lambda key, role, *a: dict(picks[key])), \
                patch("colony.bench.scored", side_effect=lambda key: scored.get(key, {})), \
                patch.object(consult, "pick", side_effect=lambda k: ("m-" + k, "high", "why")), \
                patch("colony.usage.builds_stop", return_value=None), \
                patch.object(pool, "week", side_effect=lambda key: (5, time.time() + 86400)):
            self.assertEqual(self.a.strongest()["program"], "claude", "colony-wide, the strongest")
            self.assertEqual(self.a.strongest(self.root)["program"], "codex", "for this project, the strongest it may use")
            who, note = consult.consultants(self.root)
            self.assertEqual([w[0] for w in who], ["codex"])
            self.assertIn("past this project's limit for it, so one consultant", note)
            self.assertEqual([w[0] for w in consult.consultants()[0]], ["claude", "codex"])

    def test_the_seat_is_the_strongest_across_programs_and_its_note_is_not_worded_as_the_persons(self):
        from colony import providers
        picks = {"claude": {"model": "tall", "effort": "max"}, "codex": {"model": "taller", "effort": "high"}}
        scored = {"claude": {"tall": [{"index": 60, "effort": "high"}, {"index": 64, "effort": "max"}]},
                  "codex": {"taller": [{"index": 66, "effort": "high"}, {"index": 50, "effort": "low"}]}}
        with patch.object(providers, "usable", return_value=True), patch.object(providers, "supplies", return_value=True), \
                patch("colony.selection.resolve", side_effect=lambda key, role, *a: dict(picks[key])), \
                patch("colony.bench.scored", side_effect=lambda key: scored.get(key, {})):
            self.assertEqual(self.a.strongest(), {"program": "codex", "model": "taller", "effort": "high"})
            scored["codex"]["taller"][0]["index"] = 61
            self.assertEqual(self.a.strongest()["model"], "tall", "ranked at the effort each would run at")
            picks["claude"]["evidence"], picks["codex"]["evidence"] = {"cost": 26.5}, {"cost": 6.1}
            scored["codex"]["taller"][0]["index"] = 62
            self.assertEqual(self.a.strongest()["model"], "taller", "at two points, the cheaper per task reads")
            with patch("colony.usage.spent", side_effect=lambda key, clock=None: {"tall": 99} if key == "claude" else {}):
                self.assertIsNone(self.a.waits("codex", "taller", 1), "a spent model two points ahead leaves the visit due")
                scored["codex"]["taller"][0]["index"] = 61
                self.assertEqual(self.a.waits("codex", "taller", 1), 99, "a spent model three points ahead holds the visit")
            self.assertEqual(self.a.strongest()["model"], "tall", "beyond two points, the stronger reads at any cost")
        said = board.render_notes([{"id": "n1", "author": "colony", "kind": "architect", "text": "x", "anchor": None}], "h")
        self.assertIn("not the person's word", said)
        self.assertNotIn("act on it as theirs", said)

    def test_the_seat_prefers_pool_zones_within_two_points(self):
        from colony import pool, turbo
        picks = {"claude": {"model": "tall", "effort": "max", "evidence": {"cost": 8}},
                 "codex": {"model": "taller", "effort": "high", "evidence": {"cost": 4}}}
        scored = {"claude": {"tall": [{"index": 64, "effort": "max"}]},
                  "codex": {"taller": [{"index": 66, "effort": "high"}]}}
        reset = self.t0 + 3 * DAY
        used = {"claude": 60, "codex": 61}
        pushing = {"claude": {"on": True, "hold": False, "at": self.t0, "resets_at": reset}}
        with patch.object(providers, "usable", return_value=True), patch.object(providers, "supplies", return_value=True), \
                patch("colony.selection.resolve", side_effect=lambda key, role, *a: dict(picks[key])), \
                patch("colony.bench.scored", side_effect=lambda key: scored.get(key, {})), \
                patch("colony.architect.time.time", return_value=self.t0), \
                patch.object(pool, "holds", return_value=1000), \
                patch("colony.usage.reading", side_effect=lambda key: {"at": self.t0, "windows": {
                    "weekly": {"used": used[key], "resets_at": reset}}}):
            self.assertEqual(self.a.strongest()["program"], "codex", "within tolerance, the cheaper share reads")
            turbo.save(pushing)
            self.assertEqual(self.a.strongest()["program"], "claude", "a Turbo week wins over a cheaper normal week")
            turbo.save({})
            used["codex"] = 65
            self.assertEqual(self.a.strongest()["program"], "claude", "the week further behind by more than tolerance reads")
            turbo.save(pushing)
            scored["codex"]["taller"][0]["index"] = 67
            self.assertEqual(self.a.strongest()["program"], "codex", "a three-point lead wins even from the worst zone")

    def test_the_seat_weighs_near_picks_by_week_capacity_and_pace(self):
        from colony import pool
        picks = {"claude": {"model": "tall", "effort": "max", "evidence": {"cost": 8}},
                 "codex": {"model": "taller", "effort": "high", "evidence": {"cost": 4}}}
        scored = {"claude": {"tall": [{"index": 64, "effort": "max"}]},
                  "codex": {"taller": [{"index": 63, "effort": "high"}]}}
        capacity = {"claude": 1500, "codex": 1000}
        pace = {"claude": 1, "codex": 1}
        with patch.object(providers, "usable", return_value=True), patch.object(providers, "supplies", return_value=True), \
                patch("colony.selection.resolve", side_effect=lambda key, role, *a: dict(picks[key])), \
                patch("colony.bench.scored", side_effect=lambda key: scored.get(key, {})), \
                patch.object(pool, "holds", side_effect=lambda key, now: capacity[key]), \
                patch.object(pool, "pressure", side_effect=lambda key, now: pace[key]):
            self.assertEqual(self.a.strongest()["program"], "codex", "at equal pace, the cheaper pick wins here")
            pace["codex"] = 1.5
            self.assertEqual(self.a.strongest()["program"], "claude", "the cheaper pick takes more of its week at this pace")
            pace["codex"] = None
            self.assertEqual(self.a.strongest()["program"], "codex", "with pressure missing, the cheaper pick wins")

    def test_a_paused_project_the_setting_off_or_a_spent_strongest_model_give_none(self):
        self.plan(self.items(1, 6))
        self.mark("R1", "~")
        with patch("colony.board.paused", return_value={"at": board.now(), "by": "person"}):
            self.assertIsNone(self.a.due(self.root, self.t0 + 60))
        board.set_setting("architect", "off")
        self.assertIsNone(self.a.due(self.root, self.t0 + 60))
        board.set_setting("architect", "on")
        with patch("colony.usage.spent", return_value={"claude-opus-5-5": self.t0 + 9999}):
            self.assertIsNone(self.a.due(self.root, self.t0 + 60))
            self.assertIsNone(self.visit(self.t0 + 60)[0])
        scored = {"claude-opus-5-5": [{"index": 70}], "claude-fable-5-2": [{"index": 80}]}
        with patch("colony.usage.spent", return_value={"claude-fable-5-2": self.t0 + 9999}), \
                patch("colony.bench.scored", return_value=scored):
            self.assertIsNone(self.a.due(self.root, self.t0 + 60))
        with patch("colony.usage.spent", return_value={"claude-haiku-5": self.t0 + 9999}), \
                patch("colony.bench.scored", return_value=dict(scored, **{"claude-haiku-5": [{"index": 40}]})):
            self.assertEqual(self.a.due(self.root, self.t0 + 60)["kind"], "plan", "a weaker one spent holds nothing")

    def test_the_note_names_the_notes_file_and_the_model_and_is_not_the_person_s(self):
        self.plan(self.items(1, 8))
        with patch("colony.consult.ask", return_value=dict(self.answer)):
            rec = self.a.visit(self.root, "plan", now=self.t0)        # by hand: no setting, no timer
        self.assertEqual(rec["items"], [f"R{k}" for k in range(1, 9)])
        [note] = self.notes()
        self.assertIn(rec["notes"], note["text"])
        self.assertIn("claude-opus-5-5", note["text"])
        self.assertIn(f"colony noted {note['id']} ", note["text"])
        self.assertIn("It is a model's reading, not the person's word.", note["text"])
        self.assertIn(note["author"], board.NOT_PERSON)
        self.assertEqual(note["author"], "colony")
        self.assertFalse(note.get("quiet"))
        self.assertIn("Merge R3 and R4", Path(rec["notes"]).read_text())
        self.assertEqual(rec["note"], note["id"])
        with self.assertRaises(ValueError):
            self.a.asked(self.root, "phase")

    def test_a_plan_reading_asks_for_an_overview_and_at_most_two_questions_with_no_plan_upkeep(self):
        # R301, the person's direction of Dec 16: the plan reading shows the whole and at most asks; nothing is owed
        self.plan(self.items(1, 2, "x") + self.items(3, 6))
        what = {"kind": "plan", "items": ["R3", "R4", "R5", "R6"], "done": [], "open": ["R3", "R4", "R5", "R6"],
                "first": True}
        brief = self.a.brief(self.root, what)
        task = brief.split("## Your task")[1]
        for part in ("Step back and show the project's agent its project as one thing, the way someone who has read all "
                     "of it would brief a person deep in the work. One screen:\n- what the vision asks;\n",
                     "- how the parts hang together: what shares an idea or code, what waits on what, what says the same "
                     "thing twice;",
                     "- how the work has gone: what was added against finished, from where, and what has waited "
                     "longest, as far as the plan's files show.",
                     "Facts, each naming the file or record it rests on.", "show the structure, not the list",
                     "don't tell the agent what to do or how to work",
                     "at most two questions, each one sentence ending in '?'", "Where nothing is, ask nothing.",
                     "`Before building: none`"):
            self.assertIn(part, task)
        for part in ("Plan upkeep", "five points", "Nothing to change", "the counts above", "git ",
                     "## How the work has gone"):
            self.assertNotIn(part, brief, "no counts kept, no history in git")
        built = self.a.brief(self.root, dict(what, open=[]))
        self.assertIn("at most two questions", built)
        for part in ("Plan upkeep", "five points", "Nothing to change", "Before building"):
            self.assertNotIn(part, built)

    def test_a_plan_readings_note_carries_no_tally_while_a_looks_and_a_diagnosis_s_do(self):
        plan = self.a.note_text({"kind": "plan", "items": ["R1"], "open": ["R1"], "done": []}, "m", "a1.md", "n1", ["R1"])
        for part in ("Its overview: a1.md", "weigh any question it asks, and take up only what you judge worth it",
                     "goes to the person as always", "It asked to see R1 before it is built",
                     'Then `colony noted n1 "changed: … (or nothing)"`.', "It is a model's reading, not the person's word."):
            self.assertIn(part, plan)
        for part in ("taken up", "N of M", "sees further", "Take up each point"):
            self.assertNotIn(part, plan)
        self.assertNotIn("taken up", self.a.note_text({"kind": "plan", "items": ["R1"], "open": []}, "m", "a1.md", "n1"))
        look = self.a.note_text({"kind": "look", "items": ["R1"]}, "m", "a2.md", "n2")
        trouble = self.a.note_text({"kind": "failure", "items": ["R1"], "returns": 2}, "m", "a3.md", "n3")
        for note in (look, trouble):
            self.assertIn('colony noted', note)
            self.assertIn("taken up N of M: …; left: … because …", note)
            self.assertIn("N of its M points", note)

    def test_a_plan_reading_always_sends_its_overview(self):
        # `Nothing to change.` was the answer to a list of changes (before R301); an overview always has something
        self.plan(self.items(1, 8))
        self.a.due(self.root, self.t0)
        rec, _ = self.visit(self.t0 + self.a.SETTLE + 1, dict(self.answer, text="`Nothing to change.`\n"))
        self.assertFalse(rec["nothing"])
        [note] = self.notes()
        self.assertEqual(rec["note"], note["id"])
        self.assertIsNotNone(self.a.state(self.root)["answered_at"])

    def test_the_brief_carries_the_plans_history_from_git_and_none_without_it(self):
        # R301: every seat reads it in the brief (a Claude seat has no shell to read git with)
        what = {"kind": "plan", "items": ["R5", "R6"], "done": [], "open": ["R2", "R3", "R4", "R5", "R6"], "first": False}
        self.plan(self.items(1, 4))
        self.assertNotIn("## How the work has gone", self.a.brief(self.root, what), "no history in git: no section")
        now = time.time()
        for args in (("init", "-q", "-b", "main"), ("config", "user.name", "Fixture"),
                     ("config", "user.email", "fixture@users.noreply.github.com")):
            subprocess.run(["git", "-C", str(self.root), *args], check=True, capture_output=True)

        def commit(days_ago, *milestones):
            self.plan(*milestones)
            at = f"@{int(now - days_ago * 86400)} +0000"
            subprocess.run(["git", "-C", str(self.root), "commit", "-qam", f"{days_ago} days ago"],
                           check=True, capture_output=True, env=dict(os.environ, GIT_AUTHOR_DATE=at, GIT_COMMITTER_DATE=at))
        subprocess.run(["git", "-C", str(self.root), "add", "ROADMAP.md"], check=True, capture_output=True)
        commit(20, self.items(1, 4))
        commit(10, [("R1", "x", "")] + self.items(2, 5))
        commit(2, [("R1", "x", ""), ("R2", "~", " — built; on hold: its reading, Dec 2")] + self.items(3, 6))
        brief = self.a.brief(self.root, what)
        self.assertIn("\n\n## How the work has gone\n\nAdded and finished across the whole plan, by week", brief)
        self.assertLess(brief.index("## The roadmap"), brief.index("## How the work has gone"), "near the roadmap")
        story = brief.split("## How the work has gone\n\n")[1].split("\n\n")[0]
        self.assertEqual(story.splitlines()[1:], [
            "- the last 7 days: 1 added, 0 finished",
            "- 8 to 14 days ago: 1 added, 1 finished",
            "- 15 to 21 days ago: 4 added, 0 finished",
            "- 22 to 28 days ago: 0 added, 0 finished",
            "Open items waiting longest since they were added:",
            "- R2: added 20 days ago; doing for 2 days, on hold",
            "- R3: added 20 days ago; todo for 20 days",
            "- R4: added 20 days ago; todo for 20 days",
            "- R5: added 10 days ago; todo for 10 days",
            "- R6: added 2 days ago; todo for 2 days"])
        self.assertIn("- how the work has gone: the history above, for what was added against finished", brief)
        self.assertNotIn("as far as the plan's files show", brief)

    def test_a_failed_answer_retries_later_and_one_on_its_own_limit_waits_for_it(self):
        self.plan(self.items(1, 8))
        self.a.due(self.root, self.t0)
        at = self.t0 + self.a.SETTLE + 1
        rec, _ = self.visit(at, {"text": "", "cost": None, "error": "Timeout"})
        self.assertEqual((rec["error"], rec["notes"]), ("Timeout", None))
        self.assertEqual(self.notes(), [])
        failed = self.a.state(self.root)["failed_at"]
        self.assertIsNone(self.a.due(self.root, failed + self.a.RETRY - 1))
        self.assertEqual(self.a.due(self.root, failed + self.a.RETRY + 1)["kind"], "plan")
        with patch("colony.consult.own_limit", return_value="Opus"), patch("colony.usage.mark_spent") as marked, \
                patch("colony.usage.repick"):
            rec, _ = self.visit(failed + self.a.RETRY + 1, {"text": "", "cost": None, "error": "Opus limit reached"})
        self.assertEqual(marked.call_args[0][:2], ("claude", "Opus"))
        self.assertEqual(rec["limit"], "Opus")
        self.assertEqual(self.a.state(self.root)["failed_at"], failed, "a spent model is waited for, not a failure")
        self.assertEqual(len(self.a.visits(self.root)), 2, "attempts are logged too")

    def settle(self):
        for _ in range(500):
            if not self.a._busy.locked():
                return
            time.sleep(0.01)
        self.fail("the look never finished")

    def test_check_costs_nothing_while_the_roadmap_stands_and_runs_a_due_visit_in_a_thread(self):
        self.plan(self.items(1, 6, "x") + self.items(7, 9))
        self.assertTrue(self.a.check(self.root))                      # first sight, looked at in a thread
        self.settle()
        self.assertIsNotNone(self.a.state(self.root))
        with patch("colony.jobs.jobs", side_effect=AssertionError("read the jobs")), \
                patch("colony.jobs.item_uses", side_effect=AssertionError("read the item use")), \
                patch("colony.board.gates", side_effect=AssertionError("read the gates")), \
                patch.object(self.a, "due", side_effect=AssertionError("looked again")):
            for _ in range(3):
                self.assertIsNone(self.a.check(self.root))
        self.mark("R7", "~")
        ran = []
        with patch.object(self.a, "visit", side_effect=lambda root, what: ran.append(what)):
            self.assertTrue(self.a.check(self.root))
            self.settle()
        self.assertFalse(self.a._busy.locked(), "the next reading may run")
        [what] = ran
        self.assertEqual(what["kind"], "plan")

    def test_a_shared_roadmap_is_read_once_and_its_note_goes_to_the_declared_lead(self):
        from colony import lead
        helper = self.base / "orchard-helper"
        (helper / ".board").mkdir(parents=True)
        group = dict(id="g", canonical=str(self.root.resolve()), members=[str(self.root.resolve()), str(helper.resolve())],
                     lead=str(helper.resolve()), generation=1, owners={}, assignments={}, checkpoints=[], goals={}, paused=False)
        lead.location().parent.mkdir(parents=True, exist_ok=True)
        lead.location().write_text(json.dumps({"g": group}))
        self.plan(self.items(1, 8))
        self.assertIsNone(self.a.check(self.root), "a member that does not lead it is spared")
        self.assertIsNone(self.a.state(self.root))
        what = {"kind": "plan", "items": [f"R{k}" for k in range(1, 9)], "open": [f"R{k}" for k in range(1, 9)]}
        with patch("colony.consult.ask", return_value=dict(self.answer)) as ask:
            rec = self.a.visit(helper, what, now=self.t0)
        self.assertTrue(Path(rec["notes"]).is_relative_to(self.root), "kept beside the plan")
        self.assertEqual([n["kind"] for n in board.notes(helper)], ["architect"])
        self.assertEqual(self.notes(), [])
        self.assertIsNotNone(self.a.state(self.root)["answered_at"])


if __name__ == "__main__":
    unittest.main()
