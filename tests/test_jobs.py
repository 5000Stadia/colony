"""Each helper job's cost and how it turned out (R191): read from the programs' own records, the outcome the agent's
word, and an item's helper costs with lead usage shown separately."""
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

from colony import balance_chart, balance_usage, bench, board, console, hand, jobs, providers, selection, tokens, usage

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
                                    (jobs, "_share", lambda program, dollars, now, held=None: dollars / 1000),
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
        price = (300 * 4 + 3000 * 4 * 0.05 + 600 * 4 * 2 + 150 * 20) / 1e6       # Opus 5.5's reads, one-hour writes
        self.assertAlmostEqual(job["dollars"], price)
        self.assertIn("R2?", jobs.line(job))

    def test_a_brief_naming_a_finished_item_most_does_not_guess_it(self):
        # Dec 6: a helper auditing another project's records named its R-numbers; the job was put on this project's
        # finished item by the same number
        self.root.joinpath("ROADMAP.md").write_text("# Plan\n\n## M1 — First\n- [~] R1 The first part\n"
                                                    "- [ ] R2 The second part\n- [x] R5 An old part\n")
        self.claude_helper("c1b2c3d4e5f6a7b8c", [claude_line(T0, "user", "Tide Chart's R5 took 13 days; explain R5, then R2."),
                                                 reply(T0 + 5, "m1", [{"type": "text", "text": "done"}])],
                           {"agentType": "colony-routine", "description": "Audit Tide Chart", "toolUseId": "toolu_5",
                            "finished": True})
        times = {"R5": {"state": "done", "at": T0 - 86400}, "R1": {"state": "doing", "at": T0 - 600},
                 "R2": {"state": "todo", "at": T0 - 900}}
        with patch.object(board, "item_times", return_value=times):
            [job] = jobs.jobs(self.root, since=T0 - 60, now=T0 + 3600)
        self.assertEqual((job["item"], job["item_sure"]), ("R2", False), "the open item it names, not the finished one")

    def test_both_kinds_of_cache_write_are_priced_at_the_one_hour_rate(self):
        # R203: Claude Code names the five-minute and one-hour writes apart; colony keeps one write count, priced at
        # the one-hour rate its consoles and helpers write at (five-minute writes were 0.13% of a week's, Nov 30)
        both = reply(T0 + 5, "m1", [{"type": "text", "text": "done"}], usage=(0, 0, 3000, 0))
        both["message"]["usage"]["cache_creation"] = {"ephemeral_5m_input_tokens": 1000, "ephemeral_1h_input_tokens": 2000}
        self.claude_helper("a1b2c3d4e5f6a7b8d", [claude_line(T0, "user", "Build it."), both],
                           {"agentType": "colony-routine", "description": "Build it", "toolUseId": "toolu_2", "finished": True})
        [job] = jobs.jobs(self.root, since=T0 - 60, now=T0 + 3600)
        self.assertAlmostEqual(job["dollars"], 3000 * 4 * 2 / 1e6)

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
        with patch.object(tokens.time, "time", return_value=T0 + 3600):
            tokens._codex(tokens_state, rollout, {"at": 0})
        self.assertEqual(sum(sum(v) for v in tokens_state["models"].values()), 400 + 1800 + 15,
                         "the ledger of tokens counts the repeat once too")

    def test_a_job_handed_to_claude_is_read_from_its_session_and_is_no_part_of_the_agents_own(self):
        # R202: a Codex-led project's build run on Claude Code, headless in the project's folder
        session = "0b5c7d1e-1111-4222-8333-944455556666"
        folder = self.claude_home / "projects" / jobs._mangled(self.root)
        write_jsonl(folder / f"{session}.jsonl", [claude_line(T0, "user", hand.PREAMBLE + "Fix R1"),
                                                  reply(T0 + 5, "m1", [{"type": "text", "text": "done"}])])
        write_jsonl(folder / "lead.jsonl", [claude_line(T0, "user", "hello"),
                                            reply(T0 + 5, "m9", [{"type": "text", "text": "hi"}])])
        job = dict(id="h5678abcd", at=stamp(T0)[:19] + "Z", tier="routine", cwd=str(self.root), program="claude",
                   model="claude-opus-5-5", effort="high", why="x", description="Fix R1", prompt="Fix R1",
                   state="done", ended=stamp(T0 + 5)[:19] + "Z")
        hand.folder(self.root).mkdir(parents=True, exist_ok=True)
        (hand.folder(self.root) / "h5678abcd.json").write_text(json.dumps(job))
        (hand.folder(self.root) / "h5678abcd.progress.log").write_text(
            json.dumps({"type": "system", "subtype": "init", "session_id": session}) + "\n")
        [found] = jobs.jobs(self.root, since=T0 - 60, now=T0 + 3600)
        self.assertEqual((found["id"], found["program"], found["kind"]), ("h5678abcd", "claude", "handed"))
        self.assertEqual(found["tokens"]["claude-opus-5-5"], [100, 1000, 200, 50])
        self.assertEqual([f.name for f, _ in jobs._lead_files(self.root, [self.root])], ["lead.jsonl"])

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
            # read as it finished, the figure is provisional, and an item's report says so beside its own count
            self.assertIs(jobs.item_uses(self.root)["R109"]["settled"], False)
            self.assertIn("provisional until it is read again", jobs.report(self.root, "R109", now=T0 + 3800))
            self.assertIn("R109", jobs.keep_use(self.root, now=T0 + 3600 + jobs.SETTLED + 1), "read again once settled")
            self.assertEqual(jobs.keep_use(self.root, now=T0 + 3600 + jobs.SETTLED + 60), {}, "then kept")
            self.assertIs(jobs.item_uses(self.root)["R109"]["settled"], True)
            self.assertNotIn("provisional", jobs.report(self.root, "R109", now=T0 + 3600 + jobs.SETTLED + 60))
        self.assertEqual(set(jobs.item_uses(self.root)["R109"]),
                         {"lead", "helpers", "weeks", "finished", "read", "settled"})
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

    def test_a_handed_verdict_uses_its_record_without_generating_a_jobs_report(self):
        job = hand.folder(self.root) / "h12345678.json"
        job.parent.mkdir()
        job.write_text(json.dumps(dict(id=job.stem, at=board.now(), program="codex", tier="routine",
                                       description="Review R2", model="gpt-6.2-sol", effort="medium")))
        with (patch.object(jobs, "_marks", side_effect=AssertionError("read roadmap history")),
              patch.object(jobs, "_share", side_effect=AssertionError("read the usage ledger")),
              patch.object(jobs, "_codex_helper_threads", side_effect=AssertionError("read the Codex index"))):
            self.assertIn("corrected, found by review, for R2", jobs.say(
                self.root, job.stem, "corrected", by="review", note="Missed a case."))
        [word] = jobs.outcomes(self.root).values()
        self.assertEqual((word["outcome"], word["item"], word["item_sure"], word["model"]),
                         ("corrected", "R2", True, "gpt-6.2-sol"))

    def test_a_busy_outcomes_file_fails_promptly_and_can_be_retried(self):
        import fcntl
        self.claude_helper("a9f8", [claude_line(T0, "user", "Review R1")], {"description": "Review R1"})
        path = self.root / ".board" / "job-outcomes.jsonl"
        with path.open("a") as held, patch.object(jobs, "VERDICT_LOCK_WAIT", 0.025):
            fcntl.flock(held, fcntl.LOCK_EX)
            with self.assertRaisesRegex(ValueError, "outcomes file is busy"):
                jobs.say(self.root, "a9f8", "redone", now=T0 + 60)
            self.assertEqual(jobs.outcomes(self.root), {})
        jobs.say(self.root, "a9f8", "redone", now=T0 + 60)
        self.assertEqual(jobs.outcomes(self.root)["a9f8"]["outcome"], "redone")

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
        jobs.say(self.root, "a9f8", "accepted", now=now)
        [job] = jobs.jobs(self.root, since=T0 - 60, now=now)
        self.assertEqual((job["outcome"]["outcome"], job["item"], job["item_sure"]), ("accepted", "R1", False))
        self.assertIn("R1?", jobs.line(job))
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
        said = jobs.say(self.root, "a9f8", "accepted", item="None", now=now)  # side work: charged to no item
        self.assertIn("for no roadmap item", said)
        [job] = jobs.jobs(self.root, since=T0 - 60, now=now)
        self.assertEqual((job["item"], job["item_sure"]), (None, True), "not the one item in progress then")
        self.assertNotIn("1 job", jobs.report(self.root, "R1", now=now))
        jobs.say(self.root, "a9f8", "accepted", now=now)                 # said again without one: still none
        self.assertIsNone(jobs.jobs(self.root, since=T0 - 60, now=now)[0]["item"])
        with self.assertRaises(ValueError):
            jobs.say(self.root, "a9f8", "accepted", item="nothing", now=now)
        said = jobs.say(self.root, "a9f8", "accepted", item="R301", now=now)   # its line still on a branch not merged
        self.assertIn("isn't on the roadmap here yet", said)
        [job] = jobs.jobs(self.root, since=T0 - 60, now=now)
        self.assertEqual((job["item"], job["item_sure"]), ("R301", True))
        with self.assertRaises(ValueError):
            jobs.say(self.root, "a9f8", "accepted", item="the tax table", now=now)   # not an item's id at all

    def test_a_note_on_what_a_job_showed_of_its_model_is_kept_with_the_model(self):
        # R194: the agent notes what plainly showed, and colony keys it to the model; since Dec 9 it is no longer handed
        # back at session start, nor asked for there (519 written in two weeks, none seen used; gate g0510370f)
        from colony import bench
        self.claude_helper("b1f8e7d6c5b4a3f2e", [claude_line(T0, "user", "Build it"), reply(T0 + 30, "m1", [])],
                           {"agentType": "colony-routine", "description": "R1 build the tax table"})
        now = T0 + 3600
        with self.assertRaises(ValueError):
            jobs.say(self.root, "b1f8", None, note="   ", now=now)           # an empty note says nothing
        said = jobs.say(self.root, "b1f8", None, note="Missed every\n rounding case in the tax table", now=now)
        self.assertIn("outcome unsaid", said)
        self.assertIn("the note on claude-opus-5-5 is kept with it", said)
        jobs.say(self.root, "b1f8", "corrected", by="review", now=now)       # a later word keeps the note
        [w] = [w for w in jobs.outcomes(self.root).values() if w.get("note")]
        self.assertEqual((w["note"], w["model"], w["tier"], w["outcome"], w["by"]),
                         ("Missed every rounding case in the tax table", "claude-opus-5-5", "routine", "corrected", "review"))
        with patch.object(bench, "effective", lambda root: {"routine": {"model": "claude-opus-5-5", "effort": "high",
                                                                        "own": False}}):
            text = bench.plan_text(self.root)
        self.assertNotIn("--note", text)
        self.assertNotIn("Missed every rounding case", text, "not handed back at session start")

    # ------------------------------------------------------------ the agent's own share of an item

    def test_recent_lead_spend_excludes_helpers_and_calls_outside_the_window(self):
        lead, helper = [self.codex_home / name for name in ("lead.jsonl", "helper.jsonl")]
        model = dict(type="turn_context", payload=dict(model="gpt-6.2-sol"))
        write_jsonl(lead, [model, codex_count(T0 - 1, (2_000_000, 0, 0), 2_000_000),
                           codex_count(T0 + 1, (1_000_000, 0, 0), 3_000_000),
                           codex_count(T0 + 2, (1_000_000, 0, 0), 3_000_000)])
        write_jsonl(helper, [model, codex_count(T0 + 1, (8_000_000, 0, 0), 8_000_000)])
        self.thread("lead", lead, T0, "cli", self.root)
        self.thread("helper", helper, T0, "exec", self.root)
        roots = [self.root]
        self.assertEqual(jobs.recent_lead_spend(self.root, roots, "codex", T0, T0 + 5), 1)
        self.assertIsNone(jobs.recent_lead_spend(self.root, roots, "codex", T0 + 2, T0 + 5))

    def test_repricing_a_cached_codex_transcript_counts_its_only_call(self):
        rollout = self.codex_home / "lead.jsonl"
        call = codex_count(T0 + 1200, (1_000_000, 0, 0), 1_000_000)
        write_jsonl(rollout, [dict(type="turn_context", payload=dict(model="gpt-6.2-sol")), call])
        self.thread("lead", rollout, T0, "cli", self.root)
        cache = {}
        with patch.object(jobs, "PRICED", jobs.PRICED - 1):
            self.assertEqual(jobs.lead_share(self.root, "R1", T0, now=T0 + 3600, cache=cache), (0, 1))
        self.assertEqual(jobs.lead_share(self.root, "R1", T0, now=T0 + 3600, cache=cache), (0, 1))
        with rollout.open("a") as fh:
            fh.write(json.dumps(call) + "\n")
        self.assertEqual(jobs.lead_share(self.root, "R1", T0, now=T0 + 3600, cache=cache), (0, 1))

    def test_item_use_and_report_leave_unallocated_lead_usage_out_of_the_item(self):
        from colony import pool

        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        git = ["git", "-C", str(self.root), "-c", "user.name=t", "-c", "user.email=t@t"]

        def commit(mark, at):
            (self.root / "ROADMAP.md").write_text("# Plan\n\n## M1 — First\n"
                                                  f"- [{mark}] R1 The first part\n- [~] R2 The second part\n")
            subprocess.run(git + ["add", "ROADMAP.md"], check=True)
            subprocess.run(git + ["commit", "-q", "-m", "plan"], check=True,
                           env=dict(os.environ, GIT_COMMITTER_DATE=f"@{int(at)} +0000",
                                    GIT_AUTHOR_DATE=f"@{int(at)} +0000"))

        commit("~", T0)
        lead = self.claude_home / "projects" / jobs._mangled(self.root) / "session-1.jsonl"
        write_jsonl(lead, [reply(T0 + 1200, "l1", [], usage=(25_000_000, 0, 0, 0)),  # $100 during both items
                           reply(T0 + 7800, "l2", [], usage=(1_000_000, 0, 0, 0))])  # $4 after R1 finishes
        self.claude_helper("b1b2c3d4e5f6a7b8c", [claude_line(T0 + 1200, "user", "Build R1"),
                                                 reply(T0 + 1205, "m1", [], usage=(1_000_000, 0, 0, 0))],
                           {"agentType": "colony-routine", "description": "Build R1", "finished": True})
        times = {"R1": {"state": "doing", "first": T0}}
        with patch.object(board, "item_times", return_value=times), patch.object(pool, "holds", return_value=200.0):
            expected = {"lead": {}, "helpers": {"claude": 4.0}, "weeks": {"claude": 2.0}}
            self.assertEqual(jobs.item_use(self.root, ["R1"], T0 + 3600)["R1"], expected)
            times["R1"].update(state="done", at=T0 + 3600)
            commit("x", T0 + 3600)
            self.assertEqual(jobs.keep_use(self.root, T0 + 9000)["R1"], expected)
            report = jobs.report(self.root, "R1", now=T0 + 9000)
        self.assertIn("1 job, $4.00 in helper work at API prices", report)
        self.assertIn("Unallocated project lead usage over the same period: $100.00 at API prices", report)
        self.assertNotIn("Estimated lead usage linked to R1", report)

    def test_the_agents_turns_are_linked_only_to_items_its_next_commit_names(self):
        # a standing item at [~] took the work committed under other items' names while they weren't marked (Dec 7)
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        git = ["git", "-C", str(self.root), "-c", "user.name=t", "-c", "user.email=t@t"]

        def commit(subject, t, plan=None):
            if plan:
                (self.root / "ROADMAP.md").write_text(plan)
                subprocess.run(git + ["add", "ROADMAP.md"], check=True)
            subprocess.run(git + ["commit", "-q", "--allow-empty", "-m", subject], check=True,
                           env=dict(os.environ, GIT_COMMITTER_DATE=f"@{int(t)} +0000", GIT_AUTHOR_DATE=f"@{int(t)} +0000"))
        commit("plan", T0, "# Plan\n\n## M1 — First\n- [~] R1 Follow-through\n- [ ] R2 The second part\n"
                           "- [ ] R3 The third part\n")
        commit("R2, R3: the first pieces of both", T0 + 1500)
        commit("Upkeep: answered the mail", T0 + 4500)
        commit("Books' R2 done on their side", T0 + 8100)                # another project's R2: not this one's
        commit("The second part's last piece (R2)", T0 + 11700)
        lead = self.claude_home / "projects" / jobs._mangled(self.root) / "session-1.jsonl"
        write_jsonl(lead, [reply(T0 + 1200, "l1", [], usage=(1_000_000, 0, 0, 0)),          # $4: R2 and R3, named
                           reply(T0 + 4200, "l2", [], usage=(1_000_000, 0, 0, 0)),          # $4: none named
                           reply(T0 + 7800, "l3", [], usage=(1_000_000, 0, 0, 0)),          # $4: none named here
                           reply(T0 + 11400, "l4", [], usage=(1_000_000, 0, 0, 0)),         # $4: R2, named after
                           reply(T0 + 14400, "l5", [], usage=(1_000_000, 0, 0, 0))])        # $4: no commit yet
        share = {i: jobs.lead_share(self.root, i, T0 - 60, now=T0 + 15000) for i in ("R1", "R2", "R3")}
        self.assertEqual(share, {"R1": (0, 12), "R2": (6, 12), "R3": (2, 12)})
        self.assertEqual(jobs.named_in("R18, R39: the runs still owed"), {"R18", "R39"})
        self.assertEqual(jobs.named_in("Register: Bookflow's R204 part 1 started"), set())
        # a project with no repository of its own reads none of the one it sits in
        inner = self.root / "inner"
        (inner / ".board").mkdir(parents=True)
        self.assertEqual(jobs._commits(inner, {}), [])

    def test_a_second_look_reuses_roadmap_versions_and_named_commits(self):
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        git = ["git", "-C", str(self.root), "-c", "user.name=t", "-c", "user.email=t@t"]
        subprocess.run(git + ["add", "ROADMAP.md"], check=True)
        subprocess.run(git + ["commit", "-q", "-m", "R1: the plan"], check=True)
        times = {"R1": {"state": "doing", "first": T0 - 3600}}
        with patch.object(board, "item_times", return_value=times), patch.object(board, "git", wraps=board.git) as git:
            jobs.report(self.root, "R1", now=T0)
            self.assertTrue(any("--first-parent" in c.args for c in git.call_args_list))
            git.reset_mock()
            with patch.object(jobs, "_working_then", side_effect=AssertionError("read a version again")):
                self.assertIn("No helper jobs", jobs.report(self.root, "R1", now=T0))
            self.assertFalse(any("--first-parent" in c.args for c in git.call_args_list))

    def test_the_next_commit_gets_the_agents_cost_even_if_a_descendant_has_an_earlier_date(self):
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        git = ["git", "-C", str(self.root), "-c", "user.name=t", "-c", "user.email=t@t"]
        subprocess.run(git + ["add", "ROADMAP.md"], check=True)
        b = int(T0) // jobs.BUCKET * jobs.BUCKET + jobs.BUCKET
        for subject, t in (("R2: the second part", b + 25), ("Upkeep", b - 25)):
            subprocess.run(git + ["commit", "-q", "--allow-empty", "-m", subject], check=True,
                           env=dict(os.environ, GIT_COMMITTER_DATE=f"@{t} +0000", GIT_AUTHOR_DATE=f"@{t} +0000"))
        transcript = self.claude_home / "projects" / jobs._mangled(self.root) / "session-1.jsonl"
        write_jsonl(transcript, [reply(b + 5, "l1", [], usage=(1_000_000, 0, 0, 0))])
        head = subprocess.check_output(git + ["rev-parse", "HEAD"], text=True).strip()
        old_cache = {"commits_named": {"head": head, "rows": [[b + 25, ["R2"]], [b - 25, []]]}}
        for cache in ({}, old_cache):
            with self.subTest(cached="commits_named" in cache):
                self.assertEqual(jobs.lead_share(self.root, "R2", T0, now=b + 60, cache=cache)[0], 4)
                self.assertEqual(jobs.lead_share(self.root, "R1", T0, now=b + 60, cache=cache)[0], 0)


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
    base = {"model": "claude-sonnet-5-5", "effort": "xhigh"}
    boost = {"model": "claude-opus-5-5", "effort": "high"}

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        env = patch.dict(os.environ, COLONY_BOARD_HOME=self.tmp.name)
        env.start()
        self.addCleanup(env.stop)
        self.root = Path(self.tmp.name) / "proj"
        (self.root / ".board").mkdir(parents=True)

    def note_start(self):
        payload = {"cwd": str(self.root), "tool_use_id": "toolu_9",
                   "tool_input": {"subagent_type": "colony-routine", "prompt": "Build it", "description": "Build it"}}
        placement = {"why": "its own program", "zones": {"claude": 1, "codex": 2},
                     "passed": {"codex": "its week is over Throttle's line"}}
        with patch.object(board, "root_of", lambda cwd=".": self.root), \
                patch.object(providers, "of", lambda root: providers.PROVIDERS["claude"]), \
                patch("colony.pool.choose", return_value=dict(placement, program="claude", **self.boost)):
            out = io.StringIO()
            hand.hook(io.StringIO(json.dumps(payload)), out)
        self.assertEqual(out.getvalue(), "", "it starts as usual")
        note = board.read(self.root, "job-starts.jsonl")[-1]
        self.assertEqual((note["use"], note["tier"]), ("toolu_9", "routine"))
        self.assertEqual({k: note[k] for k in placement}, placement)
        return note

    def test_an_old_console_record_falls_back_to_the_current_pair(self):
        console._started(console.session_name(self.root), "legacy", "claude")
        with patch.object(selection, "helper", return_value=self.boost):
            note = self.note_start()
        self.assertEqual(selection.pair(note), self.boost)
        self.assertNotIn("pick", note)
        self.assertNotIn("kept", note)

    def test_a_helper_start_uses_the_loaded_pair_until_the_console_restarts(self):
        with patch.object(console, "COMMAND", None), patch.object(console, "running", return_value=False), \
                patch.object(providers, "installed", return_value=True), \
                patch.object(providers, "of", return_value=providers.get("claude")), \
                patch.object(console, "command", return_value="claude"), patch.object(console, "contained", return_value="claude"), \
                patch.object(console, "catch_up"), patch.object(console.subprocess, "run") as tmux, \
                patch.object(selection, "main", return_value=self.base), \
                patch.object(selection, "helper", return_value=self.base) as pick:
            name = console.ensure(self.root)
            record = json.loads(console._started_path().read_text())[name]
            expected = {tier: self.base for tier in bench.TIERS}
            self.assertEqual(record["helpers"], expected)
            args = next(call.args[0] for call in tmux.call_args_list if "new-session" in call.args[0])
            self.assertIn(f"{console.HELPER_PAIRS_ENV}={json.dumps(expected)}", args)
            definition = self.root / ".claude" / "agents" / "colony-routine.md"
            self.assertIn(f"model: {self.base['model']}", definition.read_text())
            pick.return_value = self.boost
            bench.write_helpers(self.root)
            self.assertIn(f"model: {self.boost['model']}", definition.read_text())
            before = self.note_start()
            console.ensure(self.root, name)
            after = self.note_start()
        self.assertEqual(selection.pair(before), self.base)
        self.assertEqual(before["pick"], self.boost)
        self.assertEqual(before["kept"], "takes hold at the console's next reload")
        self.assertEqual(selection.pair(after), self.boost)
        self.assertNotIn("pick", after)
        self.assertNotIn("kept", after)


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


