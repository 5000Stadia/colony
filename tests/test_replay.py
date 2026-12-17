"""The replay bench's own rules (R300): what a moment keeps of a record and a conversation, what the seal lets out, and
the takes: each turn's files kept as they stood, kept near what went wrong, and set back from."""
import contextlib
import hashlib
import io
import json
import os
import subprocess
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from colony import replay


def at(text):
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


class CutTest(unittest.TestCase):
    def test_a_record_keeps_only_rows_dated_before_the_moment(self):
        rows = [{"at": "2026-12-05T20:18:07Z", "n": 1},
                {"n": 2},                                           # undated: goes with the row before it
                {"at": "2026-12-05T20:18:09Z", "n": 3},
                {"n": 4},
                {"t": 1796500000.0, "n": 5},                        # epoch seconds, long before
                {"at": "2026-12-05T20:18:08.700Z", "n": 6}]
        text = "".join(json.dumps(r) + "\n" for r in rows)
        kept, n, dropped, dated = replay.cut_jsonl(text, at("2026-12-05T20:18:08.712Z"))
        self.assertEqual([json.loads(line)["n"] for line in kept.splitlines()], [1, 2, 5, 6])
        self.assertEqual((n, dropped, dated), (4, 2, 4))

    def test_times_read_in_the_forms_the_board_writes(self):
        self.assertEqual(replay.when("2026-12-05T20:18:09Z"), at("2026-12-05T20:18:09Z"))
        self.assertEqual(replay.when(1796500000123), replay.when(1796500000.123))
        self.assertIsNone(replay.when("soon"))
        self.assertEqual(replay.when(at("2026-12-05T20:18:09Z")), at("2026-12-05T20:18:09Z"))
        self.assertIsNone(replay.row_time({"text": "no date"}))


class TurnTest(unittest.TestCase):
    def rows(self):
        return [{"type": "user", "message": {"content": "first"}, "timestamp": "2026-12-05T20:00:00Z", "uuid": "a"},
                {"type": "assistant", "message": {"content": [{"type": "text", "text": "ok"}]},
                 "timestamp": "2026-12-05T20:00:05Z"},
                {"type": "user", "message": {"content": [{"type": "tool_result", "content": "x"}]},
                 "timestamp": "2026-12-05T20:00:06Z"},
                {"type": "file-history-snapshot", "messageId": "b"},
                {"type": "user", "message": {"content": "the prompt"}, "timestamp": "2026-12-05T20:18:08.712Z",
                 "uuid": "b"},
                {"type": "user", "isMeta": True, "message": {"content": "meta"}, "timestamp": "2026-12-05T20:18:09Z"},
                {"type": "assistant", "message": {"content": [{"type": "text", "text": "reply"}]},
                 "timestamp": "2026-12-05T20:19:00Z"},
                {"type": "file-history-snapshot", "messageId": "c"},
                {"type": "user", "message": {"content": "the correction"}, "timestamp": "2026-12-05T20:21:21Z",
                 "uuid": "c"}]

    def test_the_cut_falls_before_the_prompt_and_its_snapshot_and_the_turn_ends_at_the_next_prompt(self):
        lines = [json.dumps(r) + "\n" for r in self.rows()]
        cut, end, prompt = replay.find_turn(lines, at("2026-12-05T20:18:08.712Z"))
        self.assertEqual((cut, end), (3, 7))
        self.assertEqual(replay.prompt_of(prompt), "the prompt")
        self.assertIsNone(replay.find_turn(lines, at("2026-12-05T20:10:00Z")))

    def test_a_tool_result_or_a_meta_row_is_no_prompt(self):
        rows = self.rows()
        self.assertIsNone(replay.prompt_of(rows[2]))
        self.assertIsNone(replay.prompt_of(rows[5]))


