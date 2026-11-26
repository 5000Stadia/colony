"""Each helper job's cost and how it turned out (R191): read from the programs' own records, the outcome the agent's
word, and an item's cost its jobs' with its agent's own share apart."""
import io
import json
import os
import sqlite3
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from colony import board, hand, jobs, providers, tokens, usage

T0 = 1795600000.0                                   # Nov 25, 2026


def stamp(t):
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(t)) + f".{int(t * 1000) % 1000:03d}Z"


def claude_line(t, kind, content, **more):
    return dict(type=kind, timestamp=stamp(t), message=dict(role=kind, content=content, **more))


def reply(t, mid, content, usage=(100, 1000, 200, 50), model="claude-opus-5-5"):
    fresh, read, write, out = usage
    return claude_line(t, "assistant", content, id=mid, model=model,
                       usage=dict(input_tokens=fresh, cache_read_input_tokens=read, cache_creation_input_tokens=write,
                                  output_tokens=out))


def codex_count(t, last, total, used=None):
    payload = dict(type="token_count", info=dict(last_token_usage=dict(input_tokens=last[0], cached_input_tokens=last[1],
                                                                        cache_write_input_tokens=0, output_tokens=last[2]),
                                                 total_token_usage=dict(total_tokens=total)))
    if used is not None:
        payload["rate_limits"] = {"primary": {"used_percent": used, "window_minutes": 10080}}
    return dict(timestamp=stamp(t), type="event_msg", payload=payload)


def write_jsonl(path, lines):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(x) + "\n" for x in lines))


class JobsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name)
        self.root = base / "proj"
        (self.root / ".board").mkdir(parents=True)
        (self.root / "ROADMAP.md").write_text("# Plan\n\n## M1 — First\n- [~] R1 The first part\n- [ ] R2 The second part\n")
        self.claude_home, self.codex_home = base / "claude", base / "codex"
        env = patch.dict(os.environ, COLONY_BOARD_HOME=str(base / "home"), CLAUDE_CONFIG_DIR=str(self.claude_home),
                         CODEX_HOME=str(self.codex_home), COLONY_CODEX_SOURCE_HOME=str(self.codex_home))
        env.start()
        self.addCleanup(env.stop)
        for target, name, value in ((board, "projects", lambda *a, **k: [self.root]),
                                    (board, "codex_homes", lambda: base / "no-remote"),
                                    (jobs, "_share", lambda program, dollars, now: dollars / 1000),
                                    (tokens, "_PRICES", {})):
            p = patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)
        p = patch("colony.bench.token_price", lambda model: {"claude-opus-5-5": (4, 20), "gpt-6.2-sol": (1, 8)}.get(model))
        p.start()
        self.addCleanup(p.stop)
        self.db = self.codex_home / "state_5.sqlite"
        self.codex_home.mkdir(parents=True)
        db = sqlite3.connect(self.db)
        db.execute("CREATE TABLE threads (id TEXT, rollout_path TEXT, created_at INTEGER, source TEXT, cwd TEXT, "
                   "agent_role TEXT, agent_nickname TEXT, agent_path TEXT, model TEXT, reasoning_effort TEXT, "
                   "first_user_message TEXT)")
        db.commit()
        db.close()

    def thread(self, ident, rollout, created, source, cwd, role=None, first="", path=None):
        db = sqlite3.connect(self.db)
        db.execute("INSERT INTO threads VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                   (ident, str(rollout), int(created), source, str(cwd), role, "Kuhn", path, "gpt-6.2-sol", "medium", first))
        db.commit()
        db.close()

    def claude_helper(self, ident, lines, meta):
        folder = self.claude_home / "projects" / jobs._mangled(self.root) / "session-1" / "subagents"
        write_jsonl(folder / f"agent-{ident}.jsonl", lines)
        (folder / f"agent-{ident}.meta.json").write_text(json.dumps(meta))

    # ------------------------------------------------------------ its time

    def test_a_runs_time_is_the_model_at_work_commands_running_and_waiting(self):
        times = [0, 10, 70, 80, 700, 710, 2000]
        model, cmds, wait = jobs.split(times, commands=[(10, 70)], waits=[(80, 700)])
        self.assertEqual((model, cmds, wait), (10 + 10 + 10, 60, 620 + 1290))  # the last stretch is a pause

    # ------------------------------------------------------------ a Claude Code helper

    def test_a_claude_helper_is_read_from_its_own_transcript_each_reply_once(self):
        lines = [claude_line(T0, "user", "Build R2's second part, as R2 says (R1 is done)."),
                 reply(T0 + 5, "m1", [{"type": "text", "text": "reading"}]),
                 reply(T0 + 5, "m1", [{"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "make test"}}]),
                 claude_line(T0 + 65, "user", [{"type": "tool_result", "tool_use_id": "t1", "content": "ok"}]),
                 reply(T0 + 70, "m2", [{"type": "tool_use", "id": "t2", "name": "Bash",
                                        "input": {"command": "until [ -e done ]; do sleep 5; done"}}]),
                 claude_line(T0 + 670, "user", [{"type": "tool_result", "tool_use_id": "t2", "content": ""}]),
                 reply(T0 + 680, "m3", [{"type": "text", "text": "done"}])]
        self.claude_helper("a1b2c3d4e5f6a7b8c", lines, {"agentType": "colony-routine", "description": "Build the second part",
                                                         "toolUseId": "toolu_1", "finished": True})
        board.append(self.root, "job-starts.jsonl", {"use": "toolu_1", "at": board.now(), "tier": "routine",
                                                     "model": "claude-opus-5-5", "effort": "high"})
        [job] = jobs.jobs(self.root, since=T0 - 60, now=T0 + 3600)
        self.assertEqual((job["program"], job["tier"], job["model"], job["effort"]), ("claude", "routine", "claude-opus-5-5", "high"))
        self.assertEqual(job["tokens"]["claude-opus-5-5"], [300, 3000, 600, 150], "three replies, m1 counted once")
        self.assertEqual(job["waiting_tokens"]["claude-opus-5-5"], [100, 1000, 200, 50], "the call straight after the wait")
        self.assertEqual(job["time"], (5 + 5 + 10, 60, 600))
        self.assertEqual((job["item"], job["item_sure"]), ("R2", False), "named most in its brief: a guess")
        price = (300 * 4 + 3000 * 0.4 + 600 * 5 + 150 * 20) / 1e6
        self.assertAlmostEqual(job["dollars"], price)
        self.assertIn("R2?", jobs.line(job))

    # ------------------------------------------------------------ a job handed to Codex, and what it spawned

    def test_a_handed_job_is_read_from_its_codex_conversation_with_its_own_helpers_under_it(self):
        session = "01a20a68-bfa3-7491-aa05-2c117cd0d906"
        rollout = self.codex_home / "sessions" / "2026" / "11" / "25" / f"rollout-2026-11-25T01-00-00-{session}.jsonl"
        write_jsonl(rollout, [
            dict(timestamp=stamp(T0), type="turn_context", payload=dict(model="gpt-6.2-sol", effort="medium")),
            dict(timestamp=stamp(T0), type="event_msg", payload=dict(type="user_message", message=hand.PREAMBLE + "Fix it")),
            codex_count(T0 + 5, (1000, 800, 10), 1010, used=42.0),
            dict(timestamp=stamp(T0 + 6), type="response_item", payload=dict(type="function_call", name="wait", call_id="c1",
                                                                              arguments="{}")),
            dict(timestamp=stamp(T0 + 66), type="response_item", payload=dict(type="function_call_output", call_id="c1")),
            codex_count(T0 + 70, (1200, 1000, 5), 2215),
            codex_count(T0 + 71, (1200, 1000, 5), 2215)])        # Codex repeats a run's last count at its end
        job = dict(id="h1234abcd", at=stamp(T0)[:19] + "Z", tier="routine", cwd=str(self.root), program="codex",
                   model="gpt-6.2-sol", effort="medium", why="x", description="Build R1's fix", prompt="Fix it",
                   state="done", ended=stamp(T0 + 71)[:19] + "Z")
        (hand.folder(self.root)).mkdir(parents=True, exist_ok=True)
        (hand.folder(self.root) / "h1234abcd.json").write_text(json.dumps(job))
        self.thread(session, rollout, T0, "exec", self.root, first=hand.PREAMBLE + "Fix it")
        child = self.codex_home / "sessions" / "2026" / "11" / "25" / "rollout-2026-11-25T01-01-00-child.jsonl"
        write_jsonl(child, [codex_count(T0 + 20, (500, 0, 5), 505)])
        self.thread("child-1", child, T0 + 20, json.dumps({"subagent": {"thread_spawn": {"parent_thread_id": session}}}),
                    self.root, path="/root/browser_check")
        found = jobs.jobs(self.root, since=T0 - 60, now=T0 + 3600)
        self.assertEqual([j["id"] for j in found], ["h1234abcd", "child-1"])
        handed, sub = found
        self.assertEqual(handed["tokens"]["gpt-6.2-sol"], [400, 1800, 0, 15], "the repeated last count once")
        self.assertEqual(handed["waiting_tokens"]["gpt-6.2-sol"], [200, 1000, 0, 5])
        self.assertEqual((handed["item"], handed["item_sure"]), ("R1", True), "named in its description")
        self.assertEqual(handed["weeks"]["codex"], 42.0, "the week Codex wrote as it began")
        self.assertEqual((sub["parent"], sub["item"], sub["description"]), ("h1234abcd", "R1", "browser check"))
        tokens_state = {"hours": {}, "models": {}}
        tokens._codex(tokens_state, rollout, {"at": 0})
        self.assertEqual(sum(sum(v) for v in tokens_state["models"].values()), 400 + 1800 + 15,
                         "the ledger of tokens counts the repeat once too")

    def test_a_finished_items_use_is_kept_as_each_programs_week_its_agents_share_and_its_helpers(self):
        # R196, the person: the roadmap's finished items show what they used
        from colony import pool
        self.root.joinpath("ROADMAP.md").write_text("# Plan\n\n## M1 — First\n- [x] R109 Information pages\n")
        self.claude_helper("b1b2c3d4e5f6a7b8c", [claude_line(T0, "user", "Build R109's information pages."),
                                                 reply(T0 + 5, "m1", [{"type": "text", "text": "done"}])],
                           {"agentType": "colony-routine", "description": "Build R109", "toolUseId": "toolu_9", "finished": True})
        times = {"R109": {"state": "done", "first": T0 - 600, "at": T0 + 3600, "created": T0 - 900}}
        with patch.object(board, "item_times", return_value=times), patch.object(pool, "holds", return_value=200.0):
            got = jobs.keep_use(self.root, now=T0 + 3700)
            self.assertGreater(got["R109"]["helpers"]["claude"], 0, "its helper's cost, by the item its brief served")
            self.assertAlmostEqual(got["R109"]["weeks"]["claude"], 100 * got["R109"]["helpers"]["claude"] / 200, places=1)
            self.assertEqual(jobs.keep_use(self.root, now=T0 + 3800), {}, "kept: not read again before it settles")
            self.assertIn("R109", jobs.keep_use(self.root, now=T0 + 3600 + jobs.SETTLED + 1), "read again once settled")
            self.assertEqual(jobs.keep_use(self.root, now=T0 + 3600 + jobs.SETTLED + 60), {}, "then kept")
        self.assertEqual(set(jobs.item_uses(self.root)["R109"]), {"lead", "helpers", "weeks", "finished", "read"})
        line = jobs.use_line({"weeks": {"claude": 2.1, "codex": 0.3}, "lead": {"claude": 4.0},
                              "helpers": {"claude": 12.0, "codex": 2.0}})
        self.assertEqual(line, "Used 2.1% of Claude Code's week (its agent 0.5%, helpers 1.6%) · 0.3% of Codex's week (helpers)")
        self.assertEqual(jobs.use_line({"weeks": {"claude": 0.01}, "lead": {"claude": 0.02}}), "", "too little to say")

    def test_a_helper_codex_spawned_goes_by_its_task_name_and_its_own_words_name_its_item(self):
        # Nov 25, a project's report: a native start gives its agent no colony id, and the brief is sealed on both sides
        self.root.joinpath("ROADMAP.md").write_text("# Plan\n\n## M1 — First\n- [~] R1 The first part\n"
                                                    "- [~] R109 Information pages\n- [~] R110 Saved pages\n")
        sealed = dict(type="agent_message", author="/root", recipient="/root/information_pages",
                      content=[dict(type="input_text", text="Message Type: NEW_TASK\nTask name: /root/information_pages\n"
                                                             "Sender: /root\nPayload:\n"),
                               dict(type="encrypted_content", encrypted_content="gAAAA")])
        said = lambda t, text: dict(timestamp=stamp(t), type="response_item", payload=dict(
            type="message", role="assistant", content=[dict(type="output_text", text=text)]))
        spawn = lambda parent: json.dumps({"subagent": {"thread_spawn": {"parent_thread_id": parent}}})
        for ident, t in (("01a2-old", T0), ("01a2-new", T0 + 600)):
            rollout = self.codex_home / "sessions" / "2026" / "11" / "25" / f"rollout-2026-11-25T01-00-00-{ident}.jsonl"
            write_jsonl(rollout, [
                dict(timestamp=stamp(t), type="turn_context", payload=dict(model="gpt-6.2-astra", effort="xhigh")),
                dict(timestamp=stamp(t), type="response_item", payload=sealed),
                said(t + 5, "I'll trace how Sections work, then write the R109 checks; R110's pages come after."),
                codex_count(t + 20, (500, 0, 5), 505),
                said(t + 30, "Done: the R109 editor and its checks are in.")])
            self.thread(ident, rollout, t, spawn("lead-1"), self.root, role="colony-stepup", path="/root/information_pages")
        now = T0 + 3600
        found = {j["id"]: j for j in jobs.jobs(self.root, since=T0 - 60, now=now)}
        self.assertEqual((found["01a2-new"]["item"], found["01a2-new"]["task"]), ("R109", "information_pages"),
                         "the item it names most in its own words")
        said_back = jobs.say(self.root, "information_pages", "accepted", now=now)
        self.assertIn("01a2-new", said_back, "its task name is its id: the newest of that name")
        self.assertIn("for R109", said_back)
        self.assertEqual(jobs.find(self.root, "/root/information_pages", now)["id"], "01a2-new")
        self.assertEqual(jobs.find(self.root, "01a2-old", now)["id"], "01a2-old", "an older one, by its whole id")
        from colony import providers
        self.assertIn("task_name that begins with the item it serves", providers.get("codex").HELPER_CALL)
        self.assertIn("its task name is its id for colony job", providers.get("codex").HELPER_CALL)

    def test_an_item_is_found_in_a_description_whatever_its_case(self):
        # Codex agents name their helpers by path, lower case: /root/r211_artifact_review
        self.assertEqual(jobs.item_of("r211 artifact review", [], {"R211"}), "R211")
        self.assertEqual(jobs.item_of("Review R2 again", [], {"R2"}), "R2")
        self.assertIsNone(jobs.item_of("r9 review", [], {"R2"}))

    # ------------------------------------------------------------ the outcome, the agent's word

    def test_the_agents_word_on_a_job_is_kept_and_unsaid_is_unknown(self):
        self.claude_helper("a9f8e7d6c5b4a3f2e", [claude_line(T0, "user", "Look into it"), reply(T0 + 30, "m1", [])],
                           {"agentType": "colony-chores", "description": "Look into the slow page"})
        now = T0 + 3600
        [job] = jobs.jobs(self.root, since=T0 - 60, now=now)
        self.assertEqual((job["outcome"], job["item"]), ({}, "R1"), "unsaid; the one item in progress then, a guess")
        self.assertIn("unsaid", jobs.line(job))
        with self.assertRaises(ValueError):
            jobs.say(self.root, "a9f8", "corrected", now=now)          # corrected says who found it
        with self.assertRaises(KeyError):
            jobs.say(self.root, "a0000", "accepted", now=now)
        said = jobs.say(self.root, "a9f8", "corrected", by="review", item="R2", why="missed a case", now=now)
        self.assertIn("a9f8e7d6c5b4a3f2e", said)
        [job] = jobs.jobs(self.root, since=T0 - 60, now=now)
        self.assertEqual((job["outcome"]["outcome"], job["outcome"]["by"], job["item"], job["item_sure"]),
                         ("corrected", "review", "R2", True))
        text = jobs.report(self.root, "R2", now=now)
        self.assertIn("1 job", text)
        self.assertIn("1 corrected", text)
        with self.assertRaises(ValueError):
            jobs.say(self.root, "a9f8", None, now=now)                  # neither an outcome nor an item
        said = jobs.say(self.root, "a9f8", None, item="R1", now=now)     # the item alone keeps the outcome said
        self.assertIn("corrected, found by review, for R1", said)
        [job] = jobs.jobs(self.root, since=T0 - 60, now=now)
        self.assertEqual((job["outcome"]["outcome"], job["outcome"]["why"], job["item"], job["item_sure"]),
                         ("corrected", "missed a case", "R1", True))

    def test_a_note_on_what_a_job_showed_of_its_model_is_kept_with_the_model_and_handed_back(self):
        # R194: the agent notes what plainly showed; colony keys it to the model and hands it back beside the tiers
        from colony import bench
        self.claude_helper("b1f8e7d6c5b4a3f2e", [claude_line(T0, "user", "Build it"), reply(T0 + 30, "m1", [])],
                           {"agentType": "colony-routine", "description": "R1 build the tax table"})
        now = T0 + 3600
        with self.assertRaises(ValueError):
            jobs.say(self.root, "b1f8", None, note="   ", now=now)           # an empty note says nothing
        said = jobs.say(self.root, "b1f8", None, note="Missed every\n rounding case in the tax table", now=now)
        self.assertIn("outcome unsaid", said)
        self.assertIn("the note on claude-opus-5-5 comes back", said)
        jobs.say(self.root, "b1f8", "corrected", by="review", now=now)       # a later word keeps the note
        [w] = jobs.model_notes(self.root, now=time.time())
        self.assertEqual((w["note"], w["model"], w["tier"], w["outcome"], w["by"]),
                         ("Missed every rounding case in the tax table", "claude-opus-5-5", "routine", "corrected", "review"))
        self.assertEqual(jobs.model_notes(self.root, now=time.time() + 46 * 86400), [], "45 days, then gone")
        with patch.object(bench, "effective", lambda root: {"routine": {"model": "claude-opus-5-5", "effort": "high",
                                                                        "own": False}}):
            text = bench.plan_text(self.root)
        self.assertIn("--note", text)
        self.assertIn("Your notes on how models did", text)
        self.assertRegex(text, r"\n- [^\n]*, routine, \w{3} \d\d: Missed every rounding case in the tax table$")

    def test_notes_handed_back_are_the_newest_two_a_model_eight_in_all(self):
        words = [{"job": f"j{i}", "note": f"n{i}", "noted_at": T0 + i, "model": f"m{i % 6}", "program": "claude"}
                 for i in range(20)]
        with patch.object(jobs, "outcomes", lambda root: {w["job"]: w for w in words}):
            got = jobs.model_notes(self.root, now=T0 + 100)
        self.assertEqual([w["note"] for w in got], ["n19", "n18", "n17", "n16", "n15", "n14", "n13", "n12"])
        with patch.object(jobs, "outcomes", lambda root: {w["job"]: w for w in words if w["model"] == "m1"}):
            self.assertEqual([w["note"] for w in jobs.model_notes(self.root, now=T0 + 100)], ["n19", "n13"])

    # ------------------------------------------------------------ the agent's own share of an item

    def test_the_agents_own_turns_are_split_among_the_items_in_progress_then(self):
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        git = ["git", "-C", str(self.root), "-c", "user.name=t", "-c", "user.email=t@t"]
        road = self.root / "ROADMAP.md"

        def commit(text, t):
            road.write_text(text)
            subprocess.run(git + ["add", "ROADMAP.md"], check=True)
            subprocess.run(git + ["commit", "-q", "-m", "plan"], check=True,
                           env=dict(os.environ, GIT_COMMITTER_DATE=f"@{int(t)} +0000", GIT_AUTHOR_DATE=f"@{int(t)} +0000"))
        commit("# Plan\n\n## M1 — First\n- [~] R1 The first part\n- [ ] R2 The second part\n", T0)
        commit("# Plan\n\n## M1 — First\n- [~] R1 The first part\n- [~] R2 The second part\n", T0 + 3600)
        lead = self.claude_home / "projects" / jobs._mangled(self.root) / "session-1.jsonl"
        write_jsonl(lead, [reply(T0 + 1200, "l1", [], usage=(1_000_000, 0, 0, 0)),          # $4, R1 alone
                           reply(T0 + 4800, "l2", [], usage=(1_000_000, 0, 0, 0))])         # $4, R1 and R2
        dollars, shared, spans = jobs.lead_share(self.root, "R1", T0 - 60, now=T0 + 7200)
        self.assertAlmostEqual(dollars, 4 + 2)
        self.assertEqual((shared, spans), (1, 2))
        self.assertAlmostEqual(jobs.lead_share(self.root, "R2", T0 - 60, now=T0 + 7200)[0], 2)


class WeeksTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        env = patch.dict(os.environ, COLONY_BOARD_HOME=self.tmp.name)
        env.start()
        self.addCleanup(env.stop)
        self.readings = {"claude": {"weekly": {"used": 40, "resets_at": T0 + 86400}}, "codex": {}}
        p = patch.object(usage, "read", lambda key, raw=False: self.readings.get(key, {}))
        p.start()
        self.addCleanup(p.stop)

    def test_each_weeks_use_is_kept_as_it_moves_and_read_back_at_a_time(self):
        self.assertEqual(len(usage.log_weeks(T0)), 1)
        self.assertEqual(usage.log_weeks(T0 + 60), [], "no line while it stands still")
        self.readings["claude"]["weekly"]["used"] = 45
        usage.log_weeks(T0 + 600)
        self.assertEqual(usage.week_at("claude", T0 + 300), (40, T0 + 86400))
        self.assertEqual(usage.week_at("claude", T0 + 700)[0], 45)
        self.assertEqual(usage.week_at("claude", T0 + 90000)[0], 0, "past its reset: a new week")
        self.assertEqual(usage.week_at("claude", T0 - 10), (None, None), "before the record reaches")
        self.assertEqual(usage.week_at("codex", T0 + 700), (None, None))


class StartNoteTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        env = patch.dict(os.environ, COLONY_BOARD_HOME=self.tmp.name)
        env.start()
        self.addCleanup(env.stop)
        self.root = Path(self.tmp.name) / "proj"
        (self.root / ".board").mkdir(parents=True)

    def test_a_helper_starting_at_home_is_noted_with_the_pair_it_runs_at(self):
        payload = {"cwd": str(self.root), "tool_use_id": "toolu_9",
                   "tool_input": {"subagent_type": "colony-routine", "prompt": "Build it", "description": "Build it"}}
        with patch.object(board, "root_of", lambda cwd=".": self.root), \
                patch.object(providers, "of", lambda root: providers.PROVIDERS["claude"]), \
                patch("colony.pool.choose", lambda root, tier: {"program": "claude", "model": "m", "why": "home"}), \
                patch("colony.selection.helper", lambda root, tier: {"model": "claude-opus-5-5", "effort": "high"}):
            out = io.StringIO()
            hand.hook(io.StringIO(json.dumps(payload)), out)
        self.assertEqual(out.getvalue(), "", "it starts as usual")
        [note] = [json.loads(x) for x in (self.root / ".board" / "job-starts.jsonl").read_text().splitlines()]
        self.assertEqual((note["use"], note["tier"], note["model"], note["effort"]), ("toolu_9", "routine", "claude-opus-5-5", "high"))


class TrialTest(unittest.TestCase):
    """R192: risky work tagged as it is planned, started strong in the trial's projects, and read against before."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        env = patch.dict(os.environ, COLONY_BOARD_HOME=self.tmp.name)
        env.start()
        self.addCleanup(env.stop)
        self.root, self.other = Path(self.tmp.name) / "proj", Path(self.tmp.name) / "other"
        for r in (self.root, self.other):
            (r / ".board").mkdir(parents=True)

    def test_an_items_risk_is_tagged_on_its_line_and_kept_out_of_its_text(self):
        road = board.roadmap(None, "# P\n\n## M1 — A\n- [ ] R1 Tax by place (risk: precision, complexity) (related: R2)\n"
                                   "- [ ] R2 Plain\n- [~] R3 Odd (risk)\n")
        got = {i: (it["text"], it["risk"], it["related"]) for i, it in board.items(road).items()}
        self.assertEqual(got, {"R1": ("Tax by place", "precision, complexity", ["R2"]), "R2": ("Plain", None, []),
                               "R3": ("Odd", "risky", [])})

    def test_only_a_project_in_the_trial_is_told_it(self):
        self.assertEqual(jobs.trial_guidance(self.root), "")
        jobs.set_trial([self.root], now=T0)
        told = jobs.trial_guidance(self.root)
        self.assertIn("`(risk: precision)`", told)
        self.assertIn("two ranges: precision, how exactly right its result must be", told)
        self.assertIn("complexity, how many parts and nuances it holds", told)
        self.assertIn("the join with another project", told)
        self.assertEqual(jobs.trial_guidance(self.other), "")
        jobs.set_trial([self.root], on=False)
        self.assertEqual(jobs.trial_guidance(self.root), "")

    def test_the_reading_weighs_tagged_items_in_the_trial_against_tagged_ones_before(self):
        jobs.set_trial([self.root], now=T0)
        road = board.roadmap(None, "# P\n\n## M1 — A\n- [x] R1 Before (risk: precision, complexity)\n"
                                   "- [x] R2 During (risk: precision)\n- [x] R3 Plain during\n"
                                   "- [?] R4 Begun before, finished since (risk: complexity)\n"
                                   "- [?] R5 During, to try (risk: precision)\n- [~] R6 Still going (risk: precision)\n")
        times = {"R1": {"state": "done", "at": T0 - 86400, "first": T0 - 3 * 86400},
                 "R2": {"state": "done", "at": T0 + 86400, "first": T0 + 3600},
                 "R3": {"state": "done", "at": T0 + 86400, "first": T0 + 3600},
                 "R4": {"state": "verify", "at": T0 + 86400, "first": T0 + 3600},   # marked late: its job came first
                 "R5": {"state": "verify", "at": T0 + 80000, "first": T0 + 3600},
                 "R6": {"state": "doing", "at": T0 + 3600, "first": T0 + 3600}}
        job = lambda iid, at, dollars, description, tier="routine": {
            "item": iid, "at": at, "dollars": dollars, "tier": tier, "description": description, "outcome": {}}
        found = [job("R1", T0 - 2 * 86400, 10, "Build it"), job("R1", T0 - 2 * 86400, 40, "Fix pass"),
                 job("R2", T0 + 7200, 30, "Build it", "step-up"), job("R3", T0 + 7200, 5, "Build it"),
                 job("R4", T0 - 3600, 20, "Fix it again"), job("R5", T0 + 4000, 10, "Build it", "step-up"),
                 job("R6", T0 + 4000, 99, "Build it", "step-up")]
        with patch.object(board, "roadmap", lambda root, text=None: road), \
                patch.object(board, "item_times", lambda root: times), \
                patch.object(jobs, "jobs", lambda root, since=None, now=None: found):
            text = jobs.trial_reading(now=T0 + 2 * 86400)
        lines = text.splitlines()
        self.assertIn("  tagged, in the trial: 2 items, $20.00 of helpers each; fixes 0%, step-up 100%", text)
        self.assertIn("    precision: 2 items, $20.00 of helpers each; fixes 0%, step-up 100%", text)
        self.assertIn("  tagged, the two weeks before: 2 items, $35.00 of helpers each; fixes 86%", text)
        self.assertIn("    precision and complexity: 1 items, $50.00 of helpers each; fixes 80%", text)
        self.assertIn("    complexity: 1 items, $20.00 of helpers each; fixes 100%", text)
        self.assertIn("  untagged, in the trial: 1 items, $5.00", text)
        self.assertIn("  untagged, the two weeks before: no items finished", lines)
        self.assertNotIn("$99", text.replace("$99.", ""))                 # R6 is not finished
        self.assertFalse(lines[lines.index(next(l for l in lines if l.startswith("  untagged, in the trial"))) + 1]
                         .startswith("    "), "untagged items are not split by range")


if __name__ == "__main__":
    unittest.main()