def record(second, kind, **fields):
    return dict(type=kind, timestamp=stamp(second), **fields)


def event(second, kind, **fields):
    return record(second, "event_msg", payload=dict(type=kind, **fields))


def count(second, total, fresh, cached, output):
    return event(second, "token_count", info={
        "total_token_usage": {"total_tokens": total},
        "last_token_usage": {"input_tokens": fresh + cached, "cached_input_tokens": cached, "output_tokens": output},
    })


def context(second, model, effort):
    return record(second, "turn_context", payload=dict(model=model, effort=effort))


def turn(start, ident, total):
    return [event(start, "task_started", turn_id=ident), context(start, "gpt-6.2-sol", "high"),
            count(start + 1, total, 30, 10, 5), event(start + 2, "task_complete", turn_id=ident)]


def write(path, entries):
    write_jsonl(path, entries)
    os.utime(path, (0, max(jobs._ts(entry["timestamp"]) for entry in entries)))
    return path


class MeteredTurnsTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def test_codex_deduplicates_across_turn_boundaries_and_omits_the_active_turn(self):
        path = write(self.root / "codex.jsonl", turn(10, "first", 45) + [
            event(15, "task_started", turn_id="empty"), context(15, "gpt-6.2-sol", "high"),
            count(16, 45, 30, 10, 0), event(17, "task_complete", turn_id="empty"),
            event(20, "task_started", turn_id="second"), context(20, "gpt-6.2-sol", "max"),
            count(21, 90, 30, 10, 5), count(22, 90, 30, 10, 99),
            context(23, "gpt-6.2-astra", "high"), count(24, 144, 30, 10, 14),
            event(25, "turn_aborted", turn_id="second"),
            event(30, "task_started", turn_id="active"), context(30, "gpt-6.2-sol", "high"), count(31, 189, 30, 10, 5),
        ])
        self.assertEqual(list(providers.get("codex").metered_turns(path)), [
            (25, "second", {("gpt-6.2-sol", "max"): [30, 10, 0, 5], ("gpt-6.2-astra", "high"): [30, 10, 0, 14]}),
            (12, "first", {("gpt-6.2-sol", "high"): [30, 10, 0, 5]}),
        ])

    def test_claude_groups_replies_and_tool_results_with_the_triggering_prompt(self):
        def reply(second, mid, stop, effort=None):
            return record(second, "assistant", perTurnEffort=effort, message={
                "id": mid, "model": "claude-opus-5-5", "stop_reason": stop,
                "usage": dict(input_tokens=12, cache_read_input_tokens=15, cache_creation_input_tokens=7, output_tokens=10),
            })
        path = write(self.root / "claude.jsonl", [
            record(5, "user", message={"content": "first"}), reply(7, "a", "tool_use", "high"),
            reply(8, "a", "tool_use", "high"),
            record(9, "user", message={"content": [{"type": "tool_result"}]}),
            reply(10, "b", "end_turn", "high"), reply(11, "b", "end_turn", "high"),
            record(12, "user", message={"content": "second"}), reply(13, "c", None),
            record(14, "system", subtype="turn_duration"),
            record(15, "user", message={"content": "still at work"}), reply(16, "d", "tool_use"),
        ])
        self.assertEqual(list(providers.get("claude").metered_turns(path, "medium")), [
            (14, "c", {("claude-opus-5-5", "medium"): [12, 15, 7, 10]}),
            (11, "b", {("claude-opus-5-5", "high"): [24, 30, 14, 20]}),
        ])

    def test_codex_helpers_read_from_the_thread_store_as_its_query_returns_them(self):
        home, work = self.root / "codex-home", self.root / "work"
        home.mkdir(); work.mkdir()
        rollout = self.root / "helper.jsonl"
        rollout.write_text("")
        with sqlite3.connect(home / "state_5.sqlite") as db:
            db.execute("CREATE TABLE threads (id TEXT, rollout_path TEXT, cwd TEXT, agent_role TEXT, agent_nickname TEXT, "
                       "agent_path TEXT, model TEXT, reasoning_effort TEXT, source TEXT, created_at INTEGER)")
            db.execute("INSERT INTO threads VALUES ('t1', ?, ?, 'colony-rote', 'Ada', 'a/b/task', 'gpt-x', 'low', "
                       "'{\"subagent\":{\"thread_spawn\":{}}}', 100)", (str(rollout), str(work)))
        db.close()
        with patch.dict(os.environ, COLONY_BOARD_HOME=str(self.root / "board-home")), \
                patch.object(jobs, "_codex_homes", return_value=[home]), \
                patch.object(jobs, "_lead_files", return_value=[]), patch.object(jobs, "_claude_folders", return_value=[]), \
                patch.object(jobs, "_handed_records", return_value=[]), \
                patch.object(hand, "tiers", return_value={"colony-rote": "rote"}):
            sources = list(balance_usage._sources([work], [work]))
        self.assertEqual(sources, [balance_usage.Source(work, rollout, "codex", "rote", "low", "gpt-x")])

    def test_sample_takes_the_latest_100_across_tiers_without_recounting_copied_turns(self):
        sources = []
        for offset, role in enumerate(("main", "routine", "rote")):
            history = [e for n in range(45) for e in turn(10 + 9 * n + 3 * offset, f"{offset}-{n}", (n + 1) * 45)]
            path = write(self.root / (role + ".jsonl"), history)
            sources.append(balance_usage.Source(self.root, path, "codex", role))
        duplicate = write(self.root / "copied.jsonl", history[-4:])
        sources.append(balance_usage.Source(self.root, duplicate, "codex", "rote"))
        sample = balance_usage.recent(sources)
        self.assertEqual([at for _, at, _ in sample], list(range(414, 114, -3)))
        self.assertEqual({source.role for source, _, _ in sample}, {"main", "routine", "rote"})

    def test_each_provider_gets_its_own_turn_window_even_if_the_combined_sample_is_all_codex(self):
        codex = [entry for n in range(104) for entry in turn(1000 + 3 * n, f"codex-{n}", (n + 1) * 45)]
        claude = []
        for n in range(102):
            claude += [claude_line(10 + 3 * n, "user", "Review this"),
                       reply(11 + 3 * n, f"m{n}", [], model="claude-opus-5-5"),
                       record(12 + 3 * n, "system", subtype="turn_duration")]
        sources = [balance_usage.Source(self.root, write(self.root / (program + ".jsonl"), lines), program, "main")
                   for program, lines in (("codex", codex), ("claude", claude))]

        def targets(reg, root, state, by_role, sample, local):
            return {(s.root, s.program, s.role): [None] * 7 for s, _, _ in sample}

        with patch.object(board, "projects", return_value=[self.root]), \
                patch.object(board, "project_settings", return_value=({}, {})), \
                patch.object(balance_usage, "_sources", return_value=sources), \
                patch.object(balance_usage, "_targets", side_effect=targets), \
                patch("colony.bench.standings", return_value=[]), patch.object(selection, "read", return_value={}), \
                patch.object(selection, "pools", return_value={}), patch.object(tokens, "price", return_value=1.0):
            combined = balance_usage.preview({})["default"]
            codex_only = balance_usage.preview({}, program="codex")["default"]
            claude_only = balance_usage.preview({}, self.root, "claude")["own"]
        self.assertEqual(combined, codex_only)
        self.assertEqual(combined["turns"], 100)
        self.assertEqual(claude_only["turns"], 100)
        self.assertEqual(claude_only["span"], (18, 315))
        self.assertEqual({seat[1] for seat in claude_only["use"]}, {"claude"})