class SealTest(unittest.TestCase):
    def test_only_a_tunnel_to_the_models_host_passes(self):
        hosts = replay.MODEL_HOSTS["claude"]
        self.assertTrue(replay.allowed("CONNECT api.anthropic.com:443 HTTP/1.1", hosts)[2])
        for head in ("CONNECT example.com:443 HTTP/1.1", "CONNECT api.anthropic.com:80 HTTP/1.1",
                     "GET http://api.anthropic.com/ HTTP/1.1", "CONNECT statsig.anthropic.com:443 HTTP/1.1",
                     "garbage"):
            self.assertFalse(replay.allowed(head, hosts)[2], head)

    def test_the_tools_that_reach_out_through_the_models_host_are_refused(self):
        for tool in ("WebSearch", "WebFetch", "PushNotification", "RemoteTrigger"):
            self.assertIn(tool, replay.OUTSIDE_TOOLS)
        cmd = replay.claude_command({"session": "s", "facts": {"model": "m", "effort": "xhigh",
                                                               "permission_mode": "bypassPermissions",
                                                               "environment": {}}})
        self.assertIn("--strict-mcp-config", cmd)
        self.assertNotIn("--remote-control", cmd)
        self.assertNotIn("--max-budget-usd", cmd, "a budget is told to the model at every step")
        self.assertEqual(cmd[cmd.index("--model") + 1], "m")

    def test_the_sandbox_starts_with_an_empty_network_and_hides_every_home(self):
        args = replay.sandbox_args(replay.Path("/r"), {"project": "/home/k/p"})
        self.assertIn("--unshare-all", args)
        self.assertNotIn("--share-net", args)
        self.assertEqual(args[args.index("--tmpfs", args.index("/var")) + 1], "/home")
        env = replay.sandbox_env({"at": "2026-12-05T20:18:08.712Z"})
        self.assertTrue(env["PATH"].startswith(replay.CTL + "/bin:"))
        self.assertEqual(env["ENABLE_CLAUDEAI_MCP_SERVERS"], "false")
        self.assertEqual(env["COLONY_MOMENTS"], "off", "the colony under test takes no takes of the copy")
        self.assertEqual(float(env["REPLAY_CLOCK_AT"]), at("2026-12-05T20:18:08.712Z").timestamp())

    def test_the_paths_a_turn_named_follow_its_cd_and_reset_outside_the_project(self):
        def call(**inp):
            return {"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "X", "input": inp}]}}
        rows = [call(command='cd "/p/Other One" && grep -n "R1\\|R2" ROADMAP.md; tail roadmap/R14.md'),
                call(command="grep -n x ROADMAP.md | cut -c1-9; sed -n 1,9p notes/a.md"),
                call(file_path="/p/Proj/b.md")]
        self.assertEqual(replay.turn_paths(rows, "/p/Proj"),
                         ["/p/Other One/ROADMAP.md", "/p/Other One/roadmap/R14.md", "/p/Proj/ROADMAP.md",
                          "/p/Proj/notes/a.md", "/p/Proj/b.md"])

    def test_keys_are_left_out_by_name_and_blanked_in_text(self):
        for name in (".env", ".env.local", "google-calendar.key", "credentials.json", "id_ed25519", "token.json"):
            self.assertTrue(replay.KEY_FILES.match(name) and not replay.KEY_FILES_KEPT.search(name), name)
        for name in (".env.example", "credentials.py", "keys.md", "monkey.txt", "README.md"):
            self.assertFalse(replay.KEY_FILES.match(name) and not replay.KEY_FILES_KEPT.search(name), name)
        with tempfile.TemporaryDirectory() as d:
            snap = replay.Snapshot(d, at("2026-12-05T20:18:08Z"))
            (snap.fs / "p" / "secrets").mkdir(parents=True)
            (snap.fs / "p" / "secrets" / "a.txt").write_text("x")
            (snap.fs / "p" / ".env").write_text("TOKEN=abc")
            fake = "GOCSPX-" + "a" * 20
            (snap.fs / "p" / "log.jsonl").write_text(
                '{"client_secret": "%s", "refresh_token": "%s", "note": "client_secret is a field"}' % (fake, "r" * 30))
            snap.close()
            self.assertEqual(sorted(os.listdir(snap.fs / "p")), ["log.jsonl"])
            text = (snap.fs / "p" / "log.jsonl").read_text()
            self.assertNotIn(fake, text)
            self.assertNotIn("r" * 30, text)
            self.assertIn('"refresh_token": "[a key', text)
            self.assertIn("client_secret is a field", text)

    def test_a_left_out_file_is_named_exactly_in_the_sparse_checkout(self):
        self.assertEqual(replay.sparse_pattern("data/a*b[1].csv"), "!/data/a\\*b\\[1\\].csv")
        tree = {"notes.md": ("100644", "b1", 10), "big.bin": ("100644", "b2", 10 << 20),
                "c.csv": ("100644", "b3", 150), "d.csv": ("100644", "b4", 100)}
        self.assertEqual(sorted(replay.left_out_files(tree, 5 << 20, 200)), ["big.bin", "c.csv"])


def sh(cwd, *args):
    return subprocess.run(args, cwd=cwd, check=True, capture_output=True, text=True,
                          env={k: v for k, v in os.environ.items() if not k.startswith("GIT_")}).stdout


def commit(cwd, message="c"):
    sh(cwd, "git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", message)


def write(path, text, at=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    if at:
        os.utime(path, (at, at))


def fingerprint(top):
    """Every file under top (its .git too): content and date."""
    out = {}
    for dirpath, _, filenames in os.walk(top):
        for f in filenames:
            p = os.path.join(dirpath, f)
            if not os.path.islink(p):
                out[p] = (hashlib.sha1(Path(p).read_bytes()).hexdigest(), os.lstat(p).st_mtime_ns)
    return out


class TakeTest(unittest.TestCase):
    """A take holds the folder as the agent sees it: what git sees, its private files and board state included."""

    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root, self.colony, self.store = self.tmp / "proj", self.tmp / "colony", self.tmp / "store"
        for top in (self.root, self.colony):
            top.mkdir()
            sh(top, "git", "init", "-q", "-b", "main")
        write(self.colony / "colony" / "board.py", "x = 1\n")
        sh(self.colony, "git", "add", "-A")
        commit(self.colony)
        write(self.colony / "colony" / "board.py", "x = 2\n")             # colony's uncommitted work counts too
        r = self.root
        write(r / ".gitignore", "build/\n.board/\nold.txt\n")
        write(r / "a.txt", "committed\n")
        write(r / "gone.txt", "deleted later\n")
        write(r / "old.txt", "tracked, then ignored\n")
        sh(r, "git", "add", "-f", ".gitignore", "a.txt", "gone.txt", "old.txt")
        commit(r)
        self.head = sh(r, "git", "rev-parse", "HEAD").strip()
        with open(r / ".git" / "info" / "exclude", "a") as h:
            h.write("/ROADMAP.md\n")                                     # private: kept out of git by the project
        write(r / "a.txt", "changed, not committed\n")
        (r / "gone.txt").unlink()
        write(r / "ROADMAP.md", "the private plan\n")
        write(r / "build" / "out.o", "built\n")
        write(r / ".board" / "settings.json", "{}\n")
        write(r / ".board" / "worknotes" / "R1.md", "notes\n")
        write(r / ".board" / "notes.jsonl", '{"at": "2026-12-05T20:00:00Z"}\n')
        write(r / ".board" / "hands" / "h1.log", "a helper's log\n")
        write(r / ".board" / "jobs-cache.json", "{}\n")
        write(r / ".env", "TOKEN=abc\n")
        write(r / "secrets" / "a.key", "k\n")
        (r / "nest").mkdir()
        sh(r / "nest", "git", "init", "-q")                              # a repository of its own, no commit yet
        write(r / "big.bin", "x" * 4096)
        self.enterContext(patch.object(replay, "TAKE_FILE_MOST", 1024))

    def take(self, **kw):
        return replay.take(self.root, self.store, colony=self.colony, **kw)

    def held(self, row, side="project"):
        repo = replay.store_of(self.root, self.store)
        return set(replay.zsplit(replay.sgit(repo, "ls-tree", "-r", "-z", "--name-only", f"refs/takes/{row['ref']}:{side}")))

    def test_a_take_holds_what_the_agent_sees_and_leaves_the_folders_git_alone(self):
        before = fingerprint(self.root / ".git")
        row = self.take(session="s1", event="UserPromptSubmit")
        self.assertEqual(fingerprint(self.root / ".git"), before, "the folder's own git is never written")
        self.assertEqual(self.held(row), {".gitignore", "a.txt", "old.txt", "ROADMAP.md", ".board/settings.json",
                                          ".board/worknotes/R1.md"})
        self.assertEqual({(x["path"], x["why"]) for x in row["left"]},
                         {(".env", "a key, by its name"), ("nest/", "a repository of its own"),
                          ("big.bin", "larger than a take keeps, not tracked")})
        self.assertEqual((row["head"], row["branch"], row["session"]), (self.head, "main", "s1"))
        self.assertEqual(self.held(row, "colony"), {"colony/board.py"})
        repo = replay.store_of(self.root, self.store)
        self.assertEqual(replay.sgit(repo, "cat-file", "-p", f"refs/takes/{row['ref']}:colony/colony/board.py"),
                         b"x = 2\n")
        self.assertFalse(str(repo).startswith(str(self.root)))
        again = self.take()
        self.assertEqual(again["tree"], row["tree"], "nothing changed, the same tree")
        self.assertEqual(len(replay.records(repo / "takes.jsonl")), 2)

    def test_one_take_of_a_folder_at_a_time_and_never_a_store_inside_it(self):
        self.take()
        with replay.store_lock(replay.store_of(self.root, self.store), wait=False) as held:
            self.assertTrue(held)
            self.assertIsNone(self.take(), "busy: skipped")
        with self.assertRaises(SystemExit):
            replay.take(self.root, self.root / "store", colony=self.colony)

    def test_the_turns_own_take_is_the_one_set_back(self):
        rows = [{"ref": "a", "t": 100.0}, {"ref": "b", "t": 1000.8}, {"ref": "c", "t": 1050.0}]
        self.assertEqual(replay.take_for(rows, 1000.0)["ref"], "b", "the hook's take, just after its prompt")
        self.assertIsNone(replay.take_for(rows, 1000.0, until=1000.5), "the next prompt came first")
        self.assertIsNone(replay.take_for(rows, 2000.0), "the take before is the turn before's")

    def test_a_moment_sets_the_projects_files_back_from_its_turns_take(self):
        r = self.root
        at = time.time() - 600
        for path in [p for p in r.rglob("*") if p.is_file() and ".git" not in p.parts]:
            os.utime(path, (at - 60, at - 60))
        os.utime(r / ".git" / "info" / "exclude", (at - 60, at - 60))
        row = self.take(at=at + 1)
        # after the turn: everything moves on
        write(r / "a.txt", "changed again after\n")
        write(r / "gone.txt", "made again after\n")
        write(r / "ROADMAP.md", "the plan, rewritten after\n")
        write(r / ".board" / "settings.json", '{"later": true}\n')
        with open(r / ".board" / "notes.jsonl", "a") as h:
            h.write(json.dumps({"at": replay.iso(datetime.now(timezone.utc))}) + "\n")
        out = self.tmp / "moment"
        out.mkdir()
        snap = replay.Snapshot(out, datetime.fromtimestamp(at, timezone.utc))
        info = replay.snapshot_project(snap, r, snap.at, target=True, colony_program=False,
                                       took=(replay.store_of(r, self.store), row))
        snap.close()
        copy = snap.dest(r)
        self.assertIn("take", info["files_from"])
        self.assertEqual((info["commit"], info["commit_from"]), (self.head, "its turn's take"))
        repo = replay.store_of(r, self.store)
        for rel, (mode, b, size) in replay.tree_sizes(repo, row["tree"]).items():
            self.assertEqual(replay.file_sha(copy / rel), b, rel)
        self.assertFalse((copy / "gone.txt").exists(), "deleted in the working tree then")
        self.assertEqual((copy / "ROADMAP.md").read_text(), "the private plan\n")
        self.assertEqual(len((copy / ".board" / "notes.jsonl").read_text().splitlines()), 1, "a record, cut by time")
        self.assertEqual(sh(copy, "git", "status", "--porcelain", "--", "a.txt", "gone.txt").split(),
                         ["M", "a.txt", "D", "gone.txt"], "its git shows the work as it stood")
        self.assertEqual(sh(copy, "git", "status", "--porcelain", "--", "ROADMAP.md"), "",
                         "the project's local excludes come too: its private plan is no new file to the copy's git")
        self.assertFalse(any(os.lstat(os.path.join(d, f)).st_mtime > at for d, _, fs in os.walk(copy) for f in fs
                             if ".git" not in d), "nothing in the copy dated after the moment")


class KeepTest(unittest.TestCase):
    """The retention pass keeps the take of the turn before each thing that went wrong, and drops the rest after 14
    days."""

    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root, self.store = self.tmp / "proj", self.tmp / "store"
        (self.root / ".board").mkdir(parents=True)
        sh(self.root, "git", "init", "-q")
        self.now = time.time()
        day = 86400
        self.t = {name: self.now - days * day for name, days in
                  (("dropped", 16), ("hand", 20), ("correction", 19), ("job", 18), ("dev", 17), ("recent", 1))}
        for name in sorted(self.t, key=self.t.get):
            write(self.root / "f.txt", name)
            replay.take(self.root, self.store, colony=self.root, at=self.t[name])
        b = self.root / ".board"
        iso = lambda t: replay.iso(datetime.fromtimestamp(t, timezone.utc))
        write(b / "corrections.jsonl", json.dumps({"at": iso(self.now), "found": [
            {"at": iso(self.t["correction"] + 300), "root": str(self.root)},
            {"at": iso(self.t["dropped"] + 300), "root": "/another/project"}]}) + "\n")
        write(b / "job-outcomes.jsonl", "".join(json.dumps(x) + "\n" for x in (
            {"job": "j1", "outcome": "corrected", "at": iso(self.now), "began": self.t["dropped"] + 5},
            {"job": "j1", "outcome": "accepted", "at": iso(self.now)},          # said again: accepted after all
            {"job": "j2", "outcome": "redone", "at": iso(self.now), "began": self.t["job"] + 5})))
        write(b / "mail.jsonl", "".join(json.dumps(x) + "\n" for x in (
            {"type": "message", "id": "m1", "dev": True, "at": iso(self.t["dev"] + 2), "source_root": str(self.root)},
            {"type": "message", "id": "m2", "dev": True, "at": iso(self.t["dropped"] + 2),
             "source_root": "/another/project"})))
        self.repo = replay.store_of(self.root, self.store)
        with contextlib.redirect_stdout(io.StringIO()):
            replay.main(["keep", str(self.root), "--at", iso(self.t["hand"] - 0.5), "--store", str(self.store)])

    def test_the_turn_before_each_trigger_is_kept_and_the_rest_dropped_after_14_days(self):
        stay, gone = replay.retain(self.repo, self.now)
        by_time = {r["t"]: r for r in stay}
        named = {name: by_time.get(round(t, 3)) for name, t in self.t.items()}
        self.assertEqual([r["t"] for r in gone], [round(self.t["dropped"], 3)])
        self.assertEqual(named["correction"]["kept"], ["a correction the weekly read found"])
        self.assertEqual(named["job"]["kept"], ["helper job j2 redone"])
        self.assertEqual(named["dev"]["kept"], ["dev report m1"])
        self.assertEqual(named["hand"]["kept"], ["marked by hand"])
        self.assertNotIn("kept", named["recent"], "recent: still there, unkept")
        refs = replay.sgit(self.repo, "for-each-ref", "--format=%(refname)", "refs/takes/").decode().split()
        self.assertEqual(len(refs), 5)
        self.assertNotIn(f"refs/takes/{gone[0]['ref']}", refs)
        self.assertEqual(len(replay.records(self.repo / "takes.jsonl")), 5)

    def test_the_weekly_read_and_a_jobs_outcome_record_when_it_went_wrong(self):
        from colony import corrections, jobs
        self.enterContext(patch.dict(os.environ, COLONY_BOARD_HOME=str(self.tmp / "home")))
        case = {"id": "x1", "at": "2026-12-01T10:00:00Z", "seat": self.root.name, "ref": "n1"}
        reading = {"kinds": [{"kind": "k", "cause": "judgment", "text": "t", "cases": [case]}], "checked": [],
                   "reviews": []}
        with patch.object(corrections, "model_read", return_value=(reading, {"cost": 0}, True)), \
                patch.object(corrections, "apply"), patch.object(corrections, "evidence", return_value=[case]):
            corrections.tick(self.root, self.root, [self.root], self.now)
        with patch.object(jobs, "find", return_value={"id": "j9", "at": self.t["recent"] + 5, "description": "x"}), \
                patch.object(jobs, "_verdict_item", return_value=(None, False)):
            jobs.say(self.root, "j9", "corrected", by="review")
        found = {why: t for t, why, root in replay.triggers([str(self.root)])}
        self.assertEqual(found["a correction the weekly read found"], replay.when(case["at"]).timestamp())
        self.assertAlmostEqual(found["helper job j9 corrected"], self.t["recent"] + 5, places=3,
                               msg="the job's start: the turn that briefed it")


class HookTest(unittest.TestCase):
    """colony's hook starts a take for the project's own turn, detached, and hands the agent nothing more."""

    def setUp(self):
        from colony import board, console, signin, tokens
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = self.tmp / "project"
        (self.root / ".board").mkdir(parents=True)
        self.enterContext(patch.dict(os.environ, COLONY_BOARD_HOME=str(self.tmp / "home"), COLONY_PROJECT=str(self.root),
                                     COLONY_CONSOLE=console.session_name(self.root)))
        for module, name in ((signin, "request_check"), (tokens, "update")):
            self.enterContext(patch.object(module, name))
        board.save_registry({"projects": [], "settings": {"provider": "claude", "messaging": False}})

    def hook(self, registered, moments):
        import argparse
        from colony import cli, context
        payload = dict(session_id="s1", transcript_path=str(self.tmp / "t.jsonl"), hook_event_name="UserPromptSubmit",
                       prompt="go on", cwd=str(self.root))
        out = io.StringIO()
        with patch.object(cli, "_hook_input", return_value=payload), \
                patch.object(cli, "_console_hook_allowed", return_value=True), \
                patch.object(context, "register", return_value=registered), \
                patch.dict(os.environ, COLONY_MOMENTS=moments), \
                patch.object(cli.subprocess, "Popen") as popen, contextlib.redirect_stdout(out):
            cli.cmd_notes(argparse.Namespace(deliver=True, session=False, console=None, item=None))
        return popen, out.getvalue()

    def test_a_take_starts_detached_for_the_projects_own_turn_only(self):
        store = str(self.tmp / "store")
        popen, said = self.hook(True, store)
        [(args, kw)] = [(c.args[0], c.kwargs) for c in popen.call_args_list if "take" in c.args[0]]
        self.assertEqual(args[3:5], ["take", str(self.root)])
        self.assertEqual(args[args.index("--store") + 1], store)
        self.assertEqual(args[args.index("--session") + 1], "s1")
        self.assertTrue(kw["start_new_session"])
        self.assertEqual((kw["stdout"], kw["stderr"]), (subprocess.DEVNULL, subprocess.DEVNULL))
        popen, quiet = self.hook(True, "off")
        self.assertFalse([c for c in popen.call_args_list if "take" in c.args[0]], "COLONY_MOMENTS=off")
        self.assertEqual(said, quiet, "the hook hands the agent nothing more")
        popen, _ = self.hook(False, store)
        self.assertFalse([c for c in popen.call_args_list if "take" in c.args[0]], "not the project's own turn")

    def test_the_store_is_outside_every_place_a_replay_sees(self):
        with patch.dict(os.environ, {"COLONY_MOMENTS": ""}):
            store = replay.store_root()
        for place in replay.program_paths() + [replay.COLONY_HOME, replay.CLAUDE_DIR, replay.LIVE_COLONY]:
            self.assertNotIn(Path(place), [store, *store.parents], place)
        args = replay.sandbox_args(Path("/r"), {"project": "/home/k/p"})
        self.assertFalse([a for a in args if a.startswith(str(store))])


if __name__ == "__main__":
    unittest.main()
