"""The replay bench's own rules (R300): what a moment keeps of a record and a conversation, and what the seal lets out."""
import json
import os
import tempfile
import unittest
from datetime import datetime, timezone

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


if __name__ == "__main__":
    unittest.main()