class ForecastTest(unittest.TestCase):
    def test_comparison_uses_one_sample_and_adjusts_for_effort_and_for_missing_benchmarks(self):
        root = Path("project")
        sources = [balance_usage.Source(root, root / role, "codex", role)
                   for role in ("main", "routine", "rote", "other")]
        sample = [(source, 8 - i, {pair: [1_000_000, 0, 0, 0]})
                  for i, (source, pair) in enumerate(zip(sources, (("one", "medium"), ("one", None), ("unpriced", None), ("two", None))))]
        targets = {(root, "codex", source.role): [None] * 7 for source in sources}
        targets[root, "codex", "main"] = [("one", "high"), ("one", "high"), ("one", "medium"),
                                         ("one", "medium"), ("one", "low"), ("one", "low"), ("one", "low")]
        targets[root, "codex", "routine"][0] = ("two", "high")
        costs = {("codex", "one", "low"): 1, ("codex", "one", "medium"): 2, ("codex", "one", "high"): 4}
        with patch("colony.bench.token_price", side_effect={"one": (2, 10), "two": (8, 40)}.get), \
                patch("colony.bench.cache_read", lambda m: None), patch.object(tokens, "_PRICES", {}):
            result = balance_usage.compare(sample, targets, costs)
        self.assertEqual((result["turns"], result["priced"], result["actual"]), (4, 3, 12))
        self.assertEqual(result["span"], (5, 8))
        self.assertEqual(sum(result["use"].values()), 4)
        self.assertAlmostEqual(result["options"][0][1], 100 * 8 / 12)
        self.assertEqual(result["options"][0][::2], (20, 1))
        self.assertEqual(result["options"][3], (12, 0.0, 0))
        self.assertAlmostEqual(result["options"][6][1], -100 / 12)
        with patch("colony.bench.name", side_effect=lambda model: model):
            html = balance_chart.workload({"default": result})
        self.assertIn("3 of 4 turns priced", html)
        self.assertIn("+66.7%", html)
        self.assertIn("-8.3%", html)
        self.assertIn("Other helper", html)

    def test_project_scope_holds_other_programs_and_pins_and_uses_accepted_until_approval(self):
        root = Path("project")
        sample = [(balance_usage.Source(root, root / program, program, role), 1, {})
                  for program, role in (("codex", "main"), ("codex", "rote"), ("claude", "routine"))]
        state = selection.empty()
        local = selection.key("codex", "main", root)
        state["accepted"][local] = dict(model="local", effort="low")
        state["accepted"]["claude:routine"] = dict(model="elsewhere", effort="medium")
        state["blocked"][local] = [dict(model="excluded", effort="low")]
        reg = {"settings": {"model_adoption": "ask"}}
        unapproved = dict(model="pending", effort="high")
        with patch.object(selection, "pin_of", side_effect=lambda root, role, family: {"model": "pin"} if role == "rote" else None), \
             patch.object(providers, "of", return_value=providers.get("codex")), \
             patch.object(selection, "recommended", return_value=unapproved) as recommend:
            own = balance_usage._targets(reg, root, state, {}, sample, True)
            self.assertTrue(all(c.args[-1] == state["blocked"][local] for c in recommend.call_args_list))
            default = balance_usage._targets(reg, root, state, {}, sample, False)
        self.assertEqual(own[root, "codex", "main"], [("local", "low")] * 7)
        self.assertEqual(own[root, "claude", "routine"], [None] * 7)
        self.assertEqual(default[root, "claude", "routine"], [("elsewhere", "medium")] * 7)
        self.assertEqual(default[root, "codex", "rote"], [None] * 7)


if __name__ == "__main__":
    unittest.main()
