import html
import json
import shutil
import shlex
import re
import os
import stat
import subprocess
import sys
import tarfile
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from unittest.mock import patch  # noqa: E402
from colony import board, console, hours, mail, monitor, pins, providers, showcase  # noqa: E402
from colony import tokens as _tokens  # noqa: E402
REAL_COUNT = _tokens.update          # BoardBase stands it in; TokensTest reads its own transcripts
import base64, io, socket, time  # noqa: E402
from contextlib import contextmanager, redirect_stdout  # noqa: E402
from tests import patience

ROADMAP = """# Roadmap

A tool for my plants.

## M1 — v1: it works for me

- [x] R1 add plants
- [~] R2 water log
- [ ] R3 reminders
"""


def stir(w):
    """The board's order as the watcher's look at each project keeps it (events): at work as its dot shows it."""
    for p in board.projects():
        if p.exists():
            s = board.seen(console.snapshot(p, lines=4))
            w.at_work(p, s["state"] == "working", behind=bool(s.get("behind")))


def hearing(into):
    """A stand-in console that records what is typed."""
    def type_into(name, text, *, _purpose='system'):
        into.append(text)
        return True
    return type_into


class BoardBase(unittest.TestCase):
    def setUp(self):
        from unittest.mock import patch
        from colony import intelligence
        evidence = patch.object(intelligence, 'bundled_records', return_value=[])
        evidence.start()
        self.addCleanup(evidence.stop)  # each test supplies its own evidence, independent of shipped snapshots
        from colony import connections
        looking = patch.object(connections, 'refresh_personal')   # never asks the real `claude` for its connectors
        looking.start()
        self.addCleanup(looking.stop)
        configured = patch.object(connections, '_claude_config', return_value={})   # nor reads its real settings
        configured.start()
        self.addCleanup(configured.stop)
        from colony import tokens
        counting = patch.object(tokens, 'update')                  # never reads the machine's real transcripts
        counting.start()
        self.addCleanup(counting.stop)
        from colony import cleanup
        reading = patch.object(cleanup, 'update')                  # nor for what their sessions read
        reading.start()
        self.addCleanup(reading.stop)
        from colony import audit
        auditing = patch.object(audit, 'start')       # nor starts a real audit (a fetch and a model) apart from it
        auditing.start()
        self.addCleanup(auditing.stop)
        secrets_home = os.environ.pop("COLONY_SECRETS_HOME", None)
        if secrets_home is not None:
            self.addCleanup(os.environ.__setitem__, "COLONY_SECRETS_HOME", secrets_home)
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        os.environ["COLONY_BOARD_HOME"] = str(base / "home")
        # A test board sees no one's real project folders and, unless a test says so, posts no mail and keeps no
        # active hours, so nothing it checks turns on the hour it runs (the active-hours tests fix their clock).
        board.save_registry({"roots": [], "settings": {"messaging": False, "active_hours": "off"}})
        # Nor does it ever start a real agent: a console that a test starts, here or in a `colony` it runs,
        # is a stand-in, and teardown ends every session its projects left.
        self._command, console.COMMAND = console.COMMAND, "sleep 60"
        os.environ["COLONY_CONSOLE_CMD"] = "sleep 60"
        self.root = base / "plants"
        self.root.mkdir()
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.name", "Fixture")
        self.git("config", "user.email", "fixture@users.noreply.github.com")
        (self.root / "CLAUDE.md").write_text("Our own rules.\n")
        (self.root / ".claude").mkdir()
        (self.root / ".claude" / "settings.json").write_text(json.dumps({"model": "x"}))
        (self.root / "ROADMAP.md").write_text(ROADMAP)
        self.commit("start")
        # Most tests exercise an existing project's board behavior, after onboarding.
        from colony import vision
        vision.observe(self.root)

    def tearDown(self):
        for d in Path(self.tmp.name).iterdir():
            console.stop(d)
        console.COMMAND = self._command
        os.environ.pop("COLONY_CONSOLE_CMD", None)
        os.environ.pop("COLONY_BOARD_HOME", None)
        self.tmp.cleanup()

    def git(self, *args):
        return subprocess.run(["git", "-C", str(self.root), *args], capture_output=True, text=True).stdout

    def commit(self, msg):
        self.git("add", "-A")
        self.git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", msg, "--allow-empty")

    def cli(self, *args):
        return subprocess.run([sys.executable, "-m", "colony", *args], cwd=self.root, capture_output=True, text=True,
                              env=dict(os.environ, PYTHONPATH=str(ROOT)))


class BoardTest(BoardBase):
    def test_a_session_window_pauses_at_its_own_lower_threshold(self):
        from colony import usage
        board.set_setting("safe_pause", 99)
        board.set_setting("safe_pause_session", 97)
        self.assertEqual(usage.limit("5-hour", 99), 97)
        self.assertEqual(usage.limit("weekly", 99), 99)
        board.set_setting("safe_pause_session", "off")
        self.assertEqual(usage.limit("5-hour", 99), 99)
        board.set_setting("safe_pause_session", 97)
        self.assertIsNone(usage.limit("5-hour", None), "safe pause off is off for the session too")
        self.assertEqual(board.registry()["settings"]["safe_pause_session"], 97)

    def test_a_codex_console_runs_colonys_own_hooks_without_a_stored_trust_only_while_trust_is_on(self):
        codex = providers.PROVIDERS["codex"]
        self.assertIn("--dangerously-bypass-hook-trust", codex.local_command("plants", {"permissions": "all"}))
        board.set_setting("trust", "off")
        self.assertNotIn("--dangerously-bypass-hook-trust", codex.local_command("plants", {"permissions": "all"}))

    def test_a_gate_the_person_settles_directly_leaves_their_list_and_one_that_no_longer_applies_can_be_withdrawn(self):
        board.track(self.root)
        g1 = board.add_gate(self.root, "Which pot size?")
        g2 = board.add_gate(self.root, "Repot in spring?")
        hook = lambda prompt: subprocess.run([sys.executable, "-m", "colony", "notes", "--deliver"], cwd=self.root,
                                             input=json.dumps({"session_id": "s1", "prompt": prompt}), capture_output=True,
                                             text=True, env=dict(os.environ, PYTHONPATH=str(ROOT))).stdout
        said = hook("go with the big pots")
        self.assertIn("Decisions still open on the person's list here", said, "the person spoke: the open gates go beside")
        self.assertIn(g1["id"] + ": Which pot size?", said)
        self.assertNotIn("Decisions still open", hook("[colony] You have mail."), "colony's own nudge isn't the person")
        self.assertEqual(self.cli("gate", "--answered", g1["id"], "the big pots").returncode, 0)
        r = self.cli("gate", "--withdraw", g2["id"], "superseded: repotting dropped from the plan")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual([w for w in board.waiting_items(self.root) if w["kind"] == "gate"], [], "both off their list")
        self.assertEqual(next(g for g in board.gates(self.root) if g["id"] == g2["id"])["answered_by"], "agent",
                         "a withdrawal is the agent's, never the person's answer")
        self.assertNotEqual(self.cli("gate", "--withdraw", g2["id"], "again").returncode, 0)
        self.assertNotIn("Decisions still open", hook("thanks"))

    def test_a_helpers_result_handed_back_as_a_prompt_is_never_the_persons_words(self):
        from colony import cli
        self.assertTrue(cli._persons("Please carry on"))
        for made in ("[colony] You have mail.", "<task-notification>\n<status>completed</status>", "  <system-reminder>x",
                     '<agent-message from="a3058abe869fd6dab"> R166 hand-in 2'):
            self.assertFalse(cli._persons(made), made)
        self.assertFalse(cli._persons(""))

    def stubbed_watcher(self, ran):
        watcher = monitor.Watcher.__new__(monitor.Watcher)
        for step in ('signin', 'freshen', 'models', 'usage', 'current', 'mail', 'events'):
            def stub(*a, step=step):
                ran.append(step)
                return []
            setattr(watcher, step, stub)
        return watcher

    def test_the_watchers_pass_runs_the_safe_pause_its_waking_at_the_reset_and_turbo(self):
        from colony import turbo, usage
        watcher = self.stubbed_watcher([])
        del watcher.usage                                       # the real one: the safe pause, the reset, turbo
        watcher.usage_checked = 0
        with patch.object(monitor.console, 'running', return_value=False), \
                patch.object(usage, 'check', return_value=[]) as paused, patch.object(usage, 'cut_off') as reset, \
                patch.object(turbo, 'tick') as ticked, patch.object(turbo, 'stand_down') as stood_down, \
                patch('colony.vision.observe_all'), patch('colony.continuation.tick_all'):
            watcher.tick()
        paused.assert_called_once()
        reset.assert_called_once()
        ticked.assert_called_once()
        stood_down.assert_not_called()

    def test_a_watcher_stops_once_its_boards_home_changes(self):
        # one a test's serve() started would otherwise act on the person's own board once the test's home is popped
        home, ticks, watcher = os.environ["COLONY_BOARD_HOME"], [], monitor.Watcher()

        def tick():
            ticks.append(board.home())
            if len(ticks) == 2:
                os.environ["COLONY_BOARD_HOME"] = str(Path(self.tmp.name) / "another")
            if len(ticks) > 5:
                raise SystemExit("still running on another board's home")
        try:
            with patch.object(watcher, "tick", side_effect=tick), patch.object(monitor.time, "sleep"):
                watcher.run()
        finally:
            os.environ["COLONY_BOARD_HOME"] = home
        self.assertEqual(ticks, [Path(home)] * 2, "it stopped at the first look after its home changed")

    def test_a_watcher_failing_pass_after_pass_shows_on_every_page_until_one_gets_through(self):
        # its loop dropped every error: one step failing would have stopped mail, recovery and nudges in silence
        watcher = monitor.Watcher()
        with patch.object(watcher, "tick", side_effect=[RuntimeError("screen changed")] * 3 + [None, SystemExit]), \
                patch.object(monitor.time, "sleep"), self.assertRaises(SystemExit):
            watcher.run()
        self.assertIsNone(monitor.trouble(), "a pass got through: cleared")
        self.assertIn("RuntimeError: screen changed", (board.home() / "watcher-errors.log").read_text(), "kept for the fix")
        for n in range(3):
            self.assertEqual(bool(monitor.trouble()), n >= 3)
            monitor.failed(RuntimeError("screen changed"))
        self.assertEqual(monitor.trouble()["count"], 3)
        board.track(self.root)
        for page in (board.render(board.registry(), 0, "chat"), board.home_page(board.registry())):
            self.assertIn("Colony's watcher is failing", page)
            self.assertIn("RuntimeError: screen changed", page)
        monitor.passed()
        self.assertNotIn("Colony's watcher is failing", board.render(board.registry(), 0, "chat"))

    def test_a_nudge_counts_only_once_it_has_left_the_box_and_a_swallowed_enter_is_pressed_again(self):
        keys = []
        run = lambda args, **k: keys.append(args[-1])
        with patch.object(console, 'running', return_value=True), patch.object(console, 'provider'), \
                patch.object(console, 'asking', return_value=False), \
                patch.object(console, '_input_identity', return_value='fixture-console'), \
                patch.object(console.time, 'sleep'), patch.object(console.subprocess, 'run', side_effect=run):
            # The box is checked before the first Enter and again after each Enter.
            with patch.object(console, 'draft', side_effect=['', '', '[colony] You have mail.', '[colony] You have mail.', '']):
                self.assertTrue(console.type_into('s', '[colony] You have mail.'))
            self.assertEqual(keys.count('Enter'), 2, 'the first Enter was swallowed, so it is pressed again')
            keys.clear()
            with patch.object(console, 'draft', return_value='[colony] You have mail.'):
                self.assertFalse(console.type_into('s', '[colony] You have mail.'), 'still unsent: tried again next time')
            self.assertNotIn('[colony] You have mail.', keys, "colony's own leftover line is sent, never typed twice")
            keys.clear()
            with patch.object(console, 'draft', return_value='half a thought'):
                self.assertFalse(console.type_into('s', '[colony] hi'))
            self.assertEqual(keys, [], "the person's draft is left alone")

    def test_remote_reach_defaults_per_program_and_each_project_can_turn_it_off(self):
        board.set_setting("remote_by", "claude=on,codex=off")
        self.assertTrue(board.project_settings(self.root)[0]["remote"], "a Claude project follows Claude's default")
        board.project_settings(self.root, {"provider": "codex"})
        self.assertFalse(board.project_settings(self.root)[0]["remote"], "a Codex project follows Codex's default")
        board.project_settings(self.root, {"remote": "on"})
        self.assertTrue(board.project_settings(self.root)[0]["remote"], "the project's own choice wins")
        with self.assertRaises(KeyError):
            board.set_setting("remote_by", "nobody=on")

    def test_each_project_shows_whether_its_app_reaches_it(self):
        self.assertIn("Remote Control: on", board.remote_line(self.root))
        from colony import codex_remote
        with patch.object(providers, 'of', return_value=providers.get('codex')), \
                patch.object(codex_remote, 'alive', return_value=True), \
                patch.object(codex_remote, 'status', return_value={'mode': 'connected'}), \
                patch('colony.codex_rpc.Client', side_effect=OSError):
            line = board.remote_line(self.root)
            self.assertIn("not paired yet", line)
            self.assertIn("Connect to ChatGPT", line)
            codex_remote.pairing_choice(self.root, 'paired')
            self.assertIn("In ChatGPT: paired", board.remote_line(self.root))

    def test_r76_a_question_waits_for_its_moment_then_reaches_the_person_once(self):
        road = self.root / "ROADMAP.md"
        road.write_text(road.read_text() + "\n## M8 \u2014 Later work\n\n- [ ] R12 The final chapter\n")
        result = self.cli("gate", "How does the best friend die?", "--when", "R12")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("waits until R12 starts", result.stdout)
        [gate] = [g for g in board.gates(self.root) if g.get("when") == "R12"]
        self.assertEqual(gate["item"], "R12")
        self.assertFalse(board.due(gate))
        self.assertNotIn("gate:" + gate["id"], [w["key"] for w in board.waiting_items(self.root)])
        road.write_text(road.read_text().replace("- [ ] R12", "- [~] R12"))
        [gate] = [g for g in board.gates(self.root) if g["id"] == gate["id"]]
        self.assertTrue(board.due(gate))
        self.assertIn("gate:" + gate["id"], [w["key"] for w in board.waiting_items(self.root)])

    def test_r77_a_gate_settled_in_conversation_keeps_the_agents_reading_beside_their_words(self):
        gate = board.add_gate(self.root, 'Which colour?')
        result = self.cli('gate', 'Blue, obviously', '--answered', gate['id'], '--context', 'They want the calm palette from the mockup.')
        self.assertEqual(result.returncode, 0, result.stderr)
        answer = next(g for g in board.gates(self.root) if g['id'] == gate['id'])['answer']
        self.assertIn('Blue, obviously', answer)
        self.assertIn('Reading: They want the calm palette', answer)

    def test_note_producers_must_choose_an_author_and_onboarding_is_from_colony(self):
        with self.assertRaises(TypeError):
            board.add_note(self.root, None, 'An accidental unattributed receipt')
        with self.assertRaises(TypeError):
            board.add_note(self.root, None, 'An author passed by position', 'person')
        root = self.root.parent / 'new-project'
        root.mkdir()
        board.track(root)
        [note] = board.notes(root)
        self.assertEqual(note['author'], 'colony')
        self.assertTrue(note['text'].startswith('The person has just added this project.'), "colony's note, in colony's voice")
        self.assertNotIn("I've", board.JOIN + board.BEGIN)

    def test_the_persons_typed_words_are_theirs_and_colonys_receipts_are_colonys(self):
        board.track(self.root)
        (self.root / "ROADMAP.md").write_text(ROADMAP.replace("- [~] R2 water log", "- [?] R2 water log"))
        (self.root / "notes.md").write_text("# Chapter 2\n")
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), board.Handler)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        post = lambda path, **f: urllib.request.urlopen(urllib.request.Request(
            f"http://127.0.0.1:{httpd.server_address[1]}{path}", data=urllib.parse.urlencode(dict(p=0, **f)).encode()))
        for path, form, author in [("/approve", dict(item="R2", verdict="not-yet", text="the dates are wrong"), "person"),
                                   ("/approve", dict(item="R2", verdict="not-yet", text=""), "colony"),
                                   ("/approve", dict(item="R2", text="lovely, thanks"), "person"),
                                   ("/approve", dict(item="R2", text=""), "colony"),
                                   ("/pin", dict(kind="file", target="notes.md", comment="Is this the final one?"), "person"),
                                   ("/pin", dict(kind="file", target="notes.md", title="Chapter 2"), "colony")]:
            with self.subTest(path=path, form=form):
                post(path, **form)
                self.assertEqual(board.notes(self.root)[-1]["author"], author)
        words = " ".join(n["text"] for n in board.notes(self.root) if n.get("author") not in board.NOT_PERSON)
        for typed in ("the dates are wrong", "lovely, thanks", "Is this the final one?"):
            self.assertIn(typed, words, "what they typed reaches the agent as the person's own words")
        self.assertNotIn("Not yet, on R2.", words, "a bare click is colony's receipt, not their words")

    def test_track_adds_to_what_the_project_has(self):
        board.track(self.root)
        self.assertTrue((self.root / "CLAUDE.md").read_text().startswith("Our own rules."))
        self.assertIn("## This project is part of a colony", (self.root / "CLAUDE.md").read_text())
        cfg = json.loads((self.root / ".claude" / "settings.json").read_text())
        self.assertEqual(cfg["model"], "x")
        commands = [h["command"] for e in cfg["hooks"]["UserPromptSubmit"] for h in e["hooks"]]
        self.assertEqual(commands, ["colony context --hook restore --console claude", "colony notes --deliver"])
        board.track(self.root)                                  # twice changes nothing
        cfg = json.loads((self.root / ".claude" / "settings.json").read_text())
        self.assertEqual(len(cfg["hooks"]["SessionStart"]), 2)
        self.assertEqual(board.registry()["projects"], [str(self.root)])

    def test_startup_and_daily_upkeep_install_new_hooks_without_restarting_projects(self):
        from unittest.mock import patch
        from colony import bench
        board.track(self.root)
        provider = providers.of(self.root)
        settings = self.root / '.claude' / 'settings.json'
        def old_wiring():
            cfg = json.loads(settings.read_text())
            cfg['hooks'].pop('PreCompact', None)
            for event in ('SessionStart', 'UserPromptSubmit'):
                cfg['hooks'][event] = [entry for entry in cfg['hooks'][event]
                                       if not any('colony context' in h['command'] for h in entry['hooks'])]
            cfg['hooks']['SessionStart'].append(dict(hooks=[dict(type='command', command='echo personal')]))
            settings.write_text(json.dumps(cfg))
        old_wiring()
        self.assertFalse(provider.wired(self.root))
        # and none of the board's own threads in this process: they would outlive the test, and its home with it
        with patch.object(board, 'ThreadingHTTPServer'), patch.object(monitor, 'start'), patch('colony.vision.install_all'), \
                patch.object(console, 'reload') as reload, patch.object(board, 'line_keep'), patch('colony.serving.keep'), \
                patch('colony.voice.make_samples'):
            board.serve(0, watch=False)
            reload.assert_not_called()
        self.assertTrue(provider.wired(self.root))
        old_wiring()
        with patch('colony.providers.discover'), patch.object(monitor.Watcher, 'signin'), \
                patch.object(bench, 'aa_key', return_value=None), \
                patch.object(providers, 'usable', return_value=False), patch('colony.selection.reconcile'), \
                patch.object(bench, 'write_helpers'), patch.object(console, 'reload') as reload:
            monitor.Watcher().models_daily()
            reload.assert_not_called()
        self.assertTrue(provider.wired(self.root))
        cfg = json.loads(settings.read_text())
        self.assertEqual(cfg['model'], 'x')
        self.assertIn('echo personal', json.dumps(cfg['hooks']))

    def test_the_persons_open_notes_are_listed_and_none_is_lost_with_its_item(self):
        board.track(self.root)
        kept = board.add_note(self.root, {"item": "R1"}, "use the wording from the brief", author='person')
        board.add_note(self.root, {"item": "R9"}, "an item later dropped from the plan", author='person')
        page = board.render(board.registry(), 0, "roadmap")
        self.assertIn("Your notes, not yet acted on (2)", page)
        self.assertIn("Notes on items no longer on the roadmap (R9)", page)
        board.append(self.root, "notes.jsonl", {"type": "addressed", "of": kept["id"], "at": board.now(), "text": "done"})
        page = board.render(board.registry(), 0, "roadmap")
        self.assertIn("Your notes, not yet acted on (1)", page)
        self.assertIn("an item later dropped from the plan", page.split("no longer on the roadmap")[1])

    def test_a_project_joining_with_work_of_its_own_is_asked_to_bring_its_plan_over_once(self):
        old = Path(self.tmp.name) / "ledgerbook"
        (old / "design").mkdir(parents=True)
        (old / "design" / "plan.md").write_text("v2: invoices, then reports\n")
        board.track(old)
        self.assertFalse((old / "ROADMAP.md").exists(), "no empty placeholder beside the project's own plan")
        [n] = board.notes(old)
        self.assertIn("bring the roadmap on board", n["text"])
        self.assertLess(n['text'].index('have a conversation with the person'), n['text'].index('Only then bring the roadmap'))
        board.track(old)
        self.assertEqual(len(board.notes(old)), 1, "asked once, however often it is added")
        fresh = Path(self.tmp.name) / "fresh"
        fresh.mkdir()
        board.track(fresh)
        self.assertTrue((fresh / "ROADMAP.md").exists())
        [intro] = board.notes(fresh)
        self.assertIn('first piece of work is a conversation', intro['text'])
        self.assertEqual(board.roadmap(fresh)['milestones'], [])
        board.track(fresh)
        self.assertEqual(len(board.notes(fresh)), 1)

    def looked(self, at=None, head=None):
        """The person's last look at the project, on an earlier day: where what changed starts."""
        last = {"at": at or board.now(), "head": head or self.git("rev-parse", "HEAD").strip()}
        (board.home() / "today.json").write_text(json.dumps({str(self.root): {"day": "2000-01-01T00:00:00Z", "last": last}}))
        return last

    def test_what_waits_on_the_person_comes_first_and_what_changed_needs_no_clearing(self):
        board.track(self.root)
        self.looked()
        time.sleep(1.1)
        self.commit("second")
        time.sleep(1.1)
        board.add_gate(self.root, "Ship it?")
        page = board.render(board.registry(), 0, "")
        self.assertLess(page.index("Waiting on you"), page.index("Since you were last here"))
        self.assertNotIn("action='/seen'", page, "nothing to clear: it starts from the person's last look by itself")
        since = page[page.index("Since you were last here"):]
        self.assertLess(since.index("gate opened: Ship it?"), since.index("second"), "newest first")
        self.looked()
        page = board.render(board.registry(), 0, "")
        self.assertNotIn("Since you were last here", page, "nothing new since their last look: no section at all")

    def test_notes_reach_the_agent_when_they_are_relevant(self):
        board.track(self.root)
        board.add_note(self.root, {"commit": "abc1234"}, "the log format is wrong", author='person')
        board.add_note(self.root, {"item": "R3"}, "reminders by email, not SMS", author='person')
        out = self.cli("notes", "--deliver").stdout
        self.assertIn("the log format is wrong", out, "past work: on the next turn")
        self.assertNotIn("reminders by email", out, "a future item's note waits for the item")
        self.assertEqual(self.cli("notes", "--deliver").stdout, "", "each note is handed over once")
        (self.root / "ROADMAP.md").write_text(ROADMAP.replace("- [ ] R3", "- [~] R3"))
        self.assertIn("reminders by email", self.cli("notes", "--deliver").stdout, "the item started: now it is due")

    def test_no_note_waits_forever(self):
        board.track(self.root)
        board.add_note(self.root, {"item": "R3"}, "keep it simple", author='person')
        (self.root / "ROADMAP.md").write_text(ROADMAP.replace("- [ ] R3 reminders\n", ""))
        self.assertIn("keep it simple", self.cli("notes", "--deliver").stdout, "its item left the roadmap: due now")
        n = board.notes(self.root)[0]
        self.assertIn("keep it simple", self.cli("notes", "--deliver", "--session").stdout,
                      "delivered but not acted on: repeated at the start of the next session")
        self.cli("noted", n["id"], "kept it to one screen")
        self.assertNotIn("keep it simple", self.cli("notes", "--deliver", "--session").stdout)
        self.assertEqual(board.notes(self.root)[0]["reply"], "kept it to one screen")

    def test_an_ask_that_says_no_reply_is_needed_never_waits_for_one(self):
        board.track(self.root)
        board.append(self.root, mail.FILE, {"type": "message", "id": "m-old", "at": board.now(), "from": "other",
                     "to": self.root.name, "text": "Final results (no reply needed). They're in r11.md.", "ask": True, "re": None})
        board.append(self.root, mail.FILE, {"type": "message", "id": "m-real", "at": board.now(), "from": "other",
                     "to": self.root.name, "text": "Which format do you want?", "ask": True, "re": None})
        for mid in ("m-old", "m-real"):
            board.append(self.root, mail.FILE, {"type": "delivered", "of": mid, "at": board.now()})
        self.assertEqual([m["id"] for m in mail.unanswered(self.root)], ["m-real"], "sent before: read as plain mail")
        self.assertTrue(mail.asks_answer("Which format? Reply when you can.", True))
        self.assertFalse(mail.asks_answer("No reply needed. The gate stood.", True))
        self.assertFalse(mail.asks_answer("Thanks, there's no need to reply.", True))
        # the words about one part of it don't take the ask from the questions beside them
        self.assertTrue(mail.asks_answer("Which format do you want? And by when?\n\nFor information, no answer needed: r11.md moved.", True))
        self.assertFalse(mail.asks_answer("Which format do you want? No reply needed on the rest.", False), "never an ask it wasn't sent as")

    def test_session_delivery_keeps_fresh_notes_and_mail_out_of_the_backlog(self):
        board.track(self.root)
        old = board.add_note(self.root, None, "Earlier note", author='person')
        self.cli("notes", "--deliver")
        new = board.add_note(self.root, None, "Fresh note", author='person')
        for mid, text in (("old-mail", "Earlier question?"), ("new-mail", "Fresh question?")):
            board.append(self.root, mail.FILE, {"type": "message", "id": mid, "at": board.now(),
                         "from": "other", "to": self.root.name, "text": text, "ask": True, "re": None})
        board.append(self.root, mail.FILE, {"type": "delivered", "of": "old-mail", "at": board.now()})
        out = self.cli("notes", "--deliver", "--session").stdout
        for identity in (old["id"], "old-mail"):
            self.assertEqual(out.count("[" + identity + "]"), 1, out)
        self.assertIn("Earlier note", out.split("Still open from earlier", 1)[1])
        self.assertIn("Earlier question?", out.split("Questions from the colony you haven't answered yet:", 1)[1])
        for identity in (new["id"], "new-mail"):
            self.assertNotIn("[" + identity + "]", out, "what is new waits for a prompt: a session's start starts no turn")
        prompt = self.cli("notes", "--deliver").stdout
        for identity in (new["id"], "new-mail"):
            self.assertEqual(prompt.count("[" + identity + "]"), 1, prompt)
        for identity in (old["id"], "old-mail"):
            self.assertNotIn("[" + identity + "]", prompt, "the backlog it already has isn't handed over again")
        self.assertEqual(self.cli("notes", "--deliver").stdout, "")
        repeated = self.cli("notes", "--deliver", "--session").stdout
        for identity in (old["id"], new["id"], "old-mail", "new-mail"):
            self.assertEqual(repeated.count("[" + identity + "]"), 1, "unresolved items still return once next session")

    def test_a_gate_waits_on_the_person_and_its_answer_reaches_the_agent(self):
        board.track(self.root)
        self.cli("gate", "Delete the old data format?", "--item", "R2", "--why", "migration drops history")
        [g] = board.gates(self.root)
        self.assertIsNone(g["answer"])
        board.answer_gate(self.root, g["id"], "keep history; migrate it")
        self.assertEqual(board.gates(self.root)[0]["answer"], "keep history; migrate it")
        self.assertIn("keep history; migrate it", self.cli("notes", "--deliver").stdout)

    def test_since_you_were_last_here(self):
        board.track(self.root)
        self.commit("tracked")
        last = self.looked()
        (self.root / "ROADMAP.md").write_text(ROADMAP.replace("- [~] R2", "- [x] R2"))
        self.commit("water log done")
        s = board.since(self.root, last)
        self.assertEqual([c[2] for c in s["commits"]], ["water log done"])
        self.assertEqual(s["count"], 1)
        self.assertEqual(s["moved"], [("R2", "doing", "done", "water log")])
        html_ = board.render(board.registry(), 0)
        for part in ("Waiting on you", "Since you were last here", "doing → done"):
            self.assertIn(part, html_)
        self.assertNotIn("id='history'", html_, "the plan and its record are on the Roadmap tab")
        plan = board.render(board.registry(), 0, "roadmap")
        for part in ("R3", "id='history'", "<h3>History</h3>", "<div class='journey'>"):
            self.assertIn(part, plan)
        self.assertNotIn("Since you were last here", plan)

    def test_the_roadmap_is_one_list_in_the_plans_order_each_milestone_opening_in_place_with_what_its_card_had(self):
        # P3, accepted by the person: "The one Roadmap list runs in plan order, the path to the vision, with live work
        # marked ... It replaces R32's latest-started-first cards. Everything the cards do carries over"
        board.track(self.root)
        road = """# Roadmap\n\nA tool for my plants.\n\n## M0 — setup\n\n- [x] R0 repo\n\n## M1 — v1\n\n- [x] R1 add plants
- [ ] R2 water log\n- [ ] R3 reminders\n\n## M2 — v2\n\n- [ ] R4 sharing\n- [ ] R5 export\n\n## M3 — v3, not yet planned\n"""
        (self.root / "ROADMAP.md").write_text(road)
        board.item_times(self.root)                                 # the first look: no times yet
        walk = lambda old, new: (self.root / "ROADMAP.md").write_text((self.root / "ROADMAP.md").read_text().replace(old, new))
        tick = lambda: (time.sleep(1.1), board.item_times(self.root))
        walk("- [ ] R2", "- [~] R2"); tick()
        walk("- [ ] R3", "- [~] R3"); tick()
        walk("- [ ] R5", "- [~] R5"); tick()
        walk("- [~] R2", "- [x] R2"); tick()
        board.add_gate(self.root, "Daily or weekly reminders?", "R3")
        board.add_note(self.root, {"item": "R3"}, "weekly is plenty", author="person")
        page = board.render(board.registry(), 0, "roadmap")
        stops = re.findall(r"<details id='ms-(M\d)' class='jms[^']*'><summary class='jstop'><span class='jring'[^>]*><b>(\d+)</b>"
                           r"<small>/(\d+)</small>", page)
        self.assertEqual(stops, [("M1", "2", "3"), ("M2", "0", "2"), ("M3", "0", "0")],
                         "one list in the plan's order, the path to the vision; a milestone with no items yet listed too")
        for m in ("M0", "M1", "M2", "M3"):
            self.assertEqual(page.count(f"id='ms-{m}'"), 1, "each milestone once: the second list, of cards, is gone")
        self.assertNotIn("class='card ms'", page)
        self.assertIn("<span class='jseal'>✓</span><b>M0</b><span class='jmname'>setup</span>", page, "what's done, as a medal")
        self.assertIn("<span>Done</span><span class='muted'>1 milestone · 1 items</span>", page)
        self.assertIn("d.closest('details.done-group')", page, "a medal opens it in Completed")
        dest, done = page.index("class='jdest'"), page.index("<h3>Completed</h3>")
        self.assertIn("A tool for my plants.", page[dest:done], "heading for the vision, at the end of the path")
        self.assertLess(done, page.index("id='ms-M0'"), "the finished, folded together into Completed")
        self.assertNotRegex(page, r"<details id='ms-[^']*' class='[^']*' open", "every milestone loads folded")
        m1 = page[page.index("id='ms-M1'"):page.index("id='ms-M2'")]
        m2 = page[page.index("id='ms-M2'"):page.index("id='ms-M3'")]
        self.assertIn("<span class='sdot msdot", m1, "in progress: a dot that says whether its agent is at work")
        self.assertIn("<span class='sdot msdot", m2)
        self.assertNotIn("msdot", page[page.index("id='ms-M3'"):dest])
        self.assertIn("<span class='jnow'>Now: reminders", m1)
        self.assertEqual(re.findall(r"<span class='muted iid'>(R\d)</span>", m1), ["R3", "R2", "R1"], "in progress, to come, then the latest done first")
        self.assertLess(m1.index("Doing · 1"), m1.index("Done · 2"), "grouped, each by its title")
        self.assertEqual(re.findall(r"<span class='muted iid'>(R\d)</span>", m2), ["R5", "R4"], "what started last goes to the top")
        self.assertIn("<span class='badge gate'>1 waiting</span>", m1, "a decision waiting on its item, as the card showed it")
        self.assertIn("weekly is plenty", m1, "the item's notes, and a box for another")
        self.assertIn("action='/note'", m1)
        self.assertIn("href='/item?n=plants&id=R3'>Open R3: its work, gates and full thread →</a>", m1)
        self.assertIn("<span class='jtook muted'><span class='timer running'", m1, "the time since it began, counting on")
        self.assertIn("<span class='ititle'>water log</span> <span class='muted iid'>R2</span> <span class='timer' data-base='", m1, "done: its time holds")
        self.assertNotIn("<span class='muted iid'>R1</span> <span class='timer", m1, "done before the board looked: no time to show")
        self.assertIn("No items yet.", page[page.index("id='ms-M3'"):dest])
        self.assertIn("<script>", page[page.index("Completed"):], "timers count on in the page")
        self.assertEqual([board.took(x) for x in (30, 60 * 12, 60 * 130, 86400 + 3 * 3600)], ["<1m", "12m", "2h 10m", "1d 3h"])

    def test_an_items_details_file_is_its_full_text_on_the_board(self):
        """R143: the line is the item's title; roadmap/R#.md beside the plan holds its full text, shown as Markdown."""
        (self.root / "ROADMAP.md").write_text(ROADMAP.replace("- [ ] R3 reminders", "- [ ] R3 reminders (related: R1, R2)")
                                              .replace("- [~] R2 water log", "- [~] R2 water log\n  kept daily"))
        board.track(self.root)
        road = board.roadmap(self.root)
        r3 = board.items(road)["R3"]
        self.assertEqual((r3["text"], r3["related"], r3["after"]), ("reminders", ["R1", "R2"], ["R2"]),
                         "related names others to read; nothing waits on them")
        page = board.render_item(board.registry(), 0, "R3")
        self.assertIn("No description yet", page, "without a details file nothing changes")
        self.assertIn("Related: <a href='/item?n=plants&id=R1'>R1 add plants</a>, "
                      "<a href='/item?n=plants&id=R2'>R2 water log</a>", page)
        (self.root / "roadmap").mkdir()
        (self.root / "roadmap" / "R3.md").write_text("# Reminders\n\nThe person: **weekly** is plenty.\n\n- check: after R1\n")
        page = board.render_item(board.registry(), 0, "R3")
        self.assertIn("<h1>R3 — reminders</h1>", page, "the short line stays the title")
        self.assertIn("The person: <strong>weekly</strong> is plenty.", page)
        self.assertIn("<li>check: after <a class='itemref' href='/item?n=plants&id=R1'", page, "its item numbers named and linked")
        self.assertNotIn("No description yet", page)
        self.assertIn("kept daily", board.render_item(board.registry(), 0, "R2"), "an indented description still shows")
        listing = board.render(board.registry(), 0, "roadmap")
        self.assertIn("The person: <strong>weekly</strong> is plenty.", listing, "the roadmap's item fold shows it too")
        self.assertIn("weekly", board.item_full(self.root, r3))
        (self.root / "roadmap" / "R3.md").write_text("Changed: daily after all.\n")
        self.assertIn("Changed: daily after all.", board.render_item(board.registry(), 0, "R3"), "read again when it changes")

    def test_timers_start_from_the_roadmaps_own_history(self):
        board.track(self.root)                                      # R2 already under way in the first version
        (self.root / "ROADMAP.md").write_text(ROADMAP.replace("- [ ] R3", "- [~] R3"))
        self.commit("R3 started")
        time.sleep(2.1)
        (self.root / "ROADMAP.md").write_text(ROADMAP.replace("- [ ] R3", "- [x] R3"))
        self.commit("R3 done")
        times = board.item_times(self.root)
        self.assertGreaterEqual(times["R3"]["worked"], 2, "from its commits: started, then done")
        self.assertNotIn("started", times["R3"])
        self.assertEqual(times["R2"]["worked"], 0, "under way before the history begins: no time to know")
        self.assertEqual(times["R3"]["first"], times["R3"]["at"] - times["R3"]["worked"])
        every = json.loads((board.home() / "items.json").read_text())
        every[str(self.root)] = {i: {"state": r["state"], "since": ""} for i, r in times.items()}   # an older board's record
        (board.home() / "items.json").write_text(json.dumps(every))
        self.assertIn("first", board.item_times(self.root)["R3"], "an older record is read again from the history")
        page = board.render(board.registry(), 0, "roadmap")
        self.assertIn(f"<span class='jtook muted'><span class='timer running' data-base='0' data-starts='{times['R3']['first']:.0f}'>", page,
                      "a milestone's line: the calendar since its first item was taken up, not the items' sum")

    def test_the_overview_says_how_long_its_agent_has_been_at_work(self):
        board.track(self.root)
        home = Path(self.tmp.name) / "userhome"
        folder = home / ".claude" / "projects" / re.sub(r"[^A-Za-z0-9-]", "-", str(self.root.resolve()))
        folder.mkdir(parents=True)
        turn = lambda ms: json.dumps({"type": "system", "subtype": "turn_duration", "durationMs": ms}) + "\n"
        (folder / "s.jsonl").write_text(turn(3_600_000) + json.dumps({"type": "user"}) + "\n" + turn(120_000))
        saved = os.environ["HOME"]
        os.environ["HOME"] = str(home)
        try:
            page = board.render(board.registry(), 0, "")
            self.assertIn("Roadmap: 1/3 · Active: 1h 2m", page, "turns only; waiting for the person doesn't count")
            with (folder / "s.jsonl").open("a") as fh:
                fh.write(turn(86_400_000) + '{"type": "sys')      # a line still being written waits
            self.assertIn("Active: 1d 1h 2m", board.render(board.registry(), 0, ""))
            with (folder / "s.jsonl").open("a") as fh:                # the line completes; a turn opens and runs on
                fh.write('tem"}\n' + json.dumps({"type": "user", "timestamp": "2026-09-28T10:00:00.000Z"}) + "\n"
                         + json.dumps({"type": "assistant", "timestamp": "2026-09-28T10:30:00.000Z"}) + "\n")
            self.assertIn("Active: 1d 1h 32m", board.render(board.registry(), 0, ""), "the turn under way counts to its latest step")
        finally:
            os.environ["HOME"] = saved
        self.assertEqual([board.span(x) for x in (59, 720, 7800, 90061)], ["0m", "12m", "2h 10m", "1d 1h 1m"])

    def test_the_board_answers_only_itself(self):
        board.track(self.root)
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), board.Handler)
        port = httpd.server_address[1]
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        try:
            data = urllib.parse.urlencode({"p": 0, "kind": "item", "ref": "R3", "text": "from evil"}).encode()
            req = urllib.request.Request(f"http://127.0.0.1:{port}/note", data=data, headers={"Origin": "http://evil.example"})
            with self.assertRaises(urllib.error.HTTPError):
                urllib.request.urlopen(req)
            ok = urllib.request.Request(f"http://127.0.0.1:{port}/note", data=urllib.parse.urlencode(
                {"p": 0, "kind": "item", "ref": "R3", "text": "from the page"}).encode())
            urllib.request.urlopen(ok)
            self.assertEqual([n["text"] for n in board.notes(self.root)], ["from the page"])
            # through Tailscale Serve the page is https on the board's own name: still this board (R119)
            host = f"127.0.0.1:{port}"
            secure = urllib.request.Request(f"http://{host}/note", data=urllib.parse.urlencode(
                {"p": 0, "kind": "item", "ref": "R3", "text": "over https"}).encode(), headers={"Host": host, "Origin": f"https://{host}"})
            urllib.request.urlopen(secure)
            self.assertEqual(board.notes(self.root)[-1]["text"], "over https")
            with self.assertRaises(urllib.error.HTTPError):
                urllib.request.urlopen(urllib.request.Request(f"http://{host}/note", data=data, headers={"Origin": "https://evil.example"}))
        finally:
            httpd.shutdown()
            httpd.server_close()


class PrivateTest(BoardBase):
    """colony track --private: a public or shared repository, where nothing of colony's may enter git's history."""
    def setUp(self):
        super().setUp()
        self.repo = Path(self.tmp.name) / "public"
        self.repo.mkdir()
        self.in_repo("init", "-q", "-b", "main")
        self.own = b"# Kernel\n\nThe project's own rules, without a final newline"
        (self.repo / "CLAUDE.md").write_bytes(self.own)
        (self.repo / "bot.py").write_text("print('hi')\n")
        self.save("start")

    def in_repo(self, *args):
        return subprocess.run(["git", "-C", str(self.repo), *args], capture_output=True, text=True).stdout

    def save(self, msg):
        self.in_repo("add", "-A")
        self.in_repo("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", msg)

    def assert_nothing_for_git(self):
        self.assertEqual(self.in_repo("status", "--porcelain", "--untracked-files=all"), "")
        self.in_repo("add", "-A")
        self.assertEqual(self.in_repo("diff", "--cached", "--name-only"), "", "git add -A stages nothing of colony's")
        self.assertEqual((self.repo / "CLAUDE.md").read_bytes(), self.own)

    def test_track_private_keeps_everything_out_of_git(self):
        out = self.cli("track", str(self.repo), "--private")
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn("Private:", out.stdout)
        self.assertTrue(board.is_private(self.repo))
        local = (self.repo / "CLAUDE.local.md").read_text()
        self.assertIn("## This project is part of a colony", local)
        self.assertIn("This project is private", local)
        self.assertFalse((self.repo / ".claude" / "settings.json").exists())
        cfg = json.loads((self.repo / ".claude" / "settings.local.json").read_text())
        self.assertIn("colony notes --deliver", json.dumps(cfg["hooks"]))
        self.assertEqual(cfg["statusLine"]["command"], "colony statusline")
        self.assertTrue((self.repo / ".board").is_dir())
        (self.repo / "ROADMAP.md").write_text(ROADMAP)          # the plan its agent lays out with the person
        # its helpers too, at whatever tiers the project has
        providers.get("claude").write_helpers(self.repo, {"routine": {"model": "claude-sonnet-5", "effort": None}})
        self.assertTrue((self.repo / ".claude" / "agents" / "colony-routine.md").exists())
        self.assert_nothing_for_git()
        self.assertTrue(providers.get("claude").wired(self.repo, private=True))
        exclude = (self.repo / ".git" / "info" / "exclude").read_text()
        board.track(self.repo, private=True)                    # again: no line added twice
        self.assertEqual((self.repo / ".git" / "info" / "exclude").read_text(), exclude)
        self.assertEqual(exclude.count("/CLAUDE.local.md\n"), 1)

    def test_rewiring_at_board_start_keeps_it_private(self):
        board.track(self.repo, private=True)
        board.track(self.repo)                                  # tracked again without the flag: still private
        (self.repo / "CLAUDE.local.md").unlink()
        board.rewire_projects()                                 # what the board does as it starts, and daily
        self.assertIn("## This project is part of a colony", (self.repo / "CLAUDE.local.md").read_text())
        self.assertTrue(board.is_private(self.repo))
        self.assert_nothing_for_git()

    def test_an_earlier_public_wiring_moves_out_of_the_tracked_files(self):
        own_settings = {"model": "x", "hooks": {"Stop": [{"hooks": [{"type": "command", "command": "echo mine"}]}]}}
        (self.repo / ".claude").mkdir()
        (self.repo / ".claude" / "settings.json").write_text(json.dumps(own_settings))
        self.own += b"\n"
        (self.repo / "CLAUDE.md").write_bytes(self.own)
        self.save("own settings")
        board.track(self.repo)
        self.assertIn("## This project is part of a colony", (self.repo / "CLAUDE.md").read_text())
        board.track(self.repo, private=True)
        self.assertEqual((self.repo / "CLAUDE.md").read_bytes(), self.own, "the person's own text, as it was")
        self.assertEqual(json.loads((self.repo / ".claude" / "settings.json").read_text()), own_settings)
        self.assertIn("## This project is part of a colony", (self.repo / "CLAUDE.local.md").read_text())

    def test_a_tracked_roadmap_stays_and_is_named(self):
        (self.repo / "ROADMAP.md").write_text(ROADMAP)
        self.save("plan")
        out = self.cli("track", str(self.repo), "--private")
        self.assertIn("ROADMAP.md is already tracked", out.stdout)
        self.assertNotIn("/ROADMAP.md", (self.repo / ".git" / "info" / "exclude").read_text())
        self.assert_nothing_for_git()

    def test_without_git_it_stays_local_and_says_so(self):
        plain = Path(self.tmp.name) / "plain"
        (plain / ".board").mkdir(parents=True)
        (plain / ".board" / "settings.json").write_text(json.dumps({"private": True}))
        said = board.wire(plain)
        self.assertIn("not in a git repository", said[0])
        self.assertTrue((plain / "CLAUDE.local.md").exists())
        self.assertFalse((plain / "CLAUDE.md").exists())

    def test_a_public_project_is_wired_as_before(self):
        board.track(self.repo)
        self.assertFalse((self.repo / "CLAUDE.local.md").exists())
        self.assertFalse((self.repo / ".claude" / "settings.local.json").exists())
        self.assertNotIn("colony", (self.repo / ".git" / "info" / "exclude").read_text())
        self.assertNotIn("This project is private", (self.repo / "CLAUDE.md").read_text())
        self.assertIn("CLAUDE.md", self.in_repo("status", "--porcelain"))

    def test_codex_private_uses_its_override_file(self):
        codex = providers.get("codex")
        (self.repo / "AGENTS.md").write_text("# Our agents\n\nBe kind.\n")
        self.save("agents")
        settings = self.repo / ".board" / "settings.json"
        settings.parent.mkdir()
        settings.write_text(json.dumps({"provider": "codex", "private": True}))
        board.wire(self.repo)
        override = (self.repo / "AGENTS.override.md").read_text()
        self.assertIn("Be kind.", override, "Codex reads only the override: the project's own AGENTS.md comes along")
        self.assertIn("## This project is part of a colony", override)
        self.assertEqual((self.repo / "AGENTS.md").read_text(), "# Our agents\n\nBe kind.\n")
        self.assertTrue(codex.wired(self.repo, private=True))
        self.assert_nothing_for_git()
        (self.repo / "AGENTS.override.md").write_text("their own override\n")
        with self.assertRaises(ValueError):
            board.wire(self.repo)


class ServingTest(BoardBase):
    """HTTPS through Tailscale Serve (R119): tailscale itself is a stand-in."""
    def setUp(self):
        super().setUp()
        from colony import serving, tailscale
        self.serving, self.ts, self.now, self.calls = serving, tailscale, {}, []
        for name, value in (("status", lambda: {"installed": True, "running": True, "name": "colony.tail1.ts.net", "ip": "100.1.1.1"}),
                            ("certs", lambda: self.certs), ("served", lambda: dict(self.now)),
                            ("serve", lambda https, local: self.calls.append(("serve", https, local)) or self.now.update({https: local})),
                            ("unserve", lambda https: self.calls.append(("off", https)) or self.now.pop(https, None))):
            p = patch.object(tailscale, name, side_effect=value)
            p.start()
            self.addCleanup(p.stop)
        p = patch.object(serving, "_taken", return_value=False)
        p.start()
        self.addCleanup(p.stop)
        from colony import relay                          # the relay, a process of its own, is not started by a test
        for name in ("ensure", "stop"):
            p = patch.object(relay, name, return_value=None)
            p.start()
            self.addCleanup(p.stop)
        self.certs = True

    def test_each_project_that_serves_gets_an_https_port_of_its_own_kept_and_let_go_with_it(self):
        # the person, via Bookflow: "Yes: turn it on, Colony builds shared https serving", "without any friction
        # whatsoever on install, it should just work out of the box"
        board.track(self.root)
        other = Path(self.tmp.name) / "bookflow"; other.mkdir()
        board.track(other)
        self.assertEqual(self.serving.add(self.root, 8766), "https://colony.tail1.ts.net:8443/")
        self.assertEqual(self.serving.add(other, 5000), "https://colony.tail1.ts.net:8444/", "a port of its own")
        self.assertEqual(self.serving.add(self.root, 8766), "https://colony.tail1.ts.net:8443/", "asked again: the same address")
        # a project served three boards side by side, and its one address moved to each in turn: each its own now
        self.assertEqual(self.serving.add(self.root, 8767), "https://colony.tail1.ts.net:8445/", "a second port, a second address")
        self.assertEqual(self.now, {8443: 8766, 8444: 5000, 8445: 8767}, "the first still served where it was")
        self.assertEqual(self.serving.served(self.root), [("https://colony.tail1.ts.net:8443/", 8766), ("https://colony.tail1.ts.net:8445/", 8767)])
        # a port another project serves is refused, naming it (one project's host came up on another's port)
        with self.assertRaises(ValueError) as said:
            self.serving.add(other, 8766)
        self.assertIn(f"port 8766 is served for {board.name_of(self.root)} at https://colony.tail1.ts.net:8443/", str(said.exception))
        self.assertEqual(self.now[8443], 8766)
        self.now.clear()                                  # tailscaled lost its config: the board's start puts it back
        board.remove_project(other)
        self.serving.restore(8791)
        self.assertEqual(self.now, {8443: 8766, 8445: 8767}, "the one still on the board, served again; the one gone, let go")
        self.assertIsNone(self.serving.of(other))
        self.assertTrue(self.serving.remove(self.root, 8767))
        self.assertEqual(self.now, {8443: 8766}, "--off PORT ends that one only")
        self.serving.remove(self.root)
        self.assertEqual(self.now, {})
        self.assertEqual(self.serving.records(), {})
        # a record from before a project could serve several: one row, read as a list of one
        (board.home() / "served.json").write_text(json.dumps({str(self.root.resolve()): {"port": 8766, "https": 8443}}))
        self.assertEqual(self.serving.served(self.root), [("https://colony.tail1.ts.net:8443/", 8766)])
        self.assertEqual(self.serving.add(self.root, 8766), "https://colony.tail1.ts.net:8443/")
        self.certs = False
        with self.assertRaises(ValueError) as said:
            self.serving.add(self.root, 8766)
        self.assertIn("HTTPS Certificates", str(said.exception), "what stands in the way, and where to change it")

    def test_a_link_is_looked_at_when_tapped_and_colony_starts_its_site(self):
        # the person's design: a link matters only when it is tapped. Up, they are sent on; down, colony starts it by
        # the command it was given, with no agent; what cannot open is said to them alone
        from colony import opener
        board.set_setting("tailscale", "colony.tail1.ts.net")
        board.track(self.root)
        other = Path(self.tmp.name) / "bookflow"; other.mkdir()
        board.track(other)
        s, alive, ran = self.serving, set(), []
        for name, value in (("up", lambda port: port in alive), ("start", lambda root, row: ran.append(row["port"]) or True)):
            q = patch.object(s, name, side_effect=value)
            q.start()
            self.addCleanup(q.stop)
        mine = s.add(self.root, 8766)
        theirs = s.add(other, 5000, start="run-it")
        self.assertEqual((mine, theirs), ("https://colony.tail1.ts.net:8443/", "https://colony.tail1.ts.net:8444/"))
        self.assertIsNone(s.tapped(self.root, "https://example.com/x"), "any other address is opened as it is")
        self.assertIsNone(s.tapped(self.root, "https://colony.tail1.ts.net/"), "the board's own, too")
        self.assertEqual(opener.address(0, "https://example.com/x"), "https://example.com/x")
        self.assertIn("/open?", opener.address(0, mine + "a?b=1"), "one colony serves is drawn through the opener")
        alive.update({8766, 5000})
        self.assertEqual(s.tapped(self.root, mine + "a?b=1"), ("go", mine + "a?b=1"))
        # a link the second project kept to an address that is the first's now opens the second's own site
        self.assertEqual(s.tapped(other, mine + "x"), ("go", theirs + "x"))
        alive.discard(5000)                                # down: started once, waited for, then opened
        got = s.tapped(other, theirs, now=1000.0)
        self.assertEqual((got[0], got[2], ran), ("wait", 1000.0, [5000]))
        self.assertEqual(s.tapped(other, theirs, since=1000.0, now=1010.0)[0], "wait")
        self.assertEqual(ran, [5000], "asked again while it comes up: not started twice")
        alive.add(5000)
        self.assertEqual(s.tapped(other, theirs, since=1000.0, now=1016.0), ("go", theirs))
        alive.discard(5000)                                # it never comes up: said to the person, with where to take it
        self.assertEqual(s.tapped(other, theirs, now=2000.0)[0], "wait")
        got = s.tapped(other, theirs, since=2000.0, now=2000.0 + s.WAIT + 1)
        self.assertEqual(got[0], "down")
        self.assertIn("start command did not bring it up", got[1])
        self.assertIn(f"ask {board.name_of(other)}'s agent", got[1])
        alive.discard(8766)                                # no command given: nothing to run
        got = s.tapped(self.root, mine, now=3000.0)
        self.assertEqual((got[0], ran), ("down", [5000, 5000]))
        self.assertIn("no command to start it", got[1])
        self.assertEqual([n for r in (self.root, other) for n in board.notes(r) if not n.get("onboarding")], [],
                         "no agent is told: none has a part in it")
        s.add(self.root, 8767)                             # two sites, and an address that is neither
        self.assertIn("several sites", s.tapped(self.root, "https://colony.tail1.ts.net:8500/")[1])
        s.add(other, 5000)                                 # served again: the command is kept; "" forgets it
        self.assertEqual(s.records()[str(other.resolve())], [{"port": 5000, "https": 8444, "start": "run-it"}])
        s.add(other, 5000, start="")
        self.assertEqual(s.records()[str(other.resolve())], [{"port": 5000, "https": 8444}])
        # over HTTP: sent on; then a page that asks again while it starts; then why it cannot open
        s.add(other, 5000, start="run-it")
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), board.Handler)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)

        class Stay(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *a, **k):
                return None
        ask = lambda path: urllib.request.build_opener(Stay).open(f"http://127.0.0.1:{httpd.server_address[1]}{path}")
        link = opener.address(1, theirs + "pos")
        alive.add(5000)
        with self.assertRaises(urllib.error.HTTPError) as sent:
            ask(link)
        self.assertEqual((sent.exception.code, sent.exception.headers["Location"]), (303, theirs + "pos"))
        alive.discard(5000)
        s._started.clear()
        page = ask(link).read().decode()
        self.assertIn("Colony is starting it", page)
        self.assertRegex(page, r"http-equiv='refresh' content='2;url=/open\?n=bookflow&amp;u=[^']+&amp;w=\d+'")
        with self.assertRaises(urllib.error.HTTPError) as down:
            ask(opener.address(0, mine))
        self.assertEqual(down.exception.code, 503)
        self.assertIn("no command to start it", down.exception.read().decode())

    def test_the_board_itself_is_served_at_443_while_remote_access_is_on(self):
        self.assertIsNone(self.serving.ensure_board(8791), "remote access off: nothing served")
        board.set_setting("tailscale", "colony.tail1.ts.net")
        self.assertEqual(self.serving.ensure_board(8791), "https://colony.tail1.ts.net/")
        self.assertEqual(self.now, {443: 8791})
        self.serving.ensure_board(8791)
        self.assertEqual([c for c in self.calls if c[0] == "serve"], [("serve", 443, 8791)], "once")
        self.assertEqual(self.serving.ensure_board(8795), "https://colony.tail1.ts.net/", "its own port moved: followed")
        self.assertEqual(self.now, {443: 8795})

    def test_something_of_the_persons_own_at_443_stays_and_doctor_says_so(self):
        board.set_setting("tailscale", "colony.tail1.ts.net")
        self.now[443] = 8123                              # their own, served before colony
        self.assertIsNone(self.serving.ensure_board(8791))
        self.assertEqual(self.now, {443: 8123})
        self.assertIn("port 8123; colony leaves it", self.serving.trouble)
        del self.now[443]
        with patch.object(self.ts, "serve", return_value="Access denied: serve config denied"):
            self.assertIsNone(self.serving.ensure_board(8791))
        self.assertEqual(self.serving.trouble, "Access denied: serve config denied", "Tailscale's own reason, kept")
        self.assertEqual(self.serving.ensure_board(8791), "https://colony.tail1.ts.net/")
        self.assertEqual(self.serving.trouble, "")

    def test_certificates_turned_on_while_the_board_runs_are_taken_up_with_no_restart(self):
        board.set_setting("tailscale", "colony.tail1.ts.net")
        self.certs, looks = False, []

        def later(_):
            looks.append(dict(self.now))
            self.certs = True                             # the person tapped Enable meanwhile
            if len(looks) == 2:
                raise SystemExit
        with patch.object(self.serving.time, "sleep", side_effect=later), self.assertRaises(SystemExit):
            self.serving.keep(8791)
        self.assertEqual(looks, [{}, {443: 8791}], "served at the next look")

    def test_the_live_console_uses_a_secure_socket_on_an_https_page(self):
        import inspect
        self.assertIn("location.protocol === 'https:' ? 'wss' : 'ws'", inspect.getsource(console))


class ConsoleTest(BoardBase):
    def serve(self):
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), board.Handler)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        return self.httpd.server_address[1]

    def tearDown(self):
        console.stop(self.root)
        if hasattr(self, "httpd"):
            self.httpd.shutdown()
            self.httpd.server_close()
        super().tearDown()

    def handshake(self, port, origin, token):
        s = socket.create_connection(("127.0.0.1", port))
        key = base64.b64encode(os.urandom(16)).decode()
        s.sendall((f"GET /console/ws?p=0&t={token} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nUpgrade: websocket\r\n"
                   f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n"
                   f"Origin: {origin}\r\n\r\n").encode())
        return s, s.recv(4096).decode(errors="replace")

    def test_the_console_answers_only_this_page_with_its_token(self):
        board.track(self.root)
        port = self.serve()
        _, head = self.handshake(port, "http://evil.example", console.token())
        self.assertIn("403", head.splitlines()[0])
        _, head = self.handshake(port, f"http://127.0.0.1:{port}", "wrong")
        self.assertIn("403", head.splitlines()[0])
        self.assertFalse(console.live(self.root), "a refused connection starts nothing")

    def test_the_console_bridges_to_the_projects_own_session_and_outlives_the_browser(self):
        board.track(self.root)
        console.COMMAND = "cat"
        port = self.serve()
        s, head = self.handshake(port, f"http://127.0.0.1:{port}", console.token())
        self.assertTrue(head.startswith("HTTP/1.1 101"), "WebKit, so every iPhone browser, refuses anything else")
        s.settimeout(5)
        s.recv(65536)                       # tmux's first screen: attached, so what is typed reaches the session
        time.sleep(0.3)
        msg = json.dumps({"i": "hello board\r"}).encode()
        mask = os.urandom(4)
        s.sendall(bytes([0x81, 0x80 | len(msg)]) + mask + bytes(c ^ mask[i % 4] for i, c in enumerate(msg)))
        seen, deadline = b"", time.time() + 10
        while b"hello board" not in seen and time.time() < deadline:
            s.settimeout(1)
            try:
                seen += s.recv(65536)
            except socket.timeout:
                pass
        self.assertIn(b"hello board", seen)
        s.close()
        time.sleep(0.5)
        self.assertTrue(console.live(self.root), "closing the browser detaches; the session keeps running")
        self.assertIn("sdot idle", board.sidebar(board.registry(), 0))
        history = urllib.request.urlopen(f"http://127.0.0.1:{port}/console/text?p=0").read().decode()
        self.assertIn("hello board", history, "the session's history as plain text, to scroll and copy on a phone")
        page = urllib.request.urlopen(f"http://127.0.0.1:{port}/?p=0&view=console").read().decode()
        self.assertIn(">Select<", page)
        self.assertIn("touchmove", page, "a finger swipe scrolls the live console")
        self.assertNotIn("data-k='ctrlc'", page, "on a phone Ctrl-C quits Claude Code; it doesn't copy")
        self.assertIn("data-k='enter'>Send<", page)
        self.assertNotIn("id='exit'", page, "the tabs and chips stay on screen: no Exit")


    def test_a_cli_drawing_inline_scrolls_by_swipe_in_tmux_and_any_key_or_the_arrow_returns_to_the_live_screen(self):
        board.track(self.root)
        console.COMMAND = "seq 1 400; cat"
        port = self.serve()
        prov = type(providers.of(self.root))
        with patch.object(prov, "scrolls_in_tmux", True, create=True):
            s, head = self.handshake(port, f"http://127.0.0.1:{port}", console.token())
            s.settimeout(5)
            s.recv(65536)
            time.sleep(0.5)
            name = console.session_name(self.root)
            mode = lambda: subprocess.run(["tmux", "display", "-p", "-t", name, "#{pane_in_mode}"],
                                          capture_output=True, text=True).stdout.strip()

            def frame(m):
                msg, mask = json.dumps(m).encode(), os.urandom(4)
                s.sendall(bytes([0x81, 0x80 | len(msg)]) + mask + bytes(c ^ mask[i % 4] for i, c in enumerate(msg)))
                time.sleep(0.5)
            frame({"i": "\x1b[<64;40;12M" * 6})
            self.assertEqual(mode(), "1", "a swipe up scrolls tmux's copy of its history")
            frame({"i": "x"})
            self.assertEqual(mode(), "0", "a key goes to the program, on the live screen")
            frame({"i": "\x1b[<64;40;12M" * 6})
            frame({"live": 1})
            self.assertEqual(mode(), "0", "the arrow brings the latest back, however far up")
            frame({"i": "\x1b[<64;40;12M" * 6})
            console.press(name, ["Enter"])
            self.assertEqual(mode(), "0", "what the board types never lands in the scrolling")
            s.close()


class TranscriptReadersTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    @contextmanager
    def streaming_only(self, path):
        """Reject whole-file reads without needing a real project's enormous transcript."""
        builtin_open, path_open = open, Path.open
        reads = []

        class Stream:
            def __init__(self, fh):
                self.fh = fh

            def __enter__(self):
                return self

            def __exit__(self, *args):
                self.fh.close()

            def __getattr__(self, name):
                return getattr(self.fh, name)

            def read(self, size=-1):
                if not 0 <= size <= 300_001:
                    raise AssertionError("transcripts must be read in bounded pieces")
                return self.fh.read(size)

            def readline(self, size=-1):
                if not 0 <= size <= 300_001:
                    raise AssertionError("even a single transcript row must be read in bounded pieces")
                line = self.fh.readline(size)
                if line:
                    reads.append(len(line))
                return line

            def readlines(self, *args):
                raise AssertionError("transcript rows must not be collected all at once")

            def __iter__(self):
                return self

            def __next__(self):
                raise AssertionError("iteration can allocate an unbounded transcript row")

        def wrap(fh, name):
            return Stream(fh) if isinstance(name, (str, Path)) and Path(name) == path else fh

        with patch("builtins.open", side_effect=lambda name, *a, **kw: wrap(builtin_open(name, *a, **kw), name)), \
                patch.object(Path, "open", lambda name, *a, **kw: wrap(path_open(name, *a, **kw), name)):
            yield reads

    def test_claude_last_turn_streams_history_and_keeps_its_prose_and_identity(self):
        path = self.root / "claude.jsonl"
        row = lambda **e: json.dumps(e) + "\n"
        text = lambda s: {"type": "text", "text": s}
        with path.open("w") as fh:
            fh.write(row(type="user", message={"content": "Old request"}))
            fh.write(row(type="assistant", uuid="old", message={"content": [text("Old answer")]}))
            # Tool output can dominate a transcript; keep it on disk and generate one modest row at a time.
            for _ in range(128):
                fh.write(row(type="user", message={"content": [{"type": "tool_result", "content": "x" * 16384}]}))
            fh.write(row(type="user", message={"content": [text("New request")]}))
            fh.write(row(type="assistant", uuid="first", message={"content": [text("First"), text("part")]}))
            fh.write('{"type":"user","message":{"content":[{"type":"tool_result","content":"')
            for _ in range(32):
                fh.write("x" * 16384)
            fh.write('"}]}}\n')
            fh.write(row(type="user", message={"content": [{"type": "tool_result", "content": "done"}]}))
            fh.write(row(type="assistant", uuid="tool", message={"content": [{"type": "tool_use"}]}))
            # A complete JSON object without a newline was also visible to the original turn reader.
            fh.write(row(type="assistant", uuid="last", message={"content": [text("Final café")]}).rstrip("\n"))
        with self.streaming_only(path) as reads:
            self.assertEqual(providers.ClaudeCode._turn(path), ("last", ["First\npart", "Final café"]))
        self.assertGreater(len(reads), 128)
        with path.open("a") as fh:
            fh.write('\n{"type":"assistant","message":')
        with self.streaming_only(path):
            self.assertEqual(providers.ClaudeCode._turn(path), ("last", ["First\npart", "Final café"]))

    def test_claude_work_time_streams_and_retries_only_the_unfinished_row(self):
        home = self.root / "claudehome"
        folder = home / "projects" / re.sub(r"[^A-Za-z0-9-]", "-", str(self.root.resolve()))
        folder.mkdir(parents=True)
        path = folder / "session.jsonl"
        row = lambda kind, stamp: json.dumps({"type": kind, "timestamp": stamp, "message": {"content": "café"}}) + "\n"
        start = row("user", "2026-10-29T10:00:00Z")
        later = row("assistant", "2026-10-29T10:00:20Z")
        ended = json.dumps({"type": "system", "subtype": "turn_duration", "durationMs": 35000})
        path.write_text(start + later + "bad JSON\n" + ended)
        claude = providers.get("claude")
        with patch.object(type(claude), "config_home", return_value=home), \
                patch.object(type(claude), "_turns", {}), patch.object(board, "workdir", return_value=self.root):
            complete = len((start + later + "bad JSON\n").encode())
            with self.streaming_only(path):
                self.assertEqual(claude.active_seconds(self.root), 20)
                self.assertEqual(claude._turns[path][0], complete)
            with path.open("a") as fh:
                fh.write("\n")
            with self.streaming_only(path) as reads:
                self.assertEqual(claude.active_seconds(self.root), 35)
                self.assertEqual(reads, [len(ended.encode()) + 1])
                self.assertEqual(claude.active_seconds(self.root), 35)
                self.assertEqual(len(reads), 1, "an unchanged transcript is not read again")
            path.write_text(start)
            with self.streaming_only(path):
                self.assertEqual(claude.active_seconds(self.root), 0, "a truncated transcript starts afresh")
                self.assertEqual(claude._turns[path][0], len(start.encode()))
            with path.open("a") as fh:
                fh.write('{"type":"user","message":{"content":[{"type":"tool_result","content":"')
                for _ in range(32):
                    fh.write("x" * 16384)
            with self.streaming_only(path) as reads:
                self.assertEqual(claude.active_seconds(self.root), 0)
                self.assertEqual(claude._turns[path][0], len(start.encode()), "an oversized unfinished row also waits")
                self.assertGreater(len(reads), 1, "oversized rows are drained in bounded pieces")
            with path.open("a") as fh:
                # Claude's own timestamp is last; a tool result can also contain an earlier nested timestamp.
                fh.write('","timestamp":"2026-10-29T09:00:00Z"}]},"timestamp": "2026-10-29T10:00:10Z"}\n')
            with self.streaming_only(path):
                self.assertEqual(claude.active_seconds(self.root), 10, "an oversized final row still advances open work")
                self.assertEqual(claude._turns[path][0], path.stat().st_size)
            with path.open("a") as fh:
                fh.write(later)
            with self.streaming_only(path):
                self.assertEqual(claude.active_seconds(self.root), 20)
                self.assertEqual(claude._turns[path][0], path.stat().st_size)

    def test_codex_work_time_streams_and_preserves_open_turn_and_completed_ids(self):
        path = self.root / "codex.jsonl"
        stamp = lambda t: time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(t))
        event = lambda t, kind, **kw: json.dumps({"timestamp": stamp(t), "type": "event_msg", "payload": dict(type=kind, **kw)}) + "\n"
        item = lambda t: json.dumps({"timestamp": stamp(t), "type": "response_item", "payload": {"text": "café"}}) + "\n"
        prefix = (event(1000, "task_started", turn_id="done") + event(1010, "task_complete", turn_id="done", duration_ms=10000)
                  + event(2000, "task_started", turn_id="open") + item(2020) + "bad JSON\n")
        end = event(2030, "turn_aborted", turn_id="open", started_at=2000, completed_at=2030)
        path.write_text(prefix + end.rstrip("\n"))
        codex = providers.get("codex")
        with patch.object(type(codex), "_worked_in", {}):
            with self.streaming_only(path):
                self.assertEqual(codex._worked(str(path)), ({"done": 10000}, ("open", 2000, 20)))
                self.assertEqual(codex._worked_in[str(path)][0], len(prefix.encode()))
            with path.open("a") as fh:
                fh.write("\n")
            with self.streaming_only(path) as reads:
                self.assertEqual(codex._worked(str(path)), ({"done": 10000, "open": 30000}, (None, 0, 0)))
                self.assertEqual(reads, [len(end.encode())])
                self.assertEqual(codex._worked(str(path)), ({"done": 10000, "open": 30000}, (None, 0, 0)))
                self.assertEqual(len(reads), 1, "an unchanged rollout is not read again")
            path.write_text(event(3000, "task_started", turn_id="new") + item(3015))
            with self.streaming_only(path):
                self.assertEqual(codex._worked(str(path)), ({}, ("new", 3000, 15)), "truncation drops old turn identities")
            complete = path.stat().st_size
            with path.open("a") as fh:
                fh.write('{"timestamp": "' + stamp(3018) + '","type":"response_item","payload":{"type":"function_call_output","output":"')
                for _ in range(32):
                    fh.write("x" * 16384)
            with self.streaming_only(path) as reads:
                self.assertEqual(codex._worked(str(path)), ({}, ("new", 3000, 15)))
                self.assertEqual(codex._worked_in[str(path)][0], complete, "an oversized unfinished row also waits")
                self.assertGreater(len(reads), 1)
            with path.open("a") as fh:
                fh.write('"}}\n')
            with self.streaming_only(path):
                self.assertEqual(codex._worked(str(path)), ({}, ("new", 3000, 18)), "an oversized final row still advances open work")
                self.assertEqual(codex._worked_in[str(path)][0], path.stat().st_size)
            with path.open("a") as fh:
                fh.write(item(3020))
            with self.streaming_only(path):
                self.assertEqual(codex._worked(str(path)), ({}, ("new", 3000, 20)))
                self.assertEqual(codex._worked_in[str(path)][0], path.stat().st_size)


class ChatTest(BoardBase):
    def test_a_claude_transcript_reads_as_turns_with_its_work_folded_between_its_prose(self):
        from colony import chat
        lines = [
            {"type": "user", "message": {"content": "Make the tabs bigger"}, "timestamp": "2026-10-19T10:00:00Z"},
            {"type": "user", "isMeta": True, "message": {"content": "hook context"}, "timestamp": "2026-10-19T10:00:00Z"},
            {"type": "assistant", "message": {"content": [{"type": "text", "text": "Looking at the CSS first:"},
                                                          {"type": "tool_use", "name": "Bash", "input": {"command": "grep tabs", "description": "Find the tab rules"}}]}},
            {"type": "user", "message": {"content": [{"type": "tool_result", "content": "..."}]}},
            {"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Edit", "input": {"file_path": "/x/board.py"}}]}},
            {"type": "assistant", "message": {"content": [{"type": "text", "text": "Done: **bigger** tabs."}]}},
            {"type": "user", "message": {"content": "[colony] You have mail.\nfrom plants"}, "timestamp": "2026-10-19T10:05:00Z"},
        ]
        path = Path(self.tmp.name) / "t.jsonl"
        path.write_text("\n".join(json.dumps(l) for l in lines))
        turns = chat.turns(chat.events("claude", path))
        self.assertEqual([(t["from"], t["text"][:20]) for t in turns], [("you", "Make the tabs bigger"), ("colony", "[colony] You have ma")])
        self.assertEqual([k for k, _ in turns[0]["items"]], ["say", "step", "step", "say"], "hooks' context and tool results stay out")
        self.assertEqual(chat.worked(["Bash(Find the tab rules)", "Edit(/x/board.py)"]), "Ran 1 command, edited 1 file")
        # what the console shows the person as updates on the work is what was said to them, though kept as thinking
        path.write_text("\n".join(json.dumps(l) for l in [
            {"type": "user", "message": {"content": "Rename it"}, "timestamp": "2026-10-19T10:00:00Z"},
            {"type": "assistant", "thinkingDisplay": "updates", "message": {"content": [{"type": "thinking", "thinking": "Renaming it to Cancel now."}]}},
            {"type": "assistant", "message": {"content": [{"type": "thinking", "thinking": "private reasoning"}]}}]))
        self.assertEqual(chat.turns(chat.events("claude", path))[0]["items"], [("say", "Renaming it to Cancel now.")])

    def test_time_at_work_leaves_out_a_session_resumed_days_later(self):
        import os, re
        from unittest import mock
        from colony import providers
        home = Path(self.tmp.name) / "claudehome"
        folder = home / "projects" / re.sub(r"[^A-Za-z0-9-]", "-", str(board.workdir(self.root).resolve()))
        folder.mkdir(parents=True)
        at = lambda s: f"2026-08-{s}Z"
        (folder / "s.jsonl").write_text("\n".join(json.dumps(l) for l in [
            {"type": "user", "message": {"content": "Go"}, "timestamp": at("21T04:00:00")},
            {"type": "system", "subtype": "turn_duration", "durationMs": 60000, "timestamp": at("21T04:01:00")},
            {"type": "user", "message": {"content": "<command-name>/rename</command-name>"}, "timestamp": at("21T04:03:00")},
            {"type": "assistant", "message": {"content": "No response requested."}, "timestamp": at("21T04:03:30")},
            {"type": "queue-operation", "timestamp": at("27T00:00:00")},
            {"type": "assistant", "message": {"content": "Back, eleven days on"}, "timestamp": at("31T09:00:00")},
            {"type": "user", "message": {"content": [{"type": "tool_result"}]}, "timestamp": at("31T09:00:20")}]) + "\n")
        prov = providers.of(self.root)
        with mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(home)}):
            prov._turns.clear()
            self.assertEqual(prov.active_seconds(self.root), 60 + 30 + 20, "the closed turn, then only the open one's own stretches")
        prov._turns.clear()

    def test_pictures_and_files_in_the_project_show_in_the_chat_and_nothing_outside_it(self):
        board.track(self.root)
        shot = self.root / ".board" / "uploads" / "gap.png"
        shot.parent.mkdir(parents=True, exist_ok=True)
        shot.write_bytes(b"\x89PNG")
        (self.root / "report.pdf").write_bytes(b"%PDF")
        said = board.chat_prose(f"See ![the gap]({shot}) and [the report]({self.root}/report.pdf), not ![this](/etc/hostname)", 0, self.root)
        self.assertIn("<img src='/open?n=plants&f=.board/uploads/gap.png'", html.unescape(said), "through the opener, as every file link (R126)")
        self.assertIn("href='/open?n=plants&f=report.pdf' target='_blank' rel='noopener'>📄 the report</a>", html.unescape(said))
        self.assertIn("![this](/etc/hostname)", said, "outside the project: left as words")
        self.assertIsNone(board.chat_file(0, self.root, "../../etc/hostname"))
        self.assertIsNone(board.chat_file(0, self.root, "/etc/hostname"))
        self.assertTrue(board.chat_file(0, self.root, str(self.root / "report.pdf")))
        self.assertIn("LASTPAGE", board.shell.__code__.co_names, "reopened, the board comes back to the last page")
        page = board.shell(board.registry(), 0, "")
        self.assertIn("translateY(", page, "the phone's tab bar is moved to the bottom where an iPhone leaves it floating")
        self.assertIn("gap > 60 && gap < innerHeight", page, "a keyboard's worth, never more than a screen")
        # the phone went on reporting the keyboard's room after it went down: with no box to type in, all sits at the foot
        self.assertIn("gap > 60 && gap < innerHeight && keyed()", page)
        self.assertIn("const plain = !v || !keyed ||", page)
        # the message box sized only while shown (a fresh load shut it on its "Message"), its files let go with a small ×
        self.assertIn("const grow = () => { if (gc.hidden) return;", page)
        self.assertIn("else requestAnimationFrame(() => grow())", page)
        self.assertIn("x.addEventListener('click', () => { gfile.value = ''; chosen(); }); gfiles.append(n, x);", page)
        # whether the page follows what is read is the person's switch (R161): no clock, no wait after a touch
        self.assertIn("const following = () => mode() !== 'audio' && followOn();", page)
        self.assertNotIn("followGrace", page); self.assertNotIn("remaining()", page + board.CHAT)
        # a tap on the player's own controls (Skip) leaves a scroll the reading began alone
        self.assertIn("if (ev.target && ev.target.closest && ev.target.closest('#cplayer')) return;", page)
        self.assertIn("<body data-project='plants'>", page, "a project's page says whose it is, by name")
        self.assertIn("'page:' + proj", page, "each project's last page is kept, and going to it goes back there")

    def test_the_board_answers_only_at_this_machines_own_addresses_and_names(self):
        for host in ("127.0.0.1:8765", "localhost:8765", "[::1]:8765", "100.101.1.2:8765", ""):
            self.assertTrue(board.own_host(host), host)
        self.assertFalse(board.own_host("attacker.invalid:8765"), "a name pointed here from elsewhere (DNS rebinding)")
        self.assertFalse(board.own_host("evil.localhost"))

    def test_every_project_reads_in_the_colonys_voice_unless_one_was_chosen_for_it(self):
        other = Path(self.tmp.name) / "photonic"
        self.assertEqual(board.voice_of(0, self.root), ("am_echo", False), "Echo out of the box")
        board.choose_voice(0, self.root, "bf_emma")
        self.assertEqual(board.voice_of(0, self.root), ("bf_emma", True), "a voice chosen is the project's own")
        self.assertEqual(board.voice_of(1, other), ("am_echo", False), "and changes no other project's")
        board.default_voice("bm_george")
        self.assertEqual(board.voice_of(1, other), ("bm_george", False), "the rest follow the colony's voice (Settings)")
        self.assertEqual(board.voice_of(0, self.root), ("bf_emma", True), "one of its own stays")
        self.assertEqual(board.choose_voice(0, self.root, ""), ("bm_george", False), "Default: it follows the colony's again")
        self.assertIn("<option value='' selected>Default (George)</option>", board.voice_choices(), "Default first, named")
        self.assertIn("<option value='bf_emma' selected>", board.voice_choices("bf_emma"))
        with self.assertRaises(ValueError):
            board.choose_voice(0, self.root, "nobody")
        with self.assertRaises(ValueError):
            board.default_voice("nobody")

    def test_a_message_can_answer_one_of_the_agents_replies_by_its_first_words(self):
        # the person: "a reply to this button at the bottom of a message block that sends to the agent, a small and
        # simple reference to at least the first few words of that message block with a specification that it is a
        # reply to that and then ... above the message box ... replying to it may be the first word or two"
        from colony import chat, context
        evs = [("you", "How did the night go?", "2026-10-28T17:00:00Z"),
               ("say", "So what were the problems with the trial servers? Three were left running.", "2026-10-28T17:00:05Z"),
               ("you", '(Replying to: "So what were the problems with the trial…")\nStop the second one', "2026-10-28T17:01:00Z")]
        with patch.object(context, "session", return_value={"provider": "claude", "path": str(self.root / "t.jsonl")}), \
                patch.object(chat, "events", return_value=evs):
            feed = board.chat_feed("0", self.root)
        self.assertIn("<button class='reply' data-t='2026-10-28T17:00:00Z' aria-label='Reply to this'>", feed, "under the reply")
        self.assertIn("<div class='msg you'><div class='re'>↩ So what were the problems with the trial…</div>Stop the second one", feed)
        self.assertNotIn("(Replying to:", feed, "the reference shows as a small line, not as typed")
        self.assertTrue(board.REPLY.match(evs[2][1]))
        with patch.object(context, "session", return_value=None):
            self.assertIn("<div class='replying' hidden><span></span><button type='button' class='unreply'",
                          board.chat_page("0", self.root), "above the box, hidden till a reply is chosen")
        self.assertIn("body.set('text', '(Replying to: \"' + replyTo + '\")\\n' + text);", board.CHAT, "its first words go with it")
        self.assertIn("'Replying to “' + firstWords(text, 2) + '”'", board.CHAT, "above the box: a word or two")
        self.assertIn("if (r && r.ok) { answering(''); mine.sent = Date.now(); return setTimeout(refresh, 600); }", board.CHAT,
                      "sent: it's done (and when, should it never reach the conversation)")
        # listening with text on, the player's box stands in for the page's (which is hidden): ↩ goes to the box shown,
        # and that box sends the reply's first words too
        self.assertIn("body.gcon #composer { display:none }", board.CSS)
        self.assertIn("const theirs = !!(P && P.reply && P.reply(key, said));", board.CHAT)
        self.assertIn("if (!theirs) { answering(said); ta.focus(); }", board.CHAT)
        self.assertIn("reply(key, text) { if (gc.hidden) return false;", board.PLAYER)
        self.assertIn("const sent = (re ? '(Replying to: \"' + re.words + '\")\\n' : '') + text;", board.PLAYER)
        self.assertIn("new URLSearchParams(Object.assign({text: sent, cc: keys}, dest))", board.PLAYER)

    def test_what_the_agent_needs_of_the_person_ends_the_chat_each_answered_in_place(self):
        board.track(self.root)
        from colony import hours
        board.add_gate(self.root, "Email or SMS first?", why="the reminder order", default="email first")
        feed = board.chat_feed("0", self.root)
        self.assertIn("Needs you · 1", feed)
        self.assertIn("action='/answer'", feed)
        self.assertIn("<span class='tag'>Recommended</span>email first</button>", feed, "the default, one tap away")
        self.assertIn("Something else, or a question…", feed)
        self.assertIn("name='reply' value='1'", feed, "typed in its box, the agent judges answer or question")
        g = board.add_gate(self.root, "Which pot?", options=["clay", "plastic"], recommended="plastic")
        feed = board.chat_feed("0", self.root)
        self.assertLess(feed.index("Recommended</span>plastic"), feed.index(">clay</button>"), "the recommended one first")
        with self.assertRaises(ValueError):
            board.add_gate(self.root, "Which pot?", options=["clay"], recommended="glass")
        self.assertIn("form[action=\"/answer\"]", board.CHAT, "answered from the chat, the page staying where it is")
        self.assertIn("'compositionstart', 'compositionupdate', 'compositionend'", board.PLAYER,
                      "composition in any message box is tracked until it ends")
        self.assertIn("if (document.hidden) away()", board.CHAT, "leaving the page, the box lets go of the keyboard")

    def test_the_project_at_work_leads_the_lists(self):
        board.track(self.root)
        other = Path(self.tmp.name) / "photonic"
        other.mkdir()
        board.track(other)
        board.woke(other)
        w = monitor.Watcher.__new__(monitor.Watcher)
        with patch.object(console, "snapshot", side_effect=lambda p, lines=1: {"state": "working" if Path(p) == self.root else "idle"}), \
                patch.object(board, "now", return_value="2099-01-01T00:00:00Z"):
            stir(w)
        order = lambda: [p.name for _, p, _ in board.arranged(board.projects(board.registry()), theirs=False)]
        self.assertEqual(order()[0], self.root.name)
        # both at work: each keeps the place it came in at, however long it goes on, ahead of one stirred since
        third = Path(self.tmp.name) / "kiln"
        third.mkdir()
        board.track(third)
        busy = {self.root, other}
        with patch.object(console, "snapshot", side_effect=lambda p, lines=1: {"state": "working" if Path(p) in busy else "idle"}), \
                patch.object(board, "now", return_value="2099-01-01T00:01:00Z"):
            stir(w)
        self.assertEqual(order()[:2], ["photonic", self.root.name], "the one that came in last leads")
        w2 = monitor.Watcher.__new__(monitor.Watcher)
        w2.at_work(third, True)
        self.assertIn(str(third.resolve()), board.at_work_now(), "seen by any watcher's look")
        w2.at_work(third, False)
        self.assertNotIn(str(third.resolve()), board.at_work_now())
        with patch.object(console, "snapshot", side_effect=lambda p, lines=1: {"state": "working" if Path(p) in busy else "idle"}), \
                patch.object(board, "now", return_value="2099-01-01T00:09:00Z"), patch.object(monitor.time, "time", return_value=time.time() + 600):
            stir(w)
        self.assertEqual(order()[:2], ["photonic", self.root.name], "minutes on, no leapfrogging")
        with patch.object(board, "now", return_value="2099-01-01T00:10:00Z"):
            board.woke(third)
        self.assertEqual(order()[:3], ["photonic", self.root.name, "kiln"], "stirred later but idle: behind the ones at work")
        # a nest moves whole, and a project in no nest moves alone: one stirring passes the nest, the rest stay behind it
        from colony import nest
        nest.join(self.root, "Pottery")
        nest.join(other, "Pottery")
        lone = Path(self.tmp.name) / "glaze"
        lone.mkdir()
        board.track(lone)
        with patch.object(board, "now", return_value="2098-01-01T00:00:00Z"):
            board.woke(lone)
        busy.clear()
        with patch.object(console, "snapshot", side_effect=lambda p, lines=1: {"state": "idle"}):
            stir(w)
        self.assertEqual(order(), ["kiln", "photonic", self.root.name, "glaze"], "kiln stirred last; the nest after it, whole")
        # at work as its dot shows it: an idle screen with background work running behind it counts (the person saw an
        # idle-looking box left of one whose dot was at work, its helpers and shells unseen by the order)
        behind = {"state": "idle", "lines": ["⏵⏵ bypass permissions on · 2 shells"], "activity": {"agents": []}}
        with patch.object(console, "snapshot", side_effect=lambda p, lines=1: behind if Path(p) == lone else {"state": "idle"}):
            stir(w)
        self.assertEqual(board.at_work_now(), {str(lone.resolve())})
        self.assertEqual(board.seen(behind)["state"], "working", "the same reading as its dot")

    def test_a_nest_renamed_keeps_its_projects_vision_and_standards_and_tells_them(self):
        from colony import nest
        other = Path(self.tmp.name) / "kiln"
        other.mkdir()
        board.track(self.root)
        board.track(other)
        nest.join(self.root, "Memory")
        nest.join(other, "Memory")
        nest.set_vision("Memory", "Agents that remember what matters.", "their words")
        nest.standard("Memory", "measure before adopting", "kiln")
        self.assertTrue(nest.rename("Memory", "Q Branch", "rename the nest Q Branch"))
        n = nest.nests()
        self.assertNotIn("Memory", n)
        self.assertEqual(nest.nest_of(other), "Q Branch")
        self.assertEqual(n["Q Branch"]["vision"], "Agents that remember what matters.")
        self.assertEqual(n["Q Branch"]["standards"][0]["words"], "measure before adopting")
        self.assertEqual(len(n["Q Branch"]["history"]), 1, "the vision's history goes with it")
        self.assertEqual(n["Q Branch"]["renamed"][0]["from"], "Memory")
        self.assertTrue(any("now called Q Branch" in x["text"] for x in board.notes(other)))
        with self.assertRaises(ValueError):
            nest.rename("Memory", "Other")
        self.assertFalse(nest.rename("Q Branch", "Q Branch"))

    def test_active_states_are_drawn_apart_and_the_band_orders_by_them_with_helpers_as_dots(self):
        # R136, the person: "maybe we just need more thourough animations for active states", "colored dots to indicate
        # helpers and subagents and their status", "right under the text newline in a box"
        kiln, glaze = Path(self.tmp.name) / "kiln", Path(self.tmp.name) / "glaze"
        for p in (kiln, glaze):
            p.mkdir()
        for p in (self.root, kiln, glaze):
            board.track(p)
        plist = board.projects()
        board.save_json(board.home() / "woke.json", {str(self.root.resolve()): "2026-10-30T09:00:00Z",
                                                     str(kiln.resolve()): "2026-10-30T10:00:00Z",
                                                     str(glaze.resolve()): "2026-10-30T11:00:00Z"})
        board.working_now([self.root, glaze], behind=[glaze])
        self.assertEqual(board.nav_order(plist), [["p", plist.index(p)] for p in (self.root, glaze, kiln)],
                         "mid-turn first, then background only, then idle, however lately each stirred")
        w = monitor.Watcher.__new__(monitor.Watcher)
        w.at_work(kiln, True, behind=True)
        self.assertIn(str(kiln.resolve()), board.at_work_now(behind=True))
        w.at_work(kiln, True)
        self.assertNotIn(str(kiln.resolve()), board.at_work_now(behind=True), "back mid-turn")
        board.working_now([])
        # the dot's classes
        self.assertEqual(board.dot({"state": "working", "behind": "2 helpers running"}), "working behind")
        self.assertEqual(board.dot({"state": "needs you"}), "needs-you")
        self.assertIn(".sdot.working.behind { border-style:dotted", board.CSS)
        self.assertIn("nav .proj:has(> .pname > .sdot.working:not(.behind))::after", board.CSS, "mid-turn: a stripe runs along the box")
        # helpers: a dot each, by tier; quiet once their tokens stand still a quarter hour; past six, +N
        board._HELPER_SEEN.clear()
        snap = lambda mins, toks: {"state": "idle", "helpers": [
            {"name": "colony-stepup", "what": "Hard part", "stats": f"{mins}m 0s · ↓ {toks}k tokens"},
            {"name": "bf-light", "what": "", "stats": f"{mins}m 0s · ↓ 3k tokens"},
            {"name": "general-purpose", "what": "", "stats": ""}]}
        t0 = time.time()
        with patch.object(board.time, "time", return_value=t0):
            dots = board.helper_dots(self.root, snap(5, 10))
        self.assertEqual([(d["tier"], d["quiet"]) for d in dots], [("stepup", False), ("chores", False), ("other", False)])
        self.assertEqual(dots[0]["title"], "colony-stepup · Hard part · 5m 0s · ↓ 10k tokens")
        with patch.object(board.time, "time", return_value=t0 + 16 * 60):
            dots = board.helper_dots(self.root, snap(21, 12))
        self.assertEqual([d["quiet"] for d in dots[:2]], [False, True], "the one whose tokens stood still is quiet")
        self.assertTrue(dots[1]["title"].endswith("quiet a while"))
        many = board.helper_html(0, [{"name": "h", "tier": "rote", "quiet": False, "title": "h"}] * 8)
        self.assertEqual(many.count("<i class='hd rote'"), 6)
        self.assertIn("<b class='hdmore'>+2</b>", many)
        # under the name in the band's box, in the list with its key, and in each poll
        side = board.sidebar(board.registry(), 0)
        self.assertRegex(side, r"</span></span><span class='hdots' data-p='\d+'></span><span class='sline'")
        self.assertIn("class='hdlegend'>Helpers:", side)
        self.assertIn("nav .navrow .proj { flex-direction:column", board.CSS)
        self.assertIn("helpers", json.loads(board.status_payload(board.registry(), plist))["projects"][0])
        self.assertIn("document.querySelectorAll(`.hdots[data-p=\"${i}\"]`)", board.POLL)
        # a project's Settings, opened, scrolls clear of what floats at the foot
        self.assertIn(".psettings .panel::after { content:''; position:absolute; left:0; right:0; top:100%; height:calc(var(--stk, 64px) + 24px)", board.CSS)

    def test_the_band_is_each_project_alone_by_activity_with_a_list_sorted_three_ways(self):
        # R135, the person: "a button that pops up an organized list of all projects ... a solid bar across the screen
        # with clean corner boxes (not pills) ... In this visualization though the nest isn't shown"
        from colony import nest
        kiln, glaze = Path(self.tmp.name) / "kiln", Path(self.tmp.name) / "glaze"
        for p in (kiln, glaze):
            p.mkdir()
        for p in (self.root, kiln, glaze):
            board.track(p)
        nest.join(self.root, "Pottery")
        nest.join(kiln, "Pottery")
        plist = board.projects()
        board.save_json(board.home() / "woke.json", {str(kiln.resolve()): "2026-10-30T10:00:00Z",
                                                     str(glaze.resolve()): "2026-10-30T11:00:00Z",
                                                     str(self.root.resolve()): "2026-10-30T09:00:00Z"})
        side = board.sidebar(board.registry(), -1)
        band = side[side.index("class='navrow'"):side.index("class='bandpop'")]
        names = re.findall(r"<span class='project-label'[^>]*>([\w-]+)</span>", band)
        self.assertEqual(names, ["glaze", "kiln", "plants"], "the last to stir at the left, a nest never moved as one")
        self.assertNotIn("nestchip", side)
        self.assertNotIn("nestgroup", band)
        self.assertEqual(board.nav_order(plist), [["p", plist.index(p)] for p in (glaze, kiln, self.root)])
        board.save_json(board.home() / "woke.json", {str(self.root.resolve()): "2026-10-31T09:00:00Z"})
        self.assertEqual(board.nav_order(plist)[0], ["p", plist.index(self.root)], "a project that stirs snaps in at the left")
        # the person: "if an active project goes idle it bumps below all active projects as well"
        board.working_now([self.root, kiln])
        self.assertEqual(board.nav_order(plist)[:2], [["p", plist.index(self.root)], ["p", plist.index(kiln)]])
        board.working_now([kiln])
        self.assertEqual(board.nav_order(plist)[:2], [["p", plist.index(kiln)], ["p", plist.index(self.root)]],
                         "gone idle, it falls behind every project still at work, however lately it stirred")
        board.working_now([])
        # the list: every project, its nest named, Recent first and the three sorts, the choice kept on the device
        listing = side[side.index("class='bandpop'"):]
        self.assertEqual(re.findall(r"data-name='([\w-]+)' data-nest='([^']*)'", listing),
                         [("glaze", ""), ("kiln", "Pottery"), ("plants", "Pottery")])
        for sort in ("data-s='recent' aria-pressed='false'>Recent", "data-s='nest' aria-pressed='false'>Nest A–Z",
                     "data-s='name' aria-pressed='false'>Project A–Z"):
            self.assertIn(sort, listing)
        self.assertIn("href='/projects'>All projects page ›", listing)
        self.assertIn("localStorage.setItem('bandsort'", board.CHIPS)
        self.assertIn("h.textContent = last || 'In no nest'", board.CHIPS)
        self.assertIn("bandRecent(st.recent)", board.POLL)
        self.assertEqual(json.loads(board.status_payload(board.registry(), plist))["recent"][0], plist.index(self.root),
                         "each poll brings the list's Recent order")
        self.assertNotIn("title='All projects'", side, "the list replaces the ☰ link")
        reg = board.registry()                                # pinned: still first, the person's own choice
        reg["settings"]["pinned_projects"] = [str(glaze.resolve())]
        board.save_registry(reg)
        self.assertEqual(board.nav_order(plist)[0], ["p", plist.index(glaze)])
        self.assertIn("class='proj pinchip", board.sidebar(board.registry(), -1))

    def test_a_project_has_a_colour_of_its_own_chosen_where_its_settings_are(self):
        board.track(self.root)
        self.assertIn("name='color' value='' checked", board.project_settings_form(0, {}), "the board's green, unchosen")
        self.assertIn("name='color' value='blue'", board.add_project_page(board.registry()), "chosen when it is added, too")
        board.project_settings(self.root, {"color": "blue"})
        page = board.render(board.registry(), 0, "")
        self.assertIn(":root { --accent:#2f5487 }", page, "its page in its colour")
        self.assertIn("style='--pc:#2f5487;--pcd:#93b4e0' href='/?n=plants'", board.sidebar(board.registry(), -1), "its chip too")
        with self.assertRaises(KeyError):
            board.project_settings(self.root, {"color": "chartreuse"})
        board.project_settings(self.root, {"color": ""})
        self.assertNotIn("--accent:#2f5487", board.render(board.registry(), 0, ""), "back to the board's own")
        self.assertGreaterEqual(len(board.PALETTE), 24, "a wide choice")
        self.assertIn("fetch('/project/color'", board.project_settings_form(0, {}, root=self.root), "a tap is the choice, no Save")

    def test_queued_messages_are_sent_now_or_taken_back_and_put_back_in_a_new_order(self):
        from colony import chat
        pressed, typed, box = [], [], ["second\nfirst"]
        with patch.object(console, "running", return_value=True), patch.object(console, "provider", return_value=providers.get("claude")), \
                patch.object(console, "unscroll"), patch.object(console, "drafting", side_effect=lambda n: bool(box[0])), \
                patch.object(console, "paste_into", side_effect=lambda n, m: typed.append(m) or True), \
                patch.object(console.subprocess, "run", side_effect=lambda a, **k: pressed.append(a[4:]) or box.__setitem__(0, box[0].rpartition("\n")[0])):
            self.assertTrue(console.queue("s", "now"))
            self.assertEqual(pressed[-2:], [["C-x"], ["C-s"]], "Claude Code's send-now")
            box[0] = "my own draft"
            self.assertFalse(console.queue("s", "back"), "over something half-typed: refused")
            box[0] = ""
            self.assertTrue(console.queue("s", "back"))
            box[0] = "second\nfirst"
            self.assertTrue(console.queue("s", "put", ["first", "second"]))
            self.assertEqual(typed, ["first", "second"], "cleared, then queued again in the new order")
        with patch.object(console, "running", return_value=True), patch.object(console, "provider", return_value=providers.get("codex")):
            self.assertFalse(console.queue("s", "now"), "a program without queue keys: none")
        path = Path(self.tmp.name) / "q.jsonl"
        path.write_text("\n".join(json.dumps(l) for l in [
            {"type": "user", "message": {"content": "go"}, "timestamp": "2026-10-20T10:00:00Z"},
            {"type": "queue-operation", "operation": "enqueue", "content": "one"},
            {"type": "queue-operation", "operation": "popAll", "content": "one"}]))
        self.assertEqual([t["from"] for t in chat.turns(chat.events("claude", path))], ["you"], "taken back: no longer queued")
        # a long message the program took as a paste: the person's words all the same, sent, taken mid-turn, or waiting
        wrap = lambda t: f'<pasted_content id="7">\n{t}\n</pasted_content id="7">'
        path.write_text("\n".join(json.dumps(l) for l in [
            {"type": "user", "message": {"content": "\n\n" + wrap("a long thought")}, "timestamp": "2026-10-20T10:00:00Z"},
            {"type": "queue-operation", "operation": "enqueue", "content": wrap("more of it")},
            {"type": "queue-operation", "operation": "remove", "content": wrap("more of it")},
            {"type": "attachment", "attachment": {"type": "queued_command", "prompt": wrap("more of it")}, "timestamp": "2026-10-20T10:01:00Z"},
            {"type": "queue-operation", "operation": "enqueue", "content": wrap("still waiting")}]))
        self.assertEqual([(t["from"], t["text"]) for t in chat.turns(chat.events("claude", path))],
                         [("you", "a long thought"), ("you", "more of it"), ("queued", "still waiting")])

    def test_a_mail_notice_opens_to_the_letters_it_brought(self):
        from colony import mail
        turns = [{"from": "colony", "text": "[colony] You have mail from another project in the colony.", "at": "2026-10-20T15:27:30.969Z", "items": []},
                 {"from": "you", "text": "thanks", "at": "2026-10-20T15:40:00Z", "items": []}]
        letters = [{"id": "m1", "from": "plants", "ask": True, "text": "Which pot?", "delivered_at": "2026-10-20T15:27:31Z"},
                   {"id": "m2", "from": "plants", "ask": False, "text": "Later news", "delivered_at": "2026-10-20T15:41:00Z"},
                   {"id": "m3", "from": "plants", "ask": False, "text": "Not yet handed over", "delivered_at": None}]
        with patch.object(mail, "inbox", return_value=letters):
            self.assertEqual(board.mail_by_turn(self.root, turns), {0: "plants asks:\nWhich pot?"},
                             "only what this notice brought: not a later letter, nor one still waiting")
        near = [{"from": "colony", "text": "[colony] You have mail.", "at": "2026-10-20T10:00:00Z", "items": []},
                {"from": "you", "text": "ok", "at": "2026-10-20T10:00:06Z", "items": []},
                {"from": "colony", "text": "[colony] You have mail.", "at": "2026-10-20T10:00:10Z", "items": []}]
        two = [dict(letters[0], delivered_at="2026-10-20T10:00:01Z"), dict(letters[1], delivered_at="2026-10-20T10:00:11Z")]
        with patch.object(mail, "inbox", return_value=two):
            self.assertEqual(board.mail_by_turn(self.root, near), {0: "plants asks:\nWhich pot?", 2: "plants writes:\nLater news"},
                             "notices close together: each letter once, under its own")
        self.assertIn("const body = new FormData(form)", board.CHAT, "sent at once: the box clears before the board answers")
        # the editor open on a phone: the floating message boxes and the player sat over it (the person's screenshot)
        self.assertIn("body:has(.qeditor) .gc, body:has(.qeditor) .composer, body:has(.qeditor) .cplayer, body:has(.qeditor) .toend "
                      "{ display:none }", board.CSS, "they step aside while the queue is edited")
        self.assertIn("if (editor) return;", board.CHAT, "a second tap on Edit doesn't take back what is already out")
        self.assertIn("held.hidden = true; placeBar();", board.CHAT, "an earlier refusal is cleared, and the bar goes with the editor open")

    def test_a_message_sent_mid_turn_shows_at_once_as_queued_then_where_the_agent_took_it_up(self):
        from colony import chat
        q = lambda op, text: {"type": "queue-operation", "operation": op, "timestamp": "2026-10-20T05:49:45Z", "content": text}
        lines = [{"type": "user", "message": {"content": "Build chat"}, "timestamp": "2026-10-20T05:40:00Z"},
                 q("enqueue", "Also it's slow"), q("enqueue", "<task-notification>x</task-notification>"), q("enqueue", "And one more")]
        path = Path(self.tmp.name) / "t.jsonl"
        path.write_text("\n".join(json.dumps(l) for l in lines))
        self.assertEqual([(t["from"], t["text"]) for t in chat.turns(chat.events("claude", path))][1:],
                         [("queued", "Also it's slow"), ("queued", "And one more")], "the person's, at once; a notice isn't theirs")
        lines += [q("remove", "Also it's slow"), {"type": "attachment", "timestamp": "2026-10-20T05:49:50Z", "attachment": {
            "type": "queued_command", "prompt": "Also it's slow", "origin": {"kind": "human"}}}]
        path.write_text("\n".join(json.dumps(l) for l in lines))
        self.assertEqual([(t["from"], t["text"]) for t in chat.turns(chat.events("claude", path))][1:],
                         [("you", "Also it's slow"), ("queued", "And one more")], "taken up within the turn: where it landed")

    def test_a_photo_or_file_goes_with_a_chat_message_and_what_runs_behind_shows(self):
        from colony import chat
        board.track(self.root)
        from http.server import ThreadingHTTPServer
        server = ThreadingHTTPServer(("127.0.0.1", 0), board.Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        host = f"127.0.0.1:{server.server_address[1]}"
        body = (b"--B\r\nContent-Disposition: form-data; name=\"p\"\r\n\r\n0\r\n"
                b"--B\r\nContent-Disposition: form-data; name=\"text\"\r\n\r\nsee this\r\n"
                b"--B\r\nContent-Disposition: form-data; name=\"file\"; filename=\"shot.png\"\r\nContent-Type: image/png\r\n\r\nPNGDATA\r\n"
                b"--B\r\nContent-Disposition: form-data; name=\"file\"; filename=\"notes.txt\"\r\nContent-Type: text/plain\r\n\r\nhi\r\n--B--\r\n")
        with patch.object(board.console, "ensure", return_value="s"), \
                patch.object(board.console, "paste_into", return_value=True) as pasted:
            r = urllib.request.urlopen(urllib.request.Request(f"http://{host}/chat/send", data=body, headers={
                "Host": host, "Origin": f"http://{host}", "Content-Type": "multipart/form-data; boundary=B"}))
            self.assertEqual(r.status, 204)
        sent = pasted.call_args[0][1]
        self.assertTrue(sent.startswith(f"Attached: {self.root}/.board/uploads/shot.png"), sent)
        self.assertIn(f"\nAttached: {self.root}/.board/uploads/notes.txt\n\nsee this", sent, "several files, each with its path")
        self.assertTrue(sent.endswith("\n\nsee this"))
        self.assertEqual((self.root / ".board" / "uploads" / "shot.png").read_bytes(), b"PNGDATA")
        self.assertEqual(chat.running(["  ⏵⏵ bypass permissions on · 1 shell · ← for agents"]), "1 shell running")
        # a decision's own box takes them too, and they come back with the question when it is asked again
        from colony import hours
        g = board.add_gate(self.root, "Which pot?")
        body = (b"--B\r\nContent-Disposition: form-data; name=\"p\"\r\n\r\n0\r\n"
                b"--B\r\nContent-Disposition: form-data; name=\"gate\"\r\n\r\n" + g["id"].encode() + b"\r\n"
                b"--B\r\nContent-Disposition: form-data; name=\"reply\"\r\n\r\n1\r\n"
                b"--B\r\nContent-Disposition: form-data; name=\"back\"\r\n\r\n/\r\n"
                b"--B\r\nContent-Disposition: form-data; name=\"text\"\r\n\r\nthis one?\r\n"
                b"--B\r\nContent-Disposition: form-data; name=\"file\"; filename=\"pot.png\"\r\nContent-Type: image/png\r\n\r\nPNG\r\n--B--\r\n")
        try:
            urllib.request.urlopen(urllib.request.Request(f"http://{host}/answer", data=body, headers={
                "Host": host, "Origin": f"http://{host}", "Content-Type": "multipart/form-data; boundary=B"}))
        except urllib.error.HTTPError:
            pass                                          # its redirect back to the page
        asked = next(n["anchor"]["asked"] for n in board.notes(self.root) if (n.get("anchor") or {}).get("asked"))
        self.assertEqual(asked, f"Attached: {self.root}/.board/uploads/pot.png\n\nthis one?")
        again = board.add_gate(self.root, "Which pot, this one?", reframes=g["id"], told="Yes, that one")
        shown = board.gate_body(self.root, 0, dict(again, answer=None, answered_at=None), "/")
        self.assertIn("You asked:</span> this one?</p><a class='shot'", shown, "the picture with the question")

    def test_a_tapped_answer_leaves_the_page_at_once_and_is_sent_behind_it(self):
        board.track(self.root)
        page = board.render(board.registry(), 0, "chat")
        self.assertIn("matches('button.choice')", page, "every page takes a tapped answer in place")
        self.assertIn("display:none !important", board.ANSWERS, "gone as the finger lifts, and through redraws")
        self.assertIn("redirect: 'manual'", board.ANSWERS, "sent is sent: the page it redirects to is never awaited")
        self.assertIn("redirect: 'manual'", board.CHAT, "a typed answer likewise")

    def test_replies_are_read_in_kokoros_voice_where_it_is_installed_and_the_phones_otherwise(self):
        from colony import voice
        board.track(self.root)
        page = board.render(board.registry(), 0, "chat")
        self.assertIn("data-voice='0'", page, "not installed: the phone's own voice")
        self.assertNotIn("id='kvoice'", page)
        self.assertIsNone(voice.speak("Hello there."))
        self.assertLess(page.index("window.colonyPlayer = {"), page.index("<nav"), "the player is there before the chat's script looks for it")
        self.assertIn("new MutationObserver(() => { mark(); relight(); P.poke(); })", board.CHAT,
                      "what lands in a chat has the board's player look at the line at once")
        self.assertIn("talk.pause()", board.PLAYER, "❚❚ beside ⏭ holds the reading, ▶ takes it up")
        self.assertIn("player.pause()", board.PLAYER)
        self.assertIn("said >= 2 && lead.split(' ').length >= 4", board.PLAYER,
                      "the first clip is two sentences: one alone left a hiccup before the second (the person)")
        asked = []

        def made(line):
            asked.append(line)
            Path(line["out"]).write_bytes(b"ID3mp3")
            return {"out": line["out"]}
        with patch.object(voice, "ready", return_value=True), patch.object(voice, "_ask", side_effect=made), \
                patch.object(voice, "warm"):
            page = board.render(board.registry(), 0, "chat")
            self.assertIn("data-voice='1'", page)
            self.assertIn("<option value='bm_george'>George</option>", page)
            first = voice.speak("Hello   there.", "bm_george")
            self.assertEqual(first.read_bytes(), b"ID3mp3")
            self.assertEqual(first.suffix, ".mp3", "a seventh of a WAV's size, quick to reach a phone")
            self.assertEqual(asked[0]["voice"], "bm_george")
            self.assertEqual(voice.speak("Hello there.", "bm_george"), first, "kept: the same words again come at once")
            self.assertEqual(len(asked), 1)
            self.assertEqual(voice.speak("Hi", "someone-else").name, voice.speak("Hi", "am_echo").name, "an unknown voice is Echo, the default")
            from http.server import ThreadingHTTPServer
            server = ThreadingHTTPServer(("127.0.0.1", 0), board.Handler)
            threading.Thread(target=server.serve_forever, daemon=True).start()
            self.addCleanup(server.shutdown)
            host = f"127.0.0.1:{server.server_address[1]}"
            url = f"http://{host}/voice?v=bm_george&t=Hello%20there."
            r = urllib.request.urlopen(urllib.request.Request(url, headers={"Host": host, "Range": "bytes=0-1"}))
            self.assertEqual((r.status, r.read(), r.headers["Content-Range"]), (206, b"ID", "bytes 0-1/6"),
                             "Safari plays audio only as byte ranges, each answered with just its part")
            r = urllib.request.urlopen(urllib.request.Request(url, headers={"Host": host}))
            self.assertEqual((r.status, r.read(), r.headers["Content-Type"]), (200, b"ID3mp3", "audio/mpeg"))

    def test_a_clip_is_never_handed_over_half_written(self):
        """The person, 2026-11-10: at high speeds a reading was cut off and went on to the next. The page asks for a
        clip twice when the listening catches the voice up (once ahead, once to play it), and the second ask took the
        file while the first was still writing it."""
        from colony import voice
        half, rest = threading.Event(), threading.Event()

        def ask(line):
            with open(line["out"], "wb") as fh:
                fh.write(b"ID3 first half ")
                fh.flush()
                half.set()
                rest.wait(10)
                fh.write(b"second half")
            return {}
        got = {}
        with patch.object(voice, "ready", return_value=True), patch.object(voice, "_ask", ask):
            first = threading.Thread(target=lambda: got.__setitem__("ahead", voice.speak("Caught up with.", "am_echo", ahead=True)), daemon=True)
            first.start()
            self.assertTrue(half.wait(10))
            second = threading.Thread(target=lambda: got.__setitem__("played", voice.speak("Caught up with.", "am_echo")), daemon=True)
            second.start()
            second.join(0.5)
            self.assertTrue(second.is_alive(), "it waits for the whole clip")
            self.assertIsNone(voice.speak("Caught up with.", "am_echo", gone=lambda: True), "and nothing half-made is there to take")
            rest.set()
            first.join(10), second.join(10)
        self.assertEqual({k: v.read_bytes() for k, v in got.items()},
                         {"ahead": b"ID3 first half second half", "played": b"ID3 first half second half"})
        self.assertFalse(list(got["ahead"].parent.glob("making-*")))

    def test_a_clip_skipped_past_isnt_made_and_the_one_listened_to_comes_first(self):
        """R150, the person's report of 2026-11-09: skipping past several left each skipped clip made in turn."""
        import socket
        from colony import voice
        made, going, free = [], threading.Event(), threading.Event()

        def ask(line):
            made.append(line["text"])
            if len(made) == 1:                        # the first holds the voice until the others are all in line
                going.set()
                free.wait(10)
            Path(line["out"]).write_bytes(b"ID3mp3")
            return {}

        def waiting(n):
            for _ in range(200):
                if len(voice._asks) >= n:
                    return True
                time.sleep(0.02)
            return False
        left, got = threading.Event(), {}

        def say(text, **how):
            t = threading.Thread(target=lambda: got.__setitem__(text, voice.speak(text, "am_echo", **how)), daemon=True)
            t.start()
            return t
        with patch.object(voice, "ready", return_value=True), patch.object(voice, "_ask", ask):
            threads = [say("Being made.")]
            self.assertTrue(going.wait(10))
            for n, (text, how) in enumerate([("Skipped past.", dict(gone=left.is_set)), ("Listened to earlier.", {}),
                                             ("Made ahead.", dict(ahead=True)), ("Listened to now.", {})], 1):
                threads.append(say(text, **how))
                self.assertTrue(waiting(n), text)
            left.set()                                # the page dropped its ask for the one skipped past
            threads[1].join(10)
            self.assertIsNone(got["Skipped past."])
            free.set()
            for t in threads:
                t.join(10)
            self.assertEqual(made, ["Being made.", "Listened to now.", "Listened to earlier.", "Made ahead."],
                             "the newest one listened to first, the one made ahead last, the skipped one never")
            self.assertEqual((voice._asks, voice._serving), ([], []))
            # over the wire: a page that closes its ask while it waits for the voice is seen to have left
            from http.server import ThreadingHTTPServer
            server = ThreadingHTTPServer(("127.0.0.1", 0), board.Handler)
            threading.Thread(target=server.serve_forever, daemon=True).start()
            self.addCleanup(server.shutdown)
            host = f"127.0.0.1:{server.server_address[1]}"
            seen = {}

            def standin(text, v, ahead=False, gone=None):
                seen["ahead"], seen["open"] = ahead, gone()
                client.close()
                for _ in range(200):
                    if gone():
                        break
                    time.sleep(0.02)
                seen["closed"] = gone()
                seen["done"] = True
            with patch.object(voice, "speak", standin):
                client = socket.create_connection(server.server_address)
                client.sendall(f"GET /voice?v=am_echo&t=Hello&pre=1 HTTP/1.1\r\nHost: {host}\r\n\r\n".encode())
                for _ in range(200):
                    if seen.get("done"):
                        break
                    time.sleep(0.02)
            self.assertEqual(seen, {"ahead": True, "open": False, "closed": True, "done": True})
        js = board.player_js()
        self.assertIn("letGoStale();", js, "a move drops the asks the new place has no use for")
        self.assertIn("make(next[0], next[1], true)", js, "a clip made ahead says so")
        self.assertIn("const comesAfter = (n) => ' · ' + (n ? n + ' more' : 'last one');", js,
                      "the bar counts the replies after the one being read, not a place in a total")
        self.assertNotIn("' of ' + rerun.total", js)

    def test_the_players_script_parses(self):
        """A name declared twice stops the whole player loading, and nothing else here runs its script (2026-11-09)."""
        node = shutil.which("node")
        if not node:
            self.skipTest("no node here to parse it")
        with tempfile.TemporaryDirectory() as d:
            # Chat's and the thumb button's too: one escape lost in an edit stopped all of Chat (2026-11-20, caught
            # only by a browser test, which the suite skips)
            for name, script in (("player.js", board.player_js()), ("answers.js", board.ANSWERS), ("chat.js", board.CHAT),
                                 ("thumb.js", board.THUMB.replace("@AIM@", '""'))):
                f = Path(d) / name
                f.write_text(script)
                r = subprocess.run([node, "--check", str(f)], capture_output=True, text=True)
                self.assertEqual(r.returncode, 0, name + ": " + r.stderr[:600])

    def test_each_voices_sample_is_made_once_and_kept_for_good(self):
        from colony import voice
        made = []

        def ask(line):
            made.append(line["text"])
            Path(line["out"]).write_bytes(b"ID3mp3")
            return {}
        with patch.object(voice, "ready", return_value=True), patch.object(voice, "_ask", ask), patch.object(voice, "KEEP", 1):
            voice.make_samples()
            self.assertEqual(len(made), len(voice.VOICES), "every voice's, once")
            self.assertTrue(made[0].startswith(voice.VOICES[0][1] + ". Here's how I sound."), "its name first")
            for n in range(3):
                voice.speak(f"Reply number {n}.", "am_echo")      # the kept clips turn over; the samples stay
            self.assertEqual(len(list((voice.folder() / "samples").glob("*.mp3"))), len(voice.VOICES))
            self.assertEqual(len(list((voice.folder() / "cache").glob("*.mp3"))), 1)
            voice.make_samples()
            self.assertEqual(len(made), len(voice.VOICES) + 3, "made already: not again")
        self.assertIn("jazz quartet", board.player_js(), "the player asks for the very words made ahead")

    def test_the_voice_says_money_times_and_symbols_as_spoken(self):
        from colony import voice
        said = {"It costs $100.": "It costs 100 dollars.", "About $1.50 each.": "About 1 dollar and 50 cents each.",
                "$0.50": "50 cents", "We raised $2.5M.": "We raised 2 point 5 million dollars.",
                "£40 or €35": "40 pounds or 35 euros", "$100/month": "100 dollars per month",
                "Up 12.5% today": "Up 12 point 5% today", "Version 2.1.3": "Version 2 point 1 point 3",
                "Range 10-20 items": "Range 10 to 20 items", "Call 555-123-4567": "Call 555-123-4567",
                "Active 1d 1h 32m": "Active 1 day 1 hour 32 minutes", "Took 250 ms": "Took 250 milliseconds",
                "Back at 7:30 AM": "Back at 7 30 AM", "7:00 PM": "7 PM", "Due 2026-10-21.": "Due October 21st, 2026.",
                "Since Oct 21": "Since October 21st", "Uses 16GB": "Uses 16 gigabytes", "72°F": "72 degrees Fahrenheit",
                "About 3x faster": "About 3 times faster", "Go A -> B": "Go A to B", "e.g. this": "for example this",
                "Open board.py now.": "Open board dot py now.", "Visit https://example.com/page. Then": "Visit example dot com. Then",
                "Great work 🎉 done ✅.": "Great work done.", "in the 90s": "in the 90s", "See the README.": "See the README."}
        self.assertEqual({t: voice.spoken(t) for t in said}, said)
        self.assertIn("(?<!\\b(?:e\\.g|i\\.e|vs|Dr|Mr|Mrs|Ms|St|[A-Z]))[.!?]+(?=\\s|$)", board.PLAYER,
                      "a sentence ends at a stop and a space: $1.50 and Dr. are not broken into two clips")

    def test_a_codex_rollout_reads_the_same_way(self):
        from colony import chat
        item = lambda p: {"type": "response_item", "timestamp": "2026-10-19T10:00:00Z", "payload": p}
        lines = [item({"type": "message", "role": "user", "content": [{"type": "input_text", "text": "# AGENTS.md instructions ..."}]}),
                 item({"type": "message", "role": "user", "content": [{"type": "input_text", "text": "Review R93"}]}),
                 item({"type": "message", "role": "developer", "content": [{"type": "input_text", "text": "catch-up"}]}),
                 item({"type": "custom_tool_call", "name": "exec", "input": 'tools.exec_command({cmd:"git log -3",workdir:"/x"})'}),
                 item({"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "Three findings."}]})]
        path = Path(self.tmp.name) / "rollout.jsonl"
        path.write_text("\n".join(json.dumps(l) for l in lines))
        turns = chat.turns(chat.events("codex", path))
        self.assertEqual(len(turns), 1)
        self.assertEqual(turns[0]["text"], "Review R93")
        self.assertEqual(turns[0]["items"], [("step", "exec(git log -3)"), ("say", "Three findings.")])

    def test_chat_holds_the_latest_turns_and_an_unchanged_feed_is_not_sent_again(self):
        # a long day's forty turns, sent whole every few seconds, made a page the person's phone kept reloading
        board.track(self.root)
        path = Path(self.tmp.name) / "t.jsonl"
        path.write_text("\n".join(json.dumps(l) for n in range(30) for l in (
            {"type": "user", "message": {"content": f"question {n}"}, "timestamp": f"2026-10-19T10:{n:02d}:00Z"},
            {"type": "assistant", "message": {"content": [{"type": "text", "text": f"answer {n}"}]}})))
        from http.server import ThreadingHTTPServer
        server = ThreadingHTTPServer(("127.0.0.1", 0), board.Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        base = f"http://127.0.0.1:{server.server_address[1]}/chat/feed?p=0"
        with patch("colony.context.session", return_value={"provider": "claude", "id": "s", "path": str(path)}):
            feed = board.chat_feed("0", self.root)
            self.assertIn(">question 29<", feed)
            self.assertIn(">question 10<", feed)
            self.assertNotIn(">question 9<", feed, "the latest twenty")
            self.assertIn("data-n='60'>Show earlier</button>", feed)
            more = urllib.request.urlopen(base + "&n=60").read().decode()
            self.assertIn(">question 0<", more, "earlier ones a tap away")
            self.assertNotIn("Show earlier", more, "all of them shown")
            first = urllib.request.urlopen(base)
            tag = first.headers["ETag"]
            self.assertTrue(tag)
            with self.assertRaises(urllib.error.HTTPError) as same:
                urllib.request.urlopen(urllib.request.Request(base, headers={"If-None-Match": tag}))
            self.assertEqual(same.exception.code, 304, "unchanged: not sent again")
            path.write_text(path.read_text() + "\n" + json.dumps(
                {"type": "user", "message": {"content": "one more"}, "timestamp": "2026-10-19T11:00:00Z"}))
            self.assertEqual(urllib.request.urlopen(urllib.request.Request(base, headers={"If-None-Match": tag})).status, 200)

    def test_the_chat_tab_shows_the_conversation_and_what_is_sent_goes_into_its_console(self):
        from colony import chat
        board.track(self.root)
        path = Path(self.tmp.name) / "t.jsonl"
        path.write_text(json.dumps({"type": "user", "message": {"content": "hello"}, "timestamp": "2026-10-19T10:00:00Z"}) + "\n"
                        + json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": "Hi, see [the lab](https://x.io)."}]}}))
        with patch("colony.context.session", return_value={"provider": "claude", "id": "s", "path": str(path)}):
            page = board.render(board.registry(), 0, "chat")
            self.assertIn("<div class='msg you'>hello<span class='stamp'", page, "each message with its time, small")
            self.assertIn("<a href='https://x.io' target='_blank' rel='noopener'>the lab</a>", page)
            self.assertIn("id='composer'", page)
            self.assertIn("view=console'>Console<", page, "the console is a tab away")
        from http.server import ThreadingHTTPServer
        server = ThreadingHTTPServer(("127.0.0.1", 0), board.Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        host = f"127.0.0.1:{server.server_address[1]}"
        with patch.object(board.console, "ensure", return_value="s"), \
                patch.object(board.console, "paste_into", return_value=True) as pasted:
            r = urllib.request.urlopen(urllib.request.Request(f"http://{host}/chat/send", data=b"p=0&text=Ship+it",
                                                              headers={"Host": host, "Origin": f"http://{host}"}))
            self.assertEqual(r.status, 204)
            pasted.assert_called_once_with("s", "Ship it", answer=True, wait=board.CHAT_WAIT)   # a console coming up waited for
        with patch.object(board.console, "ensure", return_value="s"), patch.object(board.console, "paste_into", return_value=False), \
                patch.object(board.console, "live", return_value=True), patch.object(board.console, "draft", return_value="/subagents"):
            held = urllib.request.urlopen(urllib.request.Request(f"http://{host}/chat/send", data=b"p=0&text=x",
                                                                 headers={"Host": host, "Origin": f"http://{host}"}))
            self.assertEqual(held.status, 202, "a command typed in the console: nothing typed over it, and it waits (R180)")
            reason = held.read().decode()
            self.assertIn('a command is typed in its console', reason)
            self.assertNotIn('/subagents', reason, 'the reason must not echo a private draft')
            self.assertIn("'“' + left + '” is'", board.CHAT)

    def test_an_agent_that_dies_as_it_starts_says_why_and_a_message_to_it_says_so(self):
        # SnackStand: Claude Code read its own name as an option and left at once; the person saw only "the board
        # could not be reached", and the board had answered with a crash
        board.track(self.root)
        console.stop(self.root)
        console.COMMAND = "sh -c \"echo 'error: unknown option -SnackStand'; exit 1\""   # prints, and leaves at once
        name = console.ensure(self.root)
        for _ in range(100):                    # under load its exit is recorded a moment after it stops
            if not console.live(self.root) and console.died(name):
                break
            time.sleep(0.05)
        self.assertFalse(console.live(self.root), "a program that has ended is not running, though its screen stayed")
        self.assertFalse(console.running(name))
        self.assertEqual(console.died(name)["status"], 1)
        # tmux can mark a pane dead and never learn how it ended: its wrapper leaves that on the pane itself
        self.assertIn("tmux set-option -p @exit $s", console.lingers("x"))
        snap = console.snapshot(self.root)
        self.assertEqual(snap["state"], "off")
        self.assertEqual(snap["lines"], ["Its agent stopped with an error (exit 1). Its last words:",
                                         "error: unknown option -SnackStand"])
        from http.server import ThreadingHTTPServer
        server = ThreadingHTTPServer(("127.0.0.1", 0), board.Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        host = f"127.0.0.1:{server.server_address[1]}"
        with self.assertRaises(urllib.error.HTTPError) as gone:   # sending starts it again, and it dies again
            urllib.request.urlopen(urllib.request.Request(f"http://{host}/chat/send", data=b"p=0&text=hello",
                                                          headers={"Host": host, "Origin": f"http://{host}"}))
        self.assertEqual(gone.exception.code, 503)
        said = gone.exception.read().decode()
        if "unknown option" not in said:                  # what was there, so a failure here says why
            path = console._died_path(name)
            record = path.read_text() if path.exists() else "no record"
            began = json.loads(console._started_path().read_text()).get(name) if console._started_path().exists() else None
            panes = subprocess.run(["tmux", "list-panes", "-t", name, "-F", "#{pane_dead} #{pane_dead_status}"], capture_output=True, text=True)
            said += f" || record: {record} || started: {began} || tmux: {panes.returncode} {panes.stdout!r} {panes.stderr!r}"
        self.assertIn("its agent isn't running; it stopped with an error (exit 1), its last words: error: unknown option "
                      "-SnackStand", said)
        self.assertIn("r.status === 503 ? await r.text()", board.CHAT)
        console.COMMAND = "true"
        console.ensure(self.root, settle=2)
        self.assertIsNone(console.died(name), "ended without an error (a /exit): nothing to explain")

    def test_a_milestone_names_its_kind_and_only_a_sequence_implies_an_order(self):
        board.track(self.root)
        road = board.roadmap(None, "## M1 — Build\n- [x] R1 a\n- [ ] R2 b\n## M2 — Concepts · menu\n- [ ] R3 c\n- [~] R4 d (after R1)\n"
                                   "## M3 — The look · lanes\n- [ ] R5 hair one (lane: hair)\n- [x] R6 body one (lane: body)\n"
                                   "## M4 — Next\n- [ ] R7 e\n- [ ] R8 f\n")
        ms = {m["id"]: m for m in road["milestones"]}
        self.assertEqual([ms[k]["kind"] for k in ms], ["sequence", "menu", "lanes", "sequence"])
        self.assertEqual(ms["M2"]["title"], "Concepts", "the kind is not part of its name")
        its = board.items(road)
        self.assertEqual(its["R2"]["after"], ["R1"], "a sequence keeps its order")
        self.assertEqual(its["R3"]["after"], [], "a menu's options wait on nothing they don't name")
        self.assertEqual(its["R4"]["after"], ["R1"])
        self.assertEqual(its["R7"]["after"], [], "nor does the part after a menu follow its last option")
        self.assertEqual((its["R5"]["lane"], its["R5"]["text"]), ("hair", "hair one"))
        drawn = {i: f"<row {i}>" for i in ("R5", "R6")}
        lanes = board.part_body(ms["M3"], drawn)
        self.assertIn("<b>hair</b> <span class='muted'>0/1</span>", lanes)
        self.assertIn("<b>body</b> <span class='muted'>1/1</span>", lanes)
        menu = board.part_body(ms["M2"], {"R4": "<row R4>", "R3": "<row R3>"})
        self.assertLess(menu.index("<row R4>"), menu.index("To come, in any order · 1"), "what's being done first")
        row = board.steer_row(0, its["R3"])
        self.assertIn("value='Do this next.'", row)
        self.assertIn("<button class='quiet'>Leave for later</button>", row)
        self.assertNotIn("Do this next", board.steer_row(0, its["R4"]), "already being done")
        self.assertEqual(board.steer_row(0, its["R6"]), "", "nothing to steer once done")
        unlabelled = board.roadmap(None, "## M1 — Build\n- [ ] R1 a\n- [ ] R2 b\n")
        self.assertEqual(board.items(unlabelled)["R2"]["after"], ["R1"], "a plan that names no kinds is read as before")

    def test_an_address_written_out_in_chat_is_a_link_to_tap(self):
        said = board.chat_prose("Open https://example.com/a?b=1&c=2, then [the docs](https://example.com/d) and "
                                "`curl https://example.com/code`.\n\n```\nwget https://example.com/fenced\n```")
        self.assertIn("<a href='https://example.com/a?b=1&amp;c=2' target='_blank' rel='noopener'>"
                      "https://example.com/a?b=1&amp;c=2</a>, then", said, "the comma after it is not part of it")
        self.assertEqual(said.count("<a "), 2, "a link written as one is not made a link twice: " + said)
        self.assertIn("<code>curl https://example.com/code</code>", said)
        self.assertIn("<pre>wget https://example.com/fenced</pre>", said)
        board.track(self.root)
        drawn = "<button>Use https://example.com/b</button><textarea>https://example.com/t</textarea><summary>https://example.com/s</summary>"
        self.assertEqual(board.live_addresses(drawn, 0), drawn, "a button's words, a box's text and a fold's title stay as they are")
        mine = board.live_addresses(board.e("it's up at http://127.0.0.1:3000/x <b>now</b>"), 0)   # the person's own words
        self.assertIn("u=http%3A%2F%2F127.0.0.1%3A3000%2Fx", mine, "one on this machine opens through the opener, so a phone reaches it")
        self.assertIn(">http://127.0.0.1:3000/x</a> &lt;b&gt;now&lt;/b&gt;", mine, "what they typed stays text")
        self.assertEqual(board.live_addresses(board.e("no address here: a/b and c://"), 0), board.e("no address here: a/b and c://"))

    def test_a_file_of_the_project_named_on_a_card_is_a_link_that_opens_it(self):
        from colony import inbox
        board.track(self.root)
        (self.root / "design" / "mocks").mkdir(parents=True)
        (self.root / "design" / "mocks" / "sale.html").write_text("<p>mock</p>")
        board.add_gate(self.root, "Build it the way the mock shows?", None,
                       "The mock (design/mocks/sale.html) is ready. See also design/mocks/gone.html and/or https://example.com/design/mocks/sale.html.")
        card = inbox.card(inbox.stack(board.registry())[0])
        self.assertRegex(card, r"The mock \(<a href='/open\?[^']*f=design/mocks/sale\.html[^']*'[^>]*>design/mocks/sale\.html</a>\) is ready",
                         "a file there opens with a tap, the bracket after it left out")
        self.assertIn("See also design/mocks/gone.html and/or ", card, "one that is not there stays words")
        self.assertEqual(card.count(">design/mocks/sale.html</a>"), 1, "an address that ends the same is its own link, not a path")
        drawn = "<button>Open design/mocks/sale.html</button><a href='/x'>design/mocks/sale.html</a><code>design/mocks/sale.html</code>"
        got = board.live_paths(drawn, 0, self.root)
        self.assertTrue(got.startswith("<button>Open design/mocks/sale.html</button><a href='/x'>design/mocks/sale.html</a><code><a href="),
                        "a button's words and a link stay as they are; a path written as code opens: " + got)

    def test_a_markdown_table_and_a_quote_in_a_reply_show_as_such(self):
        said = board.chat_prose("Here:\n\n| Project | Who takes it |\n|---|---|\n| Novel | `wc -w` **count** |\n\n> 31,200 words\n\nAfter.")
        self.assertIn("<div class='mdtable'><table><tr><th>Project</th><th>Who takes it</th></tr>"
                      "<tr><td>Novel</td><td><code>wc -w</code> <strong>count</strong></td></tr></table></div>", said)
        self.assertIn("<blockquote><p>31,200 words</p></blockquote><p>After.</p>", said)
        self.assertNotIn("|", said)

    def test_saying_the_turn_needs_the_person_never_shows_as_work_in_chat(self):
        from colony import chat
        path = Path(self.tmp.name) / "n.jsonl"
        path.write_text("".join(json.dumps(x) + "\n" for x in [
            {"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Bash", "input": {"command": "colony needs-you"}},
                                                          {"type": "tool_use", "name": "Bash", "input": {"command": "ls"}},
                                                          {"type": "text", "text": "Which one?"}]}}]))
        steps = [t for k, t, _ in chat.claude_events(str(path)) if k == "step"]
        self.assertEqual(len(steps), 1, "only the real work")
        self.assertNotIn("needs-you", " ".join(steps))

    def test_a_context_carry_over_shows_in_chat_as_one_folded_line(self):
        board.track(self.root)
        path = Path(self.tmp.name) / "t.jsonl"
        ask = "[colony] Context carry-over (1234567890abcdef). Write a short carry-over... Reply only inside <colony-carry>."
        path.write_text("".join(json.dumps(x) + "\n" for x in [
            {"type": "user", "message": {"content": ask}, "timestamp": "2026-10-19T10:00:00Z"},
            {"type": "assistant", "message": {"content": [{"type": "text", "text":
                '<colony-carry id="1234567890abcdef">**Pending:** the bench.</colony-carry>'}]}}]))
        with patch("colony.context.session", return_value={"provider": "claude", "id": "s", "path": str(path)}):
            feed = board.chat_feed(0, self.root)
        self.assertIn("<summary>Context refreshed: what it carried over</summary>", feed)
        self.assertIn("<strong>Pending:</strong> the bench.", feed)
        for gone in ("Write a short carry-over", "colony-carry", "class='say'", "class='listen'"):
            self.assertNotIn(gone, feed, "the request, the tags, and reading it aloud are left out")


class MeasureTest(BoardBase):
    def test_a_measure_is_taken_by_colony_at_the_commit_never_from_the_agent(self):
        from colony import measures
        import subprocess
        git = lambda *a: subprocess.run(["git", "-C", str(self.root), *a], capture_output=True, text=True, check=True)
        (self.root / "chapters").mkdir()
        (self.root / "chapters" / "one.md").write_text("one two three four\n")
        plan = (self.root / "ROADMAP.md").read_text() + (
            "\n## M9 — The draft · sections\nMeasure: words / 80000 · count: cat chapters/*.md | wc -w\n"
            "Measure: chapters revised / 24 · judge: each chapter against its outline\n- [ ] R90 Chapter one\n")
        (self.root / "ROADMAP.md").write_text(plan)
        git("init", "-q"); git("add", "-A"); git("-c", "user.email=a@b", "-c", "user.name=a", "commit", "-qm", "draft")
        tip = git("rev-parse", "HEAD").stdout.strip()
        wanted = measures.read(plan)
        self.assertEqual([(w["name"], w["target"], w["how"], w["part"]) for w in wanted],
                         [("words", 80000, "count", "M9"), ("chapters revised", 24, "judge", "M9")])
        self.assertEqual([(w["name"], w["part"]) for w in measures.read("## Vision\nTo run it.\n\n## Measures\n"
                                                                         "Measure: longest run km / 21.1 · count: cat runs\n")],
                         [("longest run km", "Measures")], "the whole plan's measures, under their own heading")
        (self.root / "chapters" / "one.md").write_text("an agent's uncommitted edit " * 50)
        got = measures.take(self.root, tip, wanted, judge=lambda root, at, w: (3, "three chapters match their outline", None))
        self.assertEqual(got[0]["value"], 4, "the words as committed, not the folder mid-edit")
        self.assertEqual((got[1]["value"], got[1]["reason"]), (3, "three chapters match their outline"))
        page = board.measures_html(self.root)
        self.assertIn("<span class='mname'>words</span> <b>4</b> / 80,000", page)
        self.assertIn("judged at " + tip[:7], page)
        self.assertIn("three chapters match their outline", page)
        measures.take(self.root, tip, [dict(wanted[0], what="false")])
        self.assertIn("<span class='mname'>words</span> <span class='flag'>couldn't measure</span>", board.measures_html(self.root),
                      "a failure shows as one, never the old value")
        (self.root / "ROADMAP.md").write_text(plan.replace("cat chapters/*.md | wc -w", "echo 7"))
        measures.take(self.root, tip, measures.read((self.root / "ROADMAP.md").read_text())[:1])
        from colony import hints
        measures.take(self.root, tip, measures.read((self.root / "ROADMAP.md").read_text())[:1], run=lambda *a, **k: type("R", (), {"stdout": "3\n", "stderr": "", "returncode": 0})())
        self.assertIn("Measure 'words' moved away from its target: 7 → 3 (target 80,000).", " ".join(t for _, _, t in hints.hints(self.root)))
        self.assertIn("<b>3</b> / 80,000 <span class='spark'>█▁</span> <span class='muted'>(method changed)</span>",
                      board.measures_html(self.root), "a new method starts its own trend")


class LibraryTest(BoardBase):
    def test_the_library_starts_empty_and_holds_what_is_kept_on_purpose_under_headings(self):
        import subprocess
        board.track(self.root)
        (self.root / "world").mkdir()
        (self.root / "world" / "places.md").write_text("# The places of the valley\n\nThe mill, the ford, the high farm.\n")
        (self.root / "picks.html").write_text("<title>Pick a layout</title><script>1</script>")
        (self.root / "main.py").write_text("print(1)\n")
        subprocess.run(["git", "-C", str(self.root), "init", "-q"]); subprocess.run(["git", "-C", str(self.root), "add", "-A"])
        page = board.render(board.registry(), 0, "library")
        self.assertIn("view=library'>Library</a>", page)
        self.assertIn("Empty, and ready", page, "nothing is found by itself: the shelf starts empty")
        self.assertNotIn("The places of the valley", page)
        found = board.render(board.registry(), 0, "library", "valley")
        self.assertIn("The places of the valley", found, "a search finds a file to add")
        self.assertIn("Add to the Library", found)
        self.assertNotIn("main.py", board.render(board.registry(), 0, "library", "main"), "code is not the library")
        from colony import pins
        x = pins.add(self.root, "world/places.md", "Places", "the map every chapter is checked against", by="agent", group="World")
        pins.add(self.root, "picks.html", "Pick a layout")
        page = board.render(board.registry(), 0, "library")
        self.assertIn("<summary>World <span class='muted'>1</span>", page)
        # a row is its title (over two lines on a phone) and why it is kept: "by the agent" led 56 of the 57 pins ever
        # made, and the path, last, was always cut off (the sections review)
        self.assertIn("<span class='pt'>📄 Places</span></a>", page)
        self.assertIn("<div class='who'>the map every chapter is checked against</div>", page)
        self.assertNotIn("by the agent", page)
        self.assertNotIn("world/places.md</div>", page)
        self.assertNotIn("Rename", board.library_html(0, self.root), "a heading is renamed with colony regroup --rename, no fold of its own")
        self.assertIn("<summary>Not under a heading <span class='muted'>1</span>", page)
        pins.regroup(self.root, x["id"], "Places")
        self.assertIn("<summary>Places <span class='muted'>1</span>", board.render(board.registry(), 0, "library"), "either of them moves it")
        self.assertIn("<h2>Library</h2>", board.render(board.registry(), 0, "overview"), "its newest few lead the Overview")
        pins.archive(self.root, x["id"], "the valley chapters are done", by="agent")
        page = board.render(board.registry(), 0, "library")
        self.assertNotIn("<summary>Places", page)
        self.assertIn("<summary>Archive <span class='muted'>1</span>", page, "folded away, still there")
        self.assertIn("archived " , page.split("class='libgroup d1 archive'")[1])
        self.assertIn("the valley chapters are done", page)
        self.assertNotIn("Places", "".join(n["text"] for n in board.notes(self.root)), "the agent is told nothing of what it archived")
        pins.restore(self.root, x["id"])
        self.assertIn("<summary>Places", board.render(board.registry(), 0, "library"))
        served = board.page_with_send(0, self.root, self.root / "picks.html", (self.root / "picks.html").read_bytes()).decode()
        self.assertIn("window.colony={send:", served, "a page can send back what the person did on it")
        from http.server import ThreadingHTTPServer
        import urllib.request, urllib.error, threading, re as _re
        server = ThreadingHTTPServer(("127.0.0.1", 0), board.Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        host = f"127.0.0.1:{server.server_address[1]}"
        url = "http://" + host + _re.search(r'fetch\("([^"]+)"', served).group(1)
        post = lambda u, body: urllib.request.urlopen(urllib.request.Request(u, data=body, headers={"Host": host, "Origin": "null"}))
        self.assertEqual(post(url, b'{"layout": "B"}').status, 204)
        [n] = [n for n in board.notes(self.root) if n["author"] == "page"]
        self.assertEqual(n["anchor"], {"page": "picks.html"})
        self.assertIn('{"layout": "B"}', n["text"])
        self.assertIn("- [" + n["id"] + "] from page picks.html (sent by a page in the project as the person used it: what "
                      "they did, not words they wrote)", board.render_notes([n], "Notes:"))
        with self.assertRaises(urllib.error.HTTPError) as no:
            post(url.replace("picks.html", "LIBRARY.md"), b"x")
        self.assertEqual(no.exception.code, 403, "another file can't borrow this page's address")


class HintTest(BoardBase):
    def test_a_finished_milestone_brings_the_agent_the_plans_open_shape_hints_once_as_plain_facts(self):
        from colony import hints
        board.track(self.root)
        plan = ("## Vision\nGrow plants well.\n\n## M1 — Build\n- [x] R1 a\n- [ ] R2 b\n- [ ] R6 f\n"
                "## M6 — Later\n- [x] R3 c\n- [x] R4 d\n- [x] R5 e\n")
        (self.root / "ROADMAP.md").write_text(plan)
        hints.check(self.root)
        self.assertEqual([n for n in board.notes(self.root) if "Shape hints" in n["text"]], [], "the first look tells nothing")
        self.assertEqual([(k, t) for k, _, t in hints.hints(self.root)], [("later-done:M6", "M6 — Later: 3 finished items.")])
        (self.root / "ROADMAP.md").write_text(plan.replace("- [ ] R2 b", "- [x] R2 b").replace("- [ ] R6 f", "- [x] R6 f"))
        hints.check(self.root)
        hints.check(self.root)
        told = [n for n in board.notes(self.root) if "Shape hints" in n["text"]]
        self.assertEqual(len(told), 1, "once, as M1 finishes")
        self.assertTrue(told[0]["quiet"])
        self.assertIn("- later-done:M6: M6 — Later: 3 finished items.", told[0]["text"], "a plain fact, no leading question")
        self.assertNotIn("?", told[0]["text"].split("\n", 1)[1])
        self.assertIn("<h3>Shape hints</h3><span class='muted'>1</span>", board.render(board.registry(), 0, "roadmap"))
        hints.keep(self.root, "later-done:M6", "Later is our record of what was set aside and then done; it stays")
        self.assertEqual(hints.open_hints(self.root), [], "settled with its reasoning")
        page = board.render(board.registry(), 0, "roadmap")
        self.assertNotIn("<h3>Shape hints</h3>", page, "none open, none shown: a fold reading 0 held nothing for the person")
        (self.root / "ROADMAP.md").write_text((self.root / "ROADMAP.md").read_text().replace("Grow plants well.", "Grow plants and sell them."))
        self.assertEqual([k for k, _, _ in hints.open_hints(self.root)], ["later-done:M6"], "a new vision: open again")


class CarryOnTest(BoardBase):
    def test_no_nudge_while_its_helpers_or_background_work_run(self):
        """Its helpers tell it when they end: a carry-on nudge meanwhile only wakes it for nothing."""
        from colony import carryon, chat, lingering
        board.track(self.root)
        (self.root / "ROADMAP.md").write_text("## Vision\nPlants.\n\n## M1 — Build\n- [ ] R2 b\n")
        carryon._idle.clear()
        typed, helping, commands = [], [True], [["sleep 600"]]
        with patch.object(carryon.board, "projects", return_value=[self.root]), \
                patch.object(carryon.console, "running", return_value=True), \
                patch.object(carryon.console, "snapshot", return_value={"state": "idle", "lines": []}), \
                patch.object(carryon.console, "drafting", return_value=False), \
                patch.object(carryon.console, "attached", return_value=False), \
                patch.object(chat, "helpers", side_effect=lambda snap: helping[0]), \
                patch.object(lingering, "commands", side_effect=lambda root, name: commands[0]), \
                patch.object(carryon.console, "type_into", side_effect=lambda name, text: typed.append(text) or True):
            carryon.tick(now=1000); carryon.tick(now=1000 + carryon.IDLE + 1)
            self.assertEqual(typed, [], "a helper still runs")
            helping[0] = False
            carryon.tick(now=1000 + carryon.IDLE + 2)
            self.assertEqual(typed, [], "a background command still runs")
            commands[0] = []
            carryon.tick(now=1000 + carryon.IDLE + 3)
            self.assertEqual(len(typed), 1, "nothing of its own running: told it can carry on")

    def test_an_idle_agent_with_work_it_can_start_is_told_once_until_something_changes(self):
        from colony import carryon
        board.track(self.root)
        (self.root / "ROADMAP.md").write_text("## Vision\nPlants.\n\n## M1 — Build\n- [x] R1 a\n- [ ] R2 b\n- [ ] R3 c\n"
                                              "## M2 — Ideas · menu\n- [ ] R9 d\n## Later\n- [ ] R8 e\n")
        carryon._idle.clear()
        typed = []
        with patch.object(carryon.board, "projects", return_value=[self.root]), \
                patch.object(carryon.console, "running", return_value=True), \
                patch.object(carryon.console, "snapshot", return_value={"state": "idle", "lines": []}), \
                patch.object(carryon.console, "drafting", return_value=False), \
                patch.object(carryon.console, "attached", return_value=False), \
                patch.object(carryon.console, "type_into", side_effect=lambda name, text: typed.append(text) or True):
            carryon.tick(now=1000)
            self.assertEqual(typed, [], "not yet: idle a while first")
            carryon.tick(now=1000 + carryon.IDLE + 1)
            self.assertEqual(len(typed), 1)
            self.assertIn("roadmap items that can start: R2, R9.", typed[0], "not R3 (after R2 in its sequence), not Later's")
            self.assertIn("a gate on it (colony gate ... --item R2)", typed[0], "a hold only said in reply is asked again")
            self.assertIn('"on hold: why" in its text', typed[0])
            carryon.tick(now=1000 + 3 * carryon.IDLE)
            self.assertEqual(len(typed), 1, "once: nothing has changed")
            board.said(self.root, "carry on with R9 please")
            carryon._idle.clear()
            carryon.tick(now=5000); carryon.tick(now=5000 + carryon.IDLE + 1)
            self.assertEqual(len(typed), 1, "the person is talking with it: theirs to lead")
            board.add_gate(self.root, "Which pot?", item="R2")
            board.project_settings(self.root, {"carry_on": "off"})
            self.assertFalse(carryon.wanted(self.root), "turned off for this project")
            board.project_settings(self.root, {"carry_on": ""})
            self.assertNotIn("R2", carryon.startable(self.root), "a decision open on it: not startable")

    def test_an_item_taken_up_unasked_is_met_once_with_a_line_asking_for_its_shape(self):
        from colony import carryon
        board.track(self.root)
        plan = self.root / "ROADMAP.md"
        plan.write_text("## Vision\nPlants.\n\n## M1 — Build · menu\n- [ ] R2 Business dates for an owner\n- [ ] R3 c\n- [ ] R4 d\n")
        board.item_times(self.root)
        typed = []
        with patch.object(carryon.board, "projects", return_value=[self.root]), \
                patch.object(carryon.console, "type_into", side_effect=lambda name, text: typed.append(text) or True):
            carryon.shape()
            self.assertEqual(typed, [], "nothing taken up")
            plan.write_text(plan.read_text().replace("- [ ] R2", "- [~] R2"))
            carryon.shape()
            self.assertEqual(len(typed), 1)
            self.assertIn("You took up R2 (Business dates for an owner).", typed[0])
            for line in ("what it is", "why now", "what it rests on", "what done looks like", "what it will ask of them"):
                self.assertIn(line, typed[0])
            self.assertIn("If the person didn't ask for it or agree to it, and no rule of theirs covers it", typed[0])
            self.assertIn("It is not a question: carry on.", typed[0])
            carryon.shape()
            self.assertEqual(len(typed), 1, "once")
            plan.write_text(plan.read_text().replace("- [~] R2", "- [ ] R2")); board.item_times(self.root)
            plan.write_text(plan.read_text().replace("- [ ] R2", "- [~] R2"))
            carryon.shape()
            self.assertEqual(len(typed), 1, "taken up again: not a start")
            board.append(self.root, "said.jsonl", {"at": board.now(), "text": "please build the third one"})
            plan.write_text(plan.read_text().replace("- [ ] R3", "- [~] R3"))
            carryon.shape()
            self.assertEqual(len(typed), 1, "the person was just talking to it: what they asked for is left alone")
            (self.root / ".board" / "said.jsonl").unlink()
            carryon.shape()
            self.assertEqual(len(typed), 1, "and it stays left alone once they go quiet")
            plan.write_text(plan.read_text().replace("- [ ] R4", "- [~] R4"))
            with patch.object(carryon.console, "type_into", return_value=False):
                carryon.shape()
            carryon.shape()
            self.assertEqual(len(typed), 2, "a line that couldn't be typed is tried again")
            self.assertIn("You took up R4 (d).", typed[1])

    def test_a_hold_written_under_an_item_s_line_counts_where_the_item_also_has_a_details_file(self):
        from colony import carryon
        board.track(self.root)
        (self.root / "ROADMAP.md").write_text(
            "## Vision\nPlants.\n\n## M1 — Build · menu\n- [~] R6 the foothold\n  On hold: waits on the person's look.\n- [ ] R7 next\n")
        (self.root / "roadmap").mkdir(exist_ok=True)
        (self.root / "roadmap" / "R6.md").write_text("# R6 the foothold\n\nThe checklist.\n")
        self.assertEqual(carryon.startable(self.root), ["R7"], "the hold is in the plan, under the line: read there too")
        (self.root / "ROADMAP.md").write_text("## Vision\nPlants.\n\n## M1 — Build · menu\n- [~] R6 the foothold\n- [ ] R7 next\n")
        self.assertEqual(carryon.startable(self.root), ["R6", "R7"])
        (self.root / "roadmap" / "R6.md").write_text("# R6 the foothold\n\nOn hold: waits on the person's look.\n")
        self.assertEqual(carryon.startable(self.root), ["R7"], "and in its details file, as before")

    def test_a_restart_of_the_board_does_not_wake_it_again_and_an_item_the_person_parked_is_not_work_to_start(self):
        from colony import carryon
        board.track(self.root)
        (self.root / "ROADMAP.md").write_text(
            "## Vision\nPlants.\n\n## M1 — Build\n- [ ] R2 b\n## M2 — Ideas · menu\n"
            "- [ ] R5 fixes from live use. Parked 2026-10-16: no plan to use it now (\"indefinitely parked\")\n- [ ] R9 d\n"
            "- [ ] R6 e\n  On hold until the person says.\n- [ ] R7 unparked jobs resume\n")
        self.assertEqual(carryon.startable(self.root), ["R2", "R9", "R7"], "parked and on hold, in the person's words: not startable")
        typed = []
        with patch.object(carryon.board, "projects", return_value=[self.root]), \
                patch.object(carryon.console, "running", return_value=True), \
                patch.object(carryon.console, "snapshot", return_value={"state": "idle", "lines": []}), \
                patch.object(carryon.console, "drafting", return_value=False), \
                patch.object(carryon.console, "attached", return_value=False), \
                patch.object(carryon.console, "type_into", side_effect=lambda name, text: typed.append(text) or True):
            for restart in range(3):
                carryon._idle.clear(); vars(carryon).get("_woke", {}).clear()       # the board restarted: memory in the process is gone
                carryon.tick(now=1000 * (restart + 1)); carryon.tick(now=1000 * (restart + 1) + carryon.IDLE + 1)
            self.assertEqual(len(typed), 1, "woken once, though the board restarted twice with nothing changed")
            (self.root / "ROADMAP.md").write_text((self.root / "ROADMAP.md").read_text().replace("- [ ] R2 b", "- [x] R2 b"))
            carryon._idle.clear()
            carryon.tick(now=9000); carryon.tick(now=9000 + carryon.IDLE + 1)
            self.assertEqual(len(typed), 2, "the plan changed: told again")


class LingeringTest(BoardBase):
    def test_background_work_gone_quiet_is_named_once_and_work_that_stirs_is_left_alone(self):
        from colony import lingering as L
        board.track(self.root)
        L._seen.clear(); L._idle.clear(); L._looked[0] = 0
        out = self.root / "b4cgw7cvi.output"; out.write_text("")
        cmds = {"suite": {"pid": 11, "start": 5, "cpu": 0.0, "what": "python3 -m pytest", "out": None},
                "waiter": {"pid": 12, "start": 6, "cpu": 0.1, "what": "while kill -0 99; do sleep 60; done", "out": str(out)}}
        typed = []
        with patch.object(L.board, "projects", return_value=[self.root]), \
                patch.object(L.console, "running", return_value=True), \
                patch.object(L.console, "snapshot", return_value={"state": "idle", "lines": []}), \
                patch.object(L.console, "drafting", return_value=False), \
                patch.object(L.console, "attached", return_value=False), \
                patch.object(L, "commands", side_effect=lambda root, name: [dict(c) for c in cmds.values()]), \
                patch.object(L, "look", return_value=[]), \
                patch("colony.providers.key", return_value="claude"), \
                patch("colony.usage.paused", return_value={}), \
                patch.object(L.console, "type_into", side_effect=lambda name, text: typed.append(text) or True):
            t = 1000
            while t < 1000 + L.QUIET + 2 * L.EVERY:
                cmds["suite"]["cpu"] += 60                   # a long suite works the whole time
                L.tick(now=t); t += L.EVERY
            self.assertEqual(len(typed), 1, "the waiter, quiet two hours, is named once the agent has sat idle")
            self.assertIn("while kill -0 99; do sleep 60; done", typed[0])
            self.assertIn("task b4cgw7cvi", typed[0], "with the task it can stop")
            self.assertNotIn("pytest", typed[0], "a run that works however long is left alone")
            for _ in range(30):
                L.tick(now=t); t += L.EVERY
            self.assertEqual(sum("kill -0" in x for x in typed), 1, "named once, ever")
            L._seen.clear()
            for _ in range(30):
                L.tick(now=t); t += L.EVERY
            self.assertEqual(sum("kill -0" in x for x in typed), 1, "not again after the board restarts")
            self.assertEqual(len(typed), 2, "the suite, once it stopped working, is named in its turn")
            out.write_text("tick")                           # output that grows is work: never quiet
            L._seen.clear(); L._idle.clear()
            cmds = {"server": {"pid": 13, "start": 7, "cpu": 0.0, "what": "python3 serve.py", "out": str(out)}}
            for k in range(30):
                out.write_text("tick" * (k + 2)); os.utime(out, (t, t))
                L.tick(now=t); t += L.EVERY
            self.assertFalse(any("serve.py" in x for x in typed))
            # colony-codex's review: progress written to a pipe, barely any CPU, is work too (the kernel counts the bytes)
            L._seen.clear(); L._idle.clear()
            cmds = {"writer": {"pid": 14, "start": 8, "cpu": 0.05, "wrote": 220, "what": "python3 progress.py", "out": None}}
            for k in range(30):
                cmds["writer"]["wrote"] += 78
                L.tick(now=t); t += L.EVERY
            self.assertFalse(any("progress.py" in x for x in typed))


    def test_a_programs_wake_ups_to_itself_are_not_output_so_a_run_stuck_on_its_input_looks_quiet(self):
        """Bookflow, 2026-11-09: four Codex runs waiting on an input that never ended sat 20 hours and were never named.
        Each wrote 8 bytes to an eventfd every 5 s, and any byte written had counted as work."""
        from colony import lingering as L
        if not hasattr(os, "eventfd"):
            self.skipTest("no eventfd here")
        done = Path(self.tmp.name) / "woke"
        child = subprocess.Popen([sys.executable, "-c", (
            "import os, sys\n"
            "e = os.eventfd(0)\n"
            "for line in sys.stdin:\n"
            "    if line.strip() == 'wake':\n"
            "        for _ in range(5): os.eventfd_write(e, 1)\n"
            "        os.mkdir(sys.argv[1])\n"
            "    else:\n"
            "        os.write(1, b'x' * 78)\n"), str(done)], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        self.addCleanup(child.kill)
        child.stdin.write(b"say\n"); child.stdin.flush()
        self.assertEqual(len(child.stdout.read(78)), 78)
        first = L._written(child.pid)
        self.assertGreaterEqual(first, 78, "what it wrote before colony first looked counts")
        child.stdin.write(b"wake\n"); child.stdin.flush()
        for _ in range(500):
            if done.exists():
                break
            time.sleep(0.01)
        self.assertTrue(done.exists())
        self.assertEqual(L._written(child.pid), first, "five 8-byte wake-ups are not output")
        child.stdin.write(b"say\n"); child.stdin.flush()
        self.assertEqual(len(child.stdout.read(78)), 78)
        self.assertEqual(L._written(child.pid), first + 78, "progress written to a pipe still is")
        entry = L._entry(child.pid, "codex exec")
        self.assertEqual(entry["wrote"], first + 78)

    def test_what_an_ended_console_left_running_is_found_with_no_tokens_and_told_once_or_listed_with_stop(self):
        # 2026-10-28: 15 scopes still running from consoles that had ended, 1.3 GB, the oldest from Oct 3. The person:
        # "a very low profile system that can quickly identify that ... that takes no tokens"; their choice, "Tell, and
        # list the rest"
        from colony import lingering as L
        board.track(self.root)
        L._seen.clear(); L._idle.clear(); L._looked[0] = 0; L._left.update(at=0.0, seen=set(), found=[])
        name, trial = console.session_name(self.root), Path(self.tmp.name) / "trial"
        app = f"/user.slice/user-{os.getuid()}.slice/user@{os.getuid()}.service/app.slice/"
        scopes = {app + f"colony-{name}-1793000000.scope": [21, 22],     # this project's, its console since ended
                  app + "run-u5.scope": [31],                             # from before scopes were named: a trial's server
                  app + f"colony-{name}-1793000500.scope": [41, 42],     # its console now, running
                  app + "run-u6.scope": [51]}                             # a Codex app host, kept on purpose
        live = {21: (100, 1.0), 22: (101, 0.0), 31: (90, 0.0), 41: (200, 5.0), 42: (201, 0.0), 51: (80, 0.0)}
        what = {21: "python3 -m http.server 8812", 22: "sleep 600", 31: "bookflow serve --bind 127.0.0.1:8765"}
        codex = providers.get("codex")
        with patch.object(L, "_scopes", side_effect=lambda: {k: list(v) for k, v in scopes.items()}), \
                patch.object(L, "_a_console", return_value=True), patch.object(L, "_panes", return_value={41}), \
                patch.object(L, "_stat", side_effect=lambda pid: live.get(pid)), \
                patch.object(L, "_cmdline", side_effect=lambda pid: what.get(pid, "")), \
                patch.object(L, "_cwd", side_effect=lambda pid: {31: str(trial)}.get(pid, str(self.root))), \
                patch.object(L, "_rss", return_value=50 * 2**20), patch.object(L, "_ports", return_value={21: ["127.0.0.1:8812"]}), \
                patch.object(L.console, "_descendants", side_effect=lambda pid: [pid]), \
                patch.object(codex, "keeps", return_value={51}):
            found = {g["unit"]: g for g in L.left()}
            self.assertEqual(sorted(found), [f"colony-{name}-1793000000.scope", "run-u5.scope"],
                             "neither the running console's scope nor the host kept on purpose")
            ours = found[f"colony-{name}-1793000000.scope"]
            self.assertEqual((ours["root"], ours["what"], ours["more"], ours["ports"]),
                             (self.root, "python3 -m http.server 8812", 1, ["127.0.0.1:8812"]), "named by its server")
            self.assertIsNone(found["run-u5.scope"]["root"], "a folder no project on the board has: the person's")
            self.assertEqual(L.look(10**6), [], "a first look counts nothing: a console may be ending as it looks")
            self.assertEqual(L.look(10**6 + L.LOOK - 1), [], "nor does it look again within the hour")
            self.assertEqual(len(L.look(10**6 + L.LOOK)), 2, "there on two looks: left behind")
            self.assertEqual([g["unit"] for g in L.unowned()], ["run-u5.scope"])
            # this project's: named to its agent once, under the same care as its quiet work
            typed = []
            with patch.object(L.board, "projects", return_value=[self.root]), \
                    patch.object(L.console, "running", return_value=True), \
                    patch.object(L.console, "snapshot", return_value={"state": "idle", "lines": []}), \
                    patch.object(L.console, "drafting", return_value=False), patch.object(L.console, "attached", return_value=False), \
                    patch.object(L, "commands", return_value=[]), patch("colony.providers.key", return_value="claude"), \
                    patch("colony.usage.paused", return_value={}), \
                    patch.object(L.console, "type_into", side_effect=lambda n, text: typed.append(text) or True):
                t = 10**6 + L.LOOK
                while t < 10**6 + L.LOOK + L.IDLE + 4 * L.LOOK:
                    L.tick(now=t); t += L.EVERY
            self.assertEqual(len(typed), 1, "once, ever")
            self.assertIn("Left running by consoles of yours that have since ended: `python3 -m http.server 8812` and 1 more", typed[0])
            self.assertIn("listening on 127.0.0.1:8812", typed[0])
            self.assertNotIn("bookflow serve", typed[0], "another's is not its to stop")
            # the rest: on All projects, with Stop
            self.assertIn("bookflow serve --bind 127.0.0.1:8765", board.left_shelf())
            self.assertIn("value='left:run-u5.scope'", board.left_shelf())
            killed = []

            def kill(pid, sig):
                killed.append(pid)
                live.pop(pid, None)
            live[22] = (999, 0.0)                         # 22 ended, and its pid went to something else since
            with patch.object(L.os, "kill", side_effect=kill):
                self.assertTrue(L.stop(f"left:colony-{name}-1793000000.scope", wait=0.2))
                self.assertTrue(L.stop("left:run-u5.scope", wait=0.2))
            self.assertEqual(killed, [21, 31], "only what is still the process listed")
            self.assertEqual(L.unowned(), [])

    def test_a_project_coming_off_the_board_stops_what_its_consoles_left_running(self):
        # the person: "Should we make sure that archive automatically closes running elements"
        from colony import lingering as L
        board.track(self.root)
        other = Path(self.tmp.name) / "other"; other.mkdir()
        board.track(other)
        app = f"/user.slice/user-{os.getuid()}.slice/user@{os.getuid()}.service/app.slice/"
        scopes = {app + f"colony-{console.session_name(self.root)}-1793000000.scope": [21],
                  app + f"colony-{console.session_name(other)}-1793000000.scope": [31]}
        live, killed = {21: (100, 0.0), 31: (90, 0.0)}, []
        with patch.object(L, "_scopes", return_value=scopes), patch.object(L, "_a_console", return_value=True), \
                patch.object(L, "_panes", return_value=set()), patch.object(L, "_stat", side_effect=lambda pid: live.get(pid)), \
                patch.object(L, "_cmdline", return_value="python3 -m http.server"), patch.object(L, "_cwd", return_value=""), \
                patch.object(L, "_rss", return_value=0), patch.object(L, "_ports", return_value={}), \
                patch.object(L.os, "kill", side_effect=lambda pid, sig: killed.append(pid) or live.pop(pid, None)):
            board.remove_project(self.root)
        self.assertEqual(killed, [21], "its own, not another project's")
        self.assertNotIn(str(self.root), board.registry()["projects"])

    def test_a_console_runs_in_a_scope_named_for_it(self):
        if not console.contained("x").startswith("if systemd-run"):
            self.skipTest("no user systemd here")
        self.assertIn("--unit=colony-board-plants-1a2b-", console.contained("x", "board-plants-1a2b"))
        self.assertNotIn("--unit", console.contained("x"))


class CodexHelpersTest(BoardBase):
    def test_codex_helpers_at_work_come_from_its_thread_store_and_show_as_claude_codes_do(self):
        import sqlite3
        from colony import chat, context
        codex = providers.get("codex")
        home = self.root / "codexhome"
        day = home / "sessions" / "2026" / "10" / "27"; day.mkdir(parents=True)
        parent = "01a0e7ee-e226"
        own = day / f"rollout-main-{parent}.jsonl"; own.write_text("")
        def rollout(name, *kinds):
            path = day / f"rollout-{name}.jsonl"
            path.write_text("".join(json.dumps({"timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(1793152671)), "type": "event_msg", "payload": {"type": k}}) + "\n"
                                    for k in kinds))
            return str(path)
        db = sqlite3.connect(home / "state_5.sqlite")
        db.execute("CREATE TABLE threads (id TEXT, source TEXT, updated_at INTEGER, agent_nickname TEXT, agent_role TEXT, "
                   "agent_path TEXT, rollout_path TEXT)")
        spawn = lambda of: json.dumps({"subagent": {"thread_spawn": {"parent_thread_id": of, "depth": 1}}}, separators=(",", ":"))
        now = 1793152671
        db.executemany("INSERT INTO threads VALUES (?,?,?,?,?,?,?)", [
            ("a", spawn(parent), now, "Rawls", "colony-rote", "/root/codex_ui_subject", rollout("a", "task_started")),
            ("b", spawn(parent), now, "Epicurus", "colony-routine", "/root/done_review", rollout("b", "task_started", "task_complete")),
            ("c", spawn("someone-else"), now, "Kant", "colony-rote", "/root/theirs", rollout("c", "task_started")),
            ("d", spawn(parent), now - 9 * 86400, "Old", "colony-rote", "/root/old", rollout("d", "task_started")),
            # colony-codex's review: a helper's own helper at work after the one between has finished
            ("e", spawn("b"), now, "Sagan", "colony-rote", "/root/done_review/depth2_subject", rollout("e", "task_started")),
            # and a busy helper whose tool output has pushed its turn's start more than a MiB back
            ("f", spawn(parent), now, "Noether", "colony-routine", "/root/long_build", rollout("f", "task_started"))])
        db.commit(); db.close()
        big = Path(day / "rollout-f.jsonl")
        with big.open("a") as f:
            f.write(json.dumps({"type": "response_item", "payload": {"type": "function_call_output", "output": "x" * 1_100_000}}) + "\n")
        codex._helping.clear()
        with patch.object(context, "session", return_value={"provider": "codex", "id": parent, "path": str(own)}):
            helping = codex.helpers(self.root, now=now + 600)
        self.assertEqual([(h["name"], h["what"], h["stats"]) for h in helping],
                         [("Rawls", "codex ui subject", "10m"), ("Noether", "long build", "10m"), ("Sagan", "depth2 subject", "10m")],
                         "its own and theirs, still in a turn: not one finished, another's, or one untouched for days")
        # read as it grows: a turn ending, then a half-written line, change only what is added
        with big.open("a") as f:
            f.write(json.dumps({"type": "event_msg", "payload": {"type": "task_complete"}}) + "\n" + '{"type": "event_msg", "payl')
        codex._helping.clear()
        with patch.object(context, "session", return_value={"provider": "codex", "id": parent, "path": str(own)}):
            self.assertEqual([h["name"] for h in codex.helpers(self.root, now=now + 600)], ["Rawls", "Sagan"])
        snap = {"state": "idle", "lines": ["› Ask Codex to do anything"], "activity": {"line": None, "agents": []}, "helpers": helping}
        self.assertEqual(board.seen(snap)["behind"], "3 helpers running")
        self.assertEqual(chat.running(["• Working (5m 27s • esc to interrupt) · 2 background terminals running · /ps to view"]),
                         "2 background terminals running")


    def test_codex_commands_left_running_show_in_chat_with_how_they_ended(self):
        # as colony-codex captured them on 0.165: a code cell starts it, its output gives a session id and no exit code,
        # polls carry the same id, and its end is the structured CommandExecution with that id as process_id
        from colony import chat
        cell = lambda t, cid, js: {"timestamp": t, "type": "response_item", "payload": {"type": "custom_tool_call", "name": "exec",
                                                                                       "call_id": cid, "input": js}}
        back = lambda t, cid, *r: {"timestamp": t, "type": "response_item", "payload": {"type": "custom_tool_call_output", "call_id": cid,
            "output": [{"type": "input_text", "text": "Script completed\nOutput:\n"}] + [{"type": "input_text", "text": json.dumps(
                [dict(chunk_id="c", **y) for y in x] if isinstance(x, list) else dict(chunk_id="c", **x))} for x in r]}}
        done = lambda t, sid, status, code, cmd="", secs=1: {"timestamp": t, "type": "event_msg", "payload": {"type": "item_completed", "item": {
            "type": "CommandExecution", "process_id": str(sid), "status": status, "exit_code": code, "command": ["/bin/bash", "-lc", cmd],
            "duration": {"secs": secs, "nanos": 0}}}}
        lines = [cell("T01", "c1", 'const r = await tools.exec_command({cmd:"python3 -m pytest -q \\"tests\\"",yield_time_ms:1000}); text(r);'),
                 back("T02", "c1", {"session_id": 68567, "output": "start\n"}),
                 cell("T03", "c2", 'text(await tools.write_stdin({session_id:68567,chars:""}));'),
                 back("T04", "c2", {"session_id": 68567, "output": ""}),
                 cell("T05", "c3", 'text(await tools.exec_command({cmd:"ls"}));'),
                 back("T06", "c3", {"exit_code": 0, "output": "a\n"}),                    # done at once: not background
                 cell("T07", "c4", 'const r = await tools.exec_command({cmd:"sleep 900",yield_time_ms:1000}); text(r);'),
                 back("T08", "c4", {"session_id": 76533, "output": ""}),
                 done("T09", 68567, "failed", 7, 'python3 -m pytest -q "tests"', 60),
                 # a direct call, its name the only sign (colony-codex's review)
                 {"timestamp": "T10", "type": "response_item", "payload": {"type": "function_call", "name": "exec_command", "call_id": "d1",
                                                                          "arguments": json.dumps({"cmd": "npm run dev", "yield_time_ms": 1000})}},
                 {"timestamp": "T11", "type": "response_item", "payload": {"type": "function_call_output", "call_id": "d1",
                                                                          "output": json.dumps({"chunk_id": "c", "session_id": 4242, "output": ""})}}]
        path = Path(self.tmp.name) / "rollout.jsonl"
        path.write_text("".join(json.dumps(l) + "\n" for l in lines))
        got = providers.get("codex").background(str(path))
        self.assertEqual([(t["what"], t["state"], t["exit"], t["at"], t["ended"]) for t in got],
                         [('python3 -m pytest -q "tests"', "failed", 7, "T01", "T09"), ("sleep 900", "running", None, "T07", ""),
                          ("npm run dev", "running", None, "T10", "")])
        self.assertEqual(chat.running(["· 1 background terminal running"]), "1 background terminal running")
        # colony-codex's review, from fresh 0.165 runs and the shapes Codex's code cells allow
        lines = [cell("U01", "w1", 'const r = await tools.exec_command({cmd:"make suite",yield_time_ms:30000}); text(JSON.stringify(r));'),
                 {"timestamp": "U02", "type": "response_item", "payload": {"type": "custom_tool_call_output", "call_id": "w1",
                                                                         "output": "Script running with cell ID 1\nOutput:\n"}},
                 {"timestamp": "U03", "type": "response_item", "payload": {"type": "function_call", "name": "wait", "call_id": "w2",
                                                                         "arguments": json.dumps({"cell_id": "1"})}},
                 back("U04", "w2", {"session_id": 58956, "output": "start\n"}),          # a wait on the cell gives its session
                 done("U05", 93130, "completed", 0, "python3 long_run.py", 60),          # its start never printed: long, so shown
                 done("U06", 555, "completed", 0, "ls", 0),                              # ended at once, start unseen: not shown
                 done("U07", 777, "completed", 0, "npm test", 45),                       # ends before the cell's output says it began
                 cell("U08", "a1", 'text(await Promise.all([tools.exec_command({cmd:"sleep 60"}), tools.exec_command({cmd:"sleep 90"})]));'),
                 back("U09", "a1", [{"session_id": 101, "output": ""}, {"session_id": 102, "output": ""}]),
                 cell("U10", "m1", 'text(await tools.exec_command({cmd:"echo released"})); text(await tools.write_stdin({session_id:999,chars:""}));'),
                 back("U11", "m1", {"exit_code": 0, "output": "released\n"}, {"session_id": 999, "output": ""}),
                 cell("U12", "n1", 'text(await tools.exec_command({cmd:"npm test",yield_time_ms:1000}));'),
                 back("U13", "n1", {"session_id": 777, "output": ""}),
                 cell("U14", "j1", 'text(await tools.exec_command({cmd:"cat data.json"}));'),
                 {"timestamp": "U15", "type": "response_item", "payload": {"type": "custom_tool_call_output", "call_id": "j1", "output": [
                     {"type": "input_text", "text": json.dumps({"session_id": 31337})}]}}]   # a command's own JSON: no tool result
        path.write_text("".join(json.dumps(l) + "\n" for l in lines))
        got = providers.get("codex").background(str(path))
        found = {t["what"]: (t["state"], t["exit"]) for t in got}
        self.assertEqual(found, {"make suite": ("running", None), "python3 long_run.py": ("completed", 0), "npm test": ("completed", 0),
                                 "sleep 60": ("running", None), "sleep 90": ("running", None)},
                         "a wait's session, an end whose start was unseen, an end read first, each of several by its own name; "
                         "no start for a poll, none for a quick end unseen, none from a command's own output")


    def test_codex_time_at_work_is_its_own_turns_lengths(self):
        import sqlite3
        codex = providers.get("codex")
        home = self.root / "codexhome2"
        home.mkdir()
        at = lambda t: time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(t))
        ev = lambda t, kind, **kw: json.dumps({"timestamp": at(t), "type": "event_msg", "payload": dict(type=kind, **kw)}) + "\n"
        item = lambda t: json.dumps({"timestamp": at(t), "type": "response_item", "payload": {"type": "message"}}) + "\n"
        main = home / "main.jsonl"
        main.write_text(ev(1000, "task_started") + ev(1006, "task_complete", turn_id="t1", duration_ms=6000)
                        + ev(2000, "task_started") + ev(2003, "turn_aborted", turn_id="t2", started_at=2000, completed_at=2003, duration_ms=3664)
                        + ev(9000, "task_started") + item(9030) + item(9060) + item(9060 + 2 * 3600))   # open: 60 s, then a day-long gap
        helper = home / "helper.jsonl"
        helper.write_text(ev(1000, "task_started") + ev(1500, "task_complete", duration_ms=500000))
        db = sqlite3.connect(home / "state_5.sqlite")
        db.execute("CREATE TABLE threads (id TEXT, rollout_path TEXT, cwd TEXT, source TEXT)")
        here = str(board.workdir(self.root).resolve())
        db.executemany("INSERT INTO threads VALUES (?,?,?,?)", [
            ("m", str(main), here, '"cli"'),
            ("h", str(helper), here, json.dumps({"subagent": {"thread_spawn": {"parent_thread_id": "x"}}}, separators=(",", ":"))),
            ("o", str(helper), "/elsewhere", '"cli"')])
        db.commit(); db.close()
        # the same conversation moved to colony's own host: a copy of its history there, and its later work
        host = board.home() / "codex-remote" / "h1"
        host.mkdir(parents=True)
        copy = host / "main.jsonl"
        copy.write_text(ev(1000, "task_started") + ev(1006, "task_complete", turn_id="t1", duration_ms=6000)
                        + ev(2000, "task_started") + ev(2003, "turn_aborted", turn_id="t2", started_at=2000, completed_at=2003, duration_ms=3664)
                        + ev(3000, "task_started") + ev(3010, "task_complete", turn_id="t3", duration_ms=10000))
        db = sqlite3.connect(host / "state_5.sqlite")
        db.execute("CREATE TABLE threads (id TEXT, rollout_path TEXT, cwd TEXT, source TEXT)")
        db.execute("INSERT INTO threads VALUES (?,?,?,?)", ("m", str(copy), here, '"cli"'))
        db.commit(); db.close()
        with patch.object(type(codex), "config_home", lambda self: home):
            self.assertAlmostEqual(codex.active_seconds(self.root), 6 + 3.664 + 10 + 60, places=2,
                                   msg="its turns as Codex timed them, each once, an open one by its lines; not its helpers, nor elsewhere")
            with main.open("a") as f:
                f.write(ev(9000 + 2 * 3600 + 10, "task_complete", turn_id="t4", duration_ms=120000) + '{"timestamp":"half a li')
            self.assertAlmostEqual(codex.active_seconds(self.root), 6 + 3.664 + 10 + 120, places=2, msg="read on as it grows")
            # the old copy stopped mid-turn; the host's copy saw that turn close: counted once, as it closed
            with main.open("a") as f:
                f.write('ay"}\n' + ev(20000, "task_started", turn_id="t5") + item(20015) + item(20030))
            with copy.open("a") as f:
                f.write(ev(20000, "task_started", turn_id="t5") + ev(20050, "task_complete", turn_id="t5", duration_ms=50000))
            self.assertAlmostEqual(codex.active_seconds(self.root), 6 + 3.664 + 10 + 120 + 50, places=2,
                                   msg="a turn closed in one copy is not also an open one in another (colony-codex's review)")
            # both copies mid-turn on the same turn: counted once, as far as the copy read further shows it
            with main.open("a") as f:
                f.write(ev(30000, "task_started", turn_id="t6") + item(30005))
            with copy.open("a") as f:
                f.write(ev(30000, "task_started", turn_id="t6") + item(30015))
            self.assertAlmostEqual(codex.active_seconds(self.root), 6 + 3.664 + 10 + 120 + 50 + 15, places=2)


    def test_each_program_is_named_by_its_own_app(self):
        board.track(self.root)
        board.project_settings(self.root, {"provider": "codex"})
        self.assertIn("Reach it from ChatGPT", board.project_settings_form(0, board.project_settings(self.root)[1], root=self.root))
        self.assertEqual(board.app_reach(), "Codex projects are in the ChatGPT app once each is paired.",
                         "no Claude app named where no project runs on Claude Code")
        board.project_settings(self.root, {"provider": "claude"})
        self.assertIn("Remote Control", board.project_settings_form(0, board.project_settings(self.root)[1], root=self.root))
        self.assertIn("Claude Code projects are also in the Claude app", board.app_reach())


class GlanceTest(BoardBase):
    def tearDown(self):
        console.stop(self.root)
        super().tearDown()

    def test_the_status_is_read_off_the_screen(self):
        claude = providers.get("claude")
        self.assertEqual(claude.classify("✻ Reading files… (esc to interrupt)"), "working")
        self.assertEqual(claude.classify("Do you want to make this edit?\n❯ 1. Yes"), "needs you")
        self.assertEqual(claude.classify("│ > │"), "idle")
        self.assertEqual(claude.classify("✻ Calculating… (thinking with high effort)\n❯\n⏵⏵ bypass permissions on · esc…"),
                         "working", "a phone-width window cuts the status line; the spinner still says working")
        self.assertEqual(claude.classify("✻ Worked for 3s · done 10:58 PM\n❯ "), "idle")
        act = claude.activity("* Waiting for 4 background agents to finish\n  ● main\n  ○ general-purpose    7m 0s · ↓ 138.2k tokens\n")
        self.assertEqual(act["line"], "Waiting for 4 background agents to finish")
        self.assertEqual([(a["name"], a["current"]) for a in act["agents"]], [("main", True), ("general-purpose", False)])
        self.assertEqual(act["agents"][1]["detail"], "7m 0s · ↓ 138.2k tokens")
        self.assertEqual(claude.classify("* Waiting for 4 background agents to finish\n❯ "), "working", "its agents are at work")
        # its turn over, its helpers still at work: listed under the box until each ends, and the board says so
        from colony import chat
        rule = "─" * 48
        helped = (f"✻ Worked for 9s\n{rule}\n❯ \n{rule}\n  ⏵⏵ bypass permissions on · 2 shells · 1 feedback draft\n\n  ● main\n"
                  "  ◯ colony-rote  Check the menu" + " " * 40 + "7s · ↓ 41.1k tokens\n")
        snap = {"state": claude.classify(helped), "lines": ["⏵⏵ bypass permissions on · 2 shells"], "activity": claude.activity(helped)}
        self.assertEqual(snap["state"], "idle", "what decides when to write to it keeps the screen's own state")
        self.assertEqual(chat.helpers(snap), [{"name": "colony-rote", "what": "Check the menu", "stats": "7s · ↓ 41.1k tokens"}])
        self.assertEqual(board.seen(snap)["state"], "working")
        self.assertEqual(board.seen(snap)["behind"], "1 helper, 2 shells running")
        self.assertNotIn("behind", board.seen(dict(snap, activity={"agents": []}, lines=["⏵⏵ bypass permissions on"])))
        rule = "─" * 48
        foot = f"\n{rule}\n❯ \n{rule}\n  ⏵⏵ bypass permissions on · 1 shell · ← for agents"
        waited = "✻ Waiting for 2 background agents to finish\n\n● Agent \"R50\" failed: session limit\n  ⎿  resets 5:40pm\n"
        self.assertEqual(claude.classify(waited + "\n✻ Baked for 38m 16s · done 3:29 PM\n" + foot), "idle",
                         "a passed spinner line in the transcript is history, not work")
        self.assertEqual(claude.classify(waited + foot), "idle", "nor when what came after it isn't a spinner")
        self.assertEqual(claude.classify("● Done.\n✻ Waiting for 1 background agent to finish\n  ⎿  Tip: /agents\n" + foot),
                         "working", "the live spinner sits just above the box")
        self.assertEqual(claude.classify("✻ Calculating… (12s · ↓ 1k tokens)\n  ⎿  ☐ fix the bug\n" + foot), "working")
        asked = f"  Do you want sales orders written up as a spec row?\n\n{rule}\n❯ \n{rule}\n  ⏵⏵ bypass permissions on · …\n  ● main"
        self.assertEqual(claude.classify(asked), "idle", "its own question above the typing box is for the person to type to")
        labelled = ("  Do you want that after you've judged this room, or\n  should the current room go to you?\n"
                    "✻ Brewed for 25m 51s · done 12:20 PM\n" + "─" * 38 + " Holo-emitter ─\n❯ \n" + "─" * 53
                    + "\n  ⏵⏵ bypass permissions on (shift+tab to cycle) · …")
        self.assertEqual(claude.classify(labelled), "idle", "a rule labelled with the session's name is still the box's")
        self.assertEqual(claude.draft(labelled), "")
        dialog = f"{rule}\n Edit file\n Do you want to make this edit to a.py?\n ❯ 1. Yes\n   2. No\n\n Esc to cancel"
        multi = ("←  ☐ Support plan  ✔ Submit  →\nWhich changes do you accept?\n❯ 1. [ ] Rank by payoff\n     Apply cost per result.\n"
                 "  2. [ ] Add county benefits\n     County runs CalFresh.\n  3. [ ] Type something\n  Submit\n"
                 "  4. Chat about this\n  Enter to select · ↑/↓ to navigate · Esc to cancel")
        self.assertEqual(claude.choice(multi)[1][-2:], ["Submit", "Chat about this"])
        self.assertEqual(claude.choose(multi, "Submit"), ["Down"] * 3 + ["Enter"], "a multi-select's unnumbered Submit is reached")
        self.assertEqual(claude.choose(multi, "county"), ["Down", "Enter"])
        self.assertEqual(claude.classify(f"❯ fix the bug\n\n● Editing.\n{dialog}"), "needs you",
                         "a choice takes the box's place; a past prompt above doesn't hide it")
        rule = "─" * 60
        fruit = (f"❯ [colony] You have mail from another project.\n{rule}\n←  ☐ Fruit  ✔ Submit  →\n\n"
                 "Which fruits should I pack for the trip tomorrow?\n\n❯ 1. [ ] Apples\n         crisp and sweet\n"
                 "  2. [ ] Bananas\n         soft\n  3. [ ] Cherries\n         small\n  4. [ ] Type something\n     Submit\n"
                 f"{rule}\n  5. Chat about this\n\nEnter to select · ↑/↓ to navigate · Esc to cancel")
        question, options, here = claude.choice(fruit)
        self.assertEqual(question, ["Which fruits should I pack for the trip tomorrow?"],
                         "its question alone: not its tabs, its rules, nor what was typed above it (the person's screenshot)")
        self.assertEqual(options, ["☐ Apples", "☐ Bananas", "☐ Cherries", "☐ Type something", "Submit"])
        self.assertEqual(claude.choose(fruit, "Submit"), ["Down"] * 4 + ["Enter"], "Submit, set in under the options")
        self.assertEqual(claude.choose(fruit, "☐ Bananas"), ["Down", "Enter"], "an option by its words, ticked or not")
        ticked = fruit.replace("❯ 1. [ ]", "  1. [✔]").replace("     Submit", "❯    Submit")
        self.assertEqual(claude.choice(ticked)[1][0], "☑ Apples")
        self.assertEqual(claude.choice(ticked)[2], 4)
        self.assertEqual(claude.classify(ticked), "needs you", "still asking with its last row highlighted")
        drink = (f"{rule}\n ☐ Drink\n\nWhich drink?\n\n❯ 1. Tea\n     hot\n  2. Coffee\n     strong\n"
                 f"  3. Type something.\n{rule}\n  4. Chat about this\n\nEnter to select · ↑/↓ to navigate · Esc to cancel")
        self.assertEqual(claude.choice(drink)[:2], (["Which drink?"], ["Tea", "Coffee", "Type something."]))
        self.assertEqual(claude.classify(drink.replace("❯ 1.", "  1.").replace("  2. Coffee", "❯ 2. Coffee")), "needs you",
                         "asking with any option highlighted, not only the first")
        review = (f"{rule}\n←  ☒ Fruit  ✔ Submit  →\n\nReview your answers\n\n ● Which fruits should I pack?\n   → Apples\n\n"
                  "Ready to submit your answers?\n\n❯ 1. Submit answers\n  2. Cancel")
        self.assertEqual(claude.choice(review)[1], ["Submit answers", "Cancel"])

    def test_codex_screens_are_read_as_codex_draws_them(self):
        codex = providers.get("codex")
        foot = "  gpt-6-astra medium · /home/k/Projects/plants"
        idle = f"› Reply with just the word ok\n• ok\n\x1b[1m›\x1b[0m \x1b[2mAsk Codex to do anything\x1b[0m\n{foot}"
        working = f"› Reply with just the word ok\n• Working (1s • esc to interrupt)\n› Ask Codex to do anything\n{foot}"
        trust = ("> You are in /home/k/Projects/plants\n  Do you trust the contents of this directory?\n"
                 "› 1. Yes, continue\n  2. No, quit\n  Press enter to continue")
        self.assertEqual(codex.classify(idle), "idle")
        self.assertEqual(codex.classify(working), "working")
        self.assertEqual(codex.activity(working)["line"], "Working (1s • esc to interrupt)")
        self.assertEqual(codex.classify(trust), "needs you")
        self.assertEqual(codex.choice(trust)[1:], (["Yes, continue", "No, quit"], 0))
        self.assertEqual(codex.choose(trust, "No"), ["Down", "Enter"])
        # its subagent picker, opened by the agent, is drawn as a choice: no question for the person while it is open
        picker = ("    ASSISTANT_MESSAGE_PHASES [{'phase': 'commentary', 'status':\n    +64 lines (^t to view transcript)\n"
                  "Subagents\nSelect an agent to watch. alt+← previous, alt+→ next.\n"
                  "› 1. Main [default] (current) 01a0e7ee-e226\n  2. /root/codex_ui_subject 01a18035-69ac\n")
        self.assertEqual(codex.classify(picker), "idle")
        self.assertIsNone(codex.choice(picker))
        asked = picker.replace("Select an agent", "Watched an agent") + "• Ran ls\n" + trust
        self.assertEqual(codex.classify(asked), "needs you")
        self.assertEqual(codex.classify(picker + "› Ask Codex to do anything\n" + trust), "needs you",
                         "an approval asked after the picker closed is the person's")
        self.assertEqual(codex.draft(idle), "", "its dim hint isn't a draft; a past prompt above isn't either")
        self.assertEqual(codex.draft(idle.replace("\x1b[2mAsk Codex to do anything\x1b[0m", "half written")), "half written")
        self.assertIsNone(codex.draft(trust.replace("›", " ")))
        cmd = codex.command("plants", {"permissions": "plan", "model": "gpt-6-astra", "effort": "high"})
        self.assertTrue(cmd.startswith("codex --no-alt-screen"), "inline, so its console keeps scrollback")
        for part in ("-s read-only", "-m gpt-6-astra", "model_reasoning_effort=high"):
            self.assertIn(part, cmd)
        self.assertIn(f"--add-dir {board.home()}", codex.command("plants", {"permissions": "ask"}),
                      "sandboxed, it may still write colony's records, so notes and mail work")

    def test_a_project_can_run_on_codex(self):
        r = self.cli("track", ".", "--provider", "codex")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(board.project_settings(self.root)[0]["provider"], "codex")
        agents = (self.root / "AGENTS.md").read_text()
        self.assertIn("## This project is part of a colony", agents, "the protocol where Codex reads it")
        self.assertIn("colony notes --deliver", agents, "manual fallback until hooks are trusted")
        self.assertNotIn("## This project is part of a colony", (self.root / "CLAUDE.md").read_text())
        self.assertTrue(providers.of(self.root).wired(self.root))
        self.assertIn("(colony knows: claude, codex)", board.SETTING_HELP["provider"])

    def test_two_projects_share_one_folder_each_its_own(self):
        board.track(self.root)
        board.set_setting("messaging", "on")
        r = self.cli("track", ".", "--name", "plants-codex", "--provider", "codex", "--role", "helper")
        self.assertEqual(r.returncode, 0, r.stderr)
        twin = board.home() / "agents" / "plants-codex"
        self.assertEqual(sorted(p.name for p in board.projects()), ["plants", "plants-codex"])
        self.assertEqual(board.workdir(twin), self.root.resolve())
        self.assertEqual(board.project_settings(twin)[0]["provider"], "codex")
        agents = (self.root / "AGENTS.md").read_text()
        self.assertNotIn("only plants is the lead", agents, "who leads arrives fresh at each session start, never stale in a file")
        self.assertIn(str(self.root / "ROADMAP.md"), agents, "one canonical roadmap")
        self.assertFalse((twin / "ROADMAP.md").exists())
        self.assertNotIn("plants-codex", (self.root / "CLAUDE.md").read_text(), "the folder's own agent reads its own")
        self.assertNotEqual(console.session_name(twin), console.session_name(self.root))
        # A command in its console acts as it; the same command in a plain shell in the folder acts as plants.
        as_twin = lambda *a: subprocess.run([sys.executable, "-m", "colony", *a], cwd=self.root, capture_output=True, text=True,
                                            env=dict(os.environ, PYTHONPATH=str(ROOT), COLONY_PROJECT=str(twin)))
        self.assertIn("only plants is the lead", as_twin("notes", "--deliver", "--session").stdout)
        as_twin("send", "plants", "Which sprites do you need first?", "--ask")
        [m] = mail.inbox(self.root)
        self.assertEqual((m["from"], m["to"]), ("plants-codex", "plants"))
        board.add_note(twin, None, "Introduce yourself to plants.", author='person')
        self.assertIn("Introduce yourself", as_twin("notes", "--deliver").stdout)
        self.assertFalse(any(n["author"] == "person" for n in board.notes(self.root)), "personal notes remain scoped")
        r = self.cli("track", ".", "--name", "plants-two", "--provider", "claude", "--role", "helper")
        self.assertNotEqual(r.returncode, 0, "a second Claude would read the same CLAUDE.md")
        self.assertIn("reads CLAUDE.md", r.stderr)
        console.ensure(twin)
        here = subprocess.run(["tmux", "display", "-p", "-t", console.session_name(twin), "#{pane_current_path}"],
                              capture_output=True, text=True).stdout.strip()
        self.assertEqual(Path(here).resolve(), self.root.resolve(), "its console works in the shared folder")
        console.stop(twin)

    def test_codex_wiring_preserves_hooks_and_repairs_incomplete_wiring(self):
        codex = providers.get("codex")
        folder = self.root / ".codex"
        folder.mkdir()
        settings = folder / "hooks.json"
        existing = {"matcher": "startup", "hooks": [{"type": "command", "command": "echo personal"}]}
        settings.write_text(json.dumps({"description": "mine", "hooks": {"SessionStart": [existing]}}))
        config = folder / "config.toml"
        config.write_text('model = "my-model"\n')
        codex.wire(self.root, board.PROTOCOL)
        codex.wire(self.root, board.PROTOCOL)
        cfg = json.loads(settings.read_text())
        self.assertEqual(cfg["description"], "mine")
        self.assertEqual(cfg["hooks"]["SessionStart"][0], existing)
        self.assertEqual(len(cfg["hooks"]["SessionStart"]), 1)
        self.assertEqual(config.read_text(), 'model = "my-model"\n')
        self.assertTrue(codex.wired(self.root))
        cfg["hooks"]["UserPromptSubmit"] = [{"hooks": [{"type": "command", "command": codex.hooks["UserPromptSubmit"]}]}]
        settings.write_text(json.dumps(cfg))
        self.assertFalse(codex.wired(self.root), "old file hooks must be removed to avoid duplicate delivery")
        codex.wire(self.root, board.PROTOCOL)
        self.assertTrue(codex.wired(self.root))
        settings.unlink()
        self.assertTrue(codex.wired(self.root), "launch flags provide the hooks without a project hooks file")

    def codex_launch_hooks(self, resume=None):
        import shlex, tomllib
        args = shlex.split(providers.get("codex").command("plants", {}, resume=resume))
        hooks = {}
        for i, arg in enumerate(args[:-1]):
            if arg == "-c" and args[i + 1].startswith("hooks."):
                hooks.update(tomllib.loads(args[i + 1])["hooks"])
        return hooks

    def test_codex_fresh_and_resumed_commands_supply_guarded_synchronous_hooks(self):
        for resume in (None, "saved-conversation"):
            hooks = self.codex_launch_hooks(resume)
            self.assertEqual(set(hooks), {"SessionStart", "UserPromptSubmit", "Stop", "PreCompact", "PreToolUse"})
            for event, groups in hooks.items():
                self.assertEqual(groups, providers.hook_entries(providers.get("codex"))[event])

    def test_codex_hooks_deliver_record_questions_and_remember_resume(self):
        import shlex
        self.assertEqual(self.cli("track", ".", "--provider", "codex").returncode, 0)
        codex = providers.get("codex")
        # Stand-in CLI drives exactly the installed hook commands, with this checkout's colony on PATH.
        bindir = Path(self.tmp.name) / "bin"
        bindir.mkdir()
        launcher = bindir / "colony"
        launcher.write_text(f"#!/bin/sh\nexec {shlex.quote(sys.executable)} -m colony \"$@\"\n")
        launcher.chmod(0o755)
        env = dict(os.environ, PYTHONPATH=str(ROOT), PATH=str(bindir) + os.pathsep + os.environ["PATH"])
        transcript = self.root / "session.jsonl"
        transcript.write_text("{}\n")
        payload = {"session_id": "codex-session", "transcript_path": str(transcript), "cwd": str(self.root)}
        hooks = self.codex_launch_hooks()

        def run(event, **extra):
            output = []
            for entry in hooks[event]:
                for hook in entry['hooks']:
                    result = subprocess.run(hook['command'], shell=True, cwd=self.root, env=env, text=True,
                                            input=json.dumps(dict(payload, hook_event_name=event, **extra)), capture_output=True)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    output.append(result.stdout)
            return ''.join(output)

        board.add_note(self.root, {}, "Use blue pots.", author='person')
        self.assertNotIn("Use blue pots.", run("SessionStart"))
        self.assertIsNone(console.last_conversation(self.root), "personal sessions do not replace the board console")
        env["COLONY_CONSOLE"] = console.session_name(self.root)
        self.assertNotIn("Use blue pots.", run("SessionStart"), "a session's start starts no turn: new notes wait")
        self.assertEqual(console.last_conversation(self.root), "codex-session")
        board.add_note(self.root, {}, "Use clay pots.", author='person')
        prompt = run("UserPromptSubmit", prompt="[colony] Notes arrived")
        self.assertIn("Use blue pots.", prompt, "handed over with the prompt the watcher types")
        self.assertIn("Use clay pots.", prompt)
        final = {"turn_id": "turn-1", "last_assistant_message": "Ready. Which pot size do you want?"}
        board.mark_needs_you(self.root)                      # the agent said its turn asks (colony needs-you)
        self.assertEqual(json.loads(run("Stop", **final)), {})
        run("Stop", **final)
        self.assertEqual(len(board.asks(self.root)), 1, "a duplicate Stop cannot duplicate the question")
        self.assertEqual(board.asks(self.root)[0]["text"], final["last_assistant_message"])
        run("UserPromptSubmit", prompt="[colony] You have mail")
        self.assertEqual(len(board.asks(self.root)), 1, "a board nudge is not the person's answer")
        run("UserPromptSubmit", prompt="The large one")
        self.assertEqual(board.asks(self.root), [])
        run("Stop", turn_id="turn-2", last_assistant_message=None)
        self.assertEqual(board.asks(self.root), [])
        saved, console.COMMAND = console.COMMAND, None
        try:
            self.assertEqual(shlex.split(console.command("plants", self.root))[-2:], ["--resume", "codex-session"])
            transcript.unlink()
            self.assertNotIn("resume", shlex.split(console.command("plants", self.root)))
        finally:
            console.COMMAND = saved
        self.assertEqual(shlex.split(codex.command("plants", {}, resume="name with ' quotes"))[-1], "name with ' quotes")

    def test_codex_retires_file_hooks_without_removing_personal_hooks(self):
        codex = providers.get("codex")
        codex.wire(self.root, board.PROTOCOL)
        path = self.root / ".codex" / "hooks.json"
        path.parent.mkdir(exist_ok=True)
        cfg = {"hooks": {}}
        for event, command in codex.legacy_hooks.items():
            cfg["hooks"][event] = [{"hooks": [{"type": "command", "command": command},
                                               {"type": "command", "command": codex.hooks[event]},
                                               {"type": "command", "command": "echo personal"}]}]
        path.write_text(json.dumps(cfg))
        self.assertFalse(codex.wired(self.root))
        codex.wire(self.root, board.PROTOCOL)
        codex.wire(self.root, board.PROTOCOL)
        cfg = json.loads(path.read_text())
        for event, command in codex.legacy_hooks.items():
            self.assertEqual([h["command"] for e in cfg["hooks"][event] for h in e["hooks"]],
                             ["echo personal"])
        self.assertTrue(codex.wired(self.root))

    def test_codex_worktree_wiring_does_not_write_the_main_checkout(self):
        codex = providers.get("codex")
        main_hooks = self.root / ".codex" / "hooks.json"
        main_hooks.parent.mkdir()
        main_hooks.write_text('{"hooks":{"SessionStart":[{"hooks":[{"type":"command","command":"echo personal"}]}]}}')
        before = main_hooks.read_bytes()
        worktree = Path(self.tmp.name) / "linked"
        self.git("worktree", "add", "-b", "linked", str(worktree))
        self.assertTrue((worktree / ".git").is_file())
        codex.wire(worktree, board.PROTOCOL)
        self.assertTrue(codex.wired(worktree))
        self.assertFalse((worktree / ".codex" / "hooks.json").exists(), "launch configuration does not need a file hook")
        self.assertEqual(main_hooks.read_bytes(), before)
        self.assertEqual(set(self.codex_launch_hooks()), {"SessionStart", "UserPromptSubmit", "Stop", "PreCompact", "PreToolUse"})

    def test_a_scratch_session_inheriting_the_console_cannot_claim_its_project(self):
        from colony import context
        board.set_setting("provider", "claude")
        board.track(self.root)
        scratch = Path(self.tmp.name) / "scratch"
        scratch.mkdir()
        old, foreign = self.root / "own.jsonl", scratch / "test.jsonl"
        for file in (old, foreign):
            file.write_text(json.dumps(dict(type='user', message=dict(content='fixture'))) + '\n')
        context_path = context.file(self.root, 'context-session.json')
        own = dict(provider='claude', id='own', path=str(old))
        board.save_json(context_path, own)
        console.remember(self.root, 'own', str(old))
        note = board.add_note(self.root, None, "Only for the real session", author='person')
        env = dict(os.environ, PYTHONPATH=str(ROOT), COLONY_PROJECT=str(self.root),
                   COLONY_CONSOLE=console.session_name(self.root))
        payload = dict(session_id='scratch-test', transcript_path=str(foreign), hook_event_name='SessionStart')
        for fields in ({'cwd': str(scratch)}, {}):
            with self.subTest(fields=fields):
                result = subprocess.run([sys.executable, '-m', 'colony', 'notes', '--deliver', '--session'],
                                        cwd=scratch, env=env, input=json.dumps(dict(payload, **fields)),
                                        capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(json.loads(context_path.read_text()), own)
                self.assertEqual(console.last_conversation(self.root), 'own')
                self.assertIn(note['id'], [n['id'] for n in board.open_notes(self.root)])
        result = subprocess.run([sys.executable, '-m', 'colony', 'notes', '--deliver', '--session'],
                                cwd=self.root, env=env, input=json.dumps(dict(payload, cwd=str(self.root))),
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(context_path.read_text())['id'], 'scratch-test')

    def test_codex_hooks_in_shared_folder_only_act_for_matching_board_console(self):
        board.track(self.root)
        self.assertEqual(self.cli("track", ".", "--name", "plants-codex", "--provider", "codex", "--role", "helper").returncode, 0)
        twin = board.home() / "agents" / "plants-codex"
        for root in (self.root, twin):
            board.add_note(root, None, "Private note for " + root.name, author='person')
            board.record_ask(root, "earlier", "Which pot do you want?")
            board.append(root, mail.FILE, {"type": "message", "id": "mail-" + root.name, "at": board.now(),
                         "from": "other", "to": root.name, "text": "Private mail for " + root.name,
                         "ask": False, "re": None, "urgent": False})
        snapshot = lambda root: {f.name: f.read_bytes() for f in (root / ".board").iterdir() if f.is_file()}
        original, twin_original = snapshot(self.root), snapshot(twin)
        env = {k: v for k, v in os.environ.items() if k not in ("COLONY_PROJECT", "COLONY_CONSOLE")}

        def hook(command, markers, **payload):
            return subprocess.run([sys.executable, "-m", "colony", *command], cwd=self.root,
                                  env=dict(env, PYTHONPATH=str(ROOT), **markers), input=json.dumps(payload),
                                  text=True, capture_output=True)

        delivery = ["notes", "--deliver", "--console", "codex"]
        for markers in ({}, {"COLONY_CONSOLE": console.session_name(self.root)},
                        {"COLONY_PROJECT": str(twin)},
                        {"COLONY_PROJECT": str(twin), "COLONY_CONSOLE": console.session_name(self.root)}):
            result = hook(delivery, markers, prompt="A personal session's prompt")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("Colony hook skipped", result.stdout)
            self.assertNotIn("Private", result.stdout)
            result = hook(["turn", "--console", "codex"], markers,
                          turn_id="foreign", last_assistant_message="Foreign question?")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout, "", "Stop's JSON acknowledgment is supplied by the hook command")
            self.assertEqual(snapshot(self.root), original)
            self.assertEqual(snapshot(twin), twin_original, "skipped hooks do not consume notes/mail or change questions")
        markers = {"COLONY_PROJECT": str(twin), "COLONY_CONSOLE": console.session_name(twin)}
        result = hook(delivery, markers, prompt="The large pot")
        self.assertIn("Private note for plants-codex", result.stdout)
        self.assertIn("Private mail for plants-codex", result.stdout)
        self.assertEqual(board.asks(twin), [])
        board.mark_needs_you(twin)
        hook(["turn", "--console", "codex"], markers, turn_id="own", last_assistant_message="What color?")
        self.assertEqual(board.asks(twin)[0]["text"], "What color?")
        self.assertEqual(snapshot(self.root), original, "the other agent's records remain untouched")
        board.add_note(twin, None, "Explicit manual delivery", author='person')
        self.assertIn("Explicit manual delivery", hook(["notes", "--deliver"], {"COLONY_PROJECT": str(twin)}).stdout)

    def test_a_machine_with_only_codex_runs_everything_on_codex(self):
        bin_ = Path(self.tmp.name) / "bin"
        bin_.mkdir()
        (bin_ / "codex").write_text("#!/bin/sh\nsleep 60\n")          # codex is here, claude isn't
        (bin_ / "codex").chmod(0o755)
        for prog in ("git", "tmux", "sh", "sleep", "dirname"):          # what colony runs, and no claude
            (bin_ / prog).symlink_to(shutil.which(prog))
        saved = (os.environ["PATH"], os.environ.pop("COLONY_CONSOLE_CMD"), console.COMMAND)
        os.environ["PATH"], console.COMMAND = str(bin_), None
        try:
            claude, codex = providers.get("claude"), providers.get("codex")
            self.assertFalse(providers.installed(claude))
            self.assertTrue(providers.installed(codex))
            board.track(self.root)                          # on Claude Code, whose program isn't here
            name = console.ensure(self.root)
            self.assertFalse(console.live(self.root), "no console that would only die")
            self.assertEqual(console.snapshot(self.root)["lines"], [providers.missing(claude)], "off, and why")
            self.assertFalse(console.type_into(name, "hello"), "nothing typed into a console that isn't there")
            page = board.render(board.registry(), 0, "console")
            self.assertIn("Claude Code isn&#x27;t installed on this machine", page)
            self.assertIn("so its console can't start", page)
            self.assertIn("Claude Code (not installed)</option>", board.settings_panel(0, self.root), "the forms say so")
            self.assertIn("Codex", board.settle_provider(), "the default moves to what is here")
            self.assertEqual(board.registry()["settings"]["provider"], "codex")
            self.assertIsNone(board.settle_provider(), "once")
            env = dict(os.environ, PYTHONPATH=str(ROOT))
            run = lambda *a: subprocess.run([sys.executable, "-m", "colony", *a], cwd=self.root, capture_output=True, text=True, env=env)
            r = run("new", "garden", "--provider", "claude", "--in", self.tmp.name)
            self.assertNotEqual(r.returncode, 0)
            self.assertIn("Claude Code isn't installed on this machine", r.stderr)
            self.assertFalse((Path(self.tmp.name) / "garden").exists(), "refused before anything was made")
            board.project_settings(self.root, {"provider": "claude"})     # a project set to what isn't here
            out = run("doctor").stdout
            self.assertIn("note  Claude Code (claude) not installed", out)
            self.assertIn("ok    Codex (codex) installed", out)
            self.assertIn("plants: Claude Code isn't installed", out)
            check = subprocess.run(["sh", "-c", 'command -v claude >/dev/null || command -v codex >/dev/null && echo enough'],
                                   capture_output=True, text=True)
            self.assertEqual(check.stdout.strip(), "enough", "start's own test: codex alone is enough")
            self.assertIn("command -v claude >/dev/null || command -v codex >/dev/null", (ROOT / "start").read_text())
        finally:
            os.environ["PATH"], os.environ["COLONY_CONSOLE_CMD"], console.COMMAND = saved

    def test_the_person_ticks_which_agent_programs_colony_uses(self):
        board.track(self.root)
        board.project_settings(self.root, {"provider": "codex"})       # a project already on Codex
        board.set_setting("provider", "codex")
        board.set_setting("providers", "claude")                        # Codex off
        s = board.registry()["settings"]
        self.assertEqual((s["providers"], s["provider"]), (["claude"], "claude"), "the default moves to one that's on")
        self.assertFalse(providers.usable(providers.get("codex")))
        self.assertIn("Codex (off in Settings)</option>", board.add_project_page(board.registry(), "new", ""))
        r = self.cli("new", "garden", "--provider", "codex", "--in", self.tmp.name)
        self.assertIn("Codex is off in colony's Settings", r.stderr)
        page = board.settings_page(board.registry())
        self.assertIn("<span class='sttl'>Agent programs</span>", page)
        # Settings is folded into parts; one form's fields sit in the parts they belong to, so a save anywhere keeps the rest
        self.assertIn("<form id='opts' method='post' action='/options'></form>", page)
        for field in ("safe_pause", "permissions", "lan", "auto_balance"):
            self.assertRegex(page, f"form='opts'[^>]* name='{field}'")
        self.assertIn("name='on' value='claude' checked", page)
        self.assertIn("off, but 1 project still run on it (plants)", page, "unticking breaks nothing that runs")
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), board.Handler)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        try:
            post = lambda data: urllib.request.urlopen(urllib.request.Request(
                f"http://127.0.0.1:{httpd.server_address[1]}/providers", data=data.encode()))
            post("")
            self.assertEqual(board.registry()["settings"]["providers"], ["claude"], "none ticked: at least one stays on")
            post("on=claude&on=codex")
            self.assertIsNone(board.registry()["settings"]["providers"], "all on again")
        finally:
            httpd.shutdown()
            httpd.server_close()
        self.assertIn("providers", self.cli("settings").stdout)

    def test_each_program_is_asked_which_models_it_can_run_and_only_confirmed_ones_are_offered(self):
        calls = []
        def run(cmd, cwd=None):
            calls.append(cmd)
            if "--model" not in cmd:
                return "claude-opus-5-5\nclaude-sonnet-5-5\nclaude-made-up-9"      # what it says it can run
            model = cmd[cmd.index("--model") + 1]
            real = {"claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-4-5-20251001"}
            return json.dumps({"modelUsage": {model: {}}}) if model in real else "There's an issue with the selected model"
        home = Path(self.tmp.name) / "userhome"
        menu = home / ".claude" / "cache" / "model-catalog"
        menu.mkdir(parents=True)
        (menu / "acct-cc.json").write_text(json.dumps({"catalog": {"config": {"models": [
            {"id": "claude-opus-5-5", "name": "Opus 5.5", "section": "main",
             "thinking": {"effort_options": [{"id": "low"}, {"id": "medium"}, {"id": "high"}]}},
            {"id": "claude-haiku-4-5-20251001", "name": "Haiku 4.5", "section": "main"},
            {"id": "claude-opus-4-6", "name": "Opus 4.6", "section": "overflow"}]}}}))
        saved_home, os.environ["HOME"] = os.environ["HOME"], str(home)
        try:
            self.assertEqual(providers.get("claude").discover(), [("claude-opus-5-5", "Opus 5.5", ["low", "medium", "high"]),
                             ("claude-haiku-4-5-20251001", "Haiku 4.5", [])], "its own menu, main section, no calls")
        finally:
            os.environ["HOME"] = saved_home
        found = providers.get("claude").discover(run)
        ids = [m for m, _, _ in found]
        self.assertEqual(ids, ["claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-4-5-20251001"],
                         "asked, plus what colony knows, and only those a call confirms")
        self.assertIn(("claude-sonnet-5-5", "Sonnet 5.5"), [(m, n) for m, n, _ in found], "a new one, named")
        self.assertTrue(all("--setting-sources" in c for c in calls), "no project's settings or hooks")
        providers.discover(force=True, run=run)
        self.assertEqual([m for m, _ in providers.available(providers.get("claude"))], ids)
        board.set_setting("providers", "claude")
        self.assertEqual({k for k, _, _, _ in __import__("colony.bench").bench.lineup()}, {"claude"}, "only what's on")
        page = board.add_project_page(board.registry(), "new", "")
        self.assertIn("claude-sonnet-5-5", page)
        self.assertNotIn("<option value='claude-fable-5-1'>", page, "not confirmed here: not offered")

    def test_artificial_analysis_is_the_one_source_matched_by_name_whatever_its_spelling(self):
        from colony import bench
        entry = lambda slug, name, ii, price=5.0: {"id": slug, "slug": slug, "name": name, "model_creator": {"slug": "x"},
            "evaluations": {"artificial_analysis_intelligence_index": ii, "gpqa": 0.8, "new_benchmark": 1},
            "pricing": {"price_1m_blended_3_to_1": price}, "median_output_tokens_per_second": 60.0,
            "median_time_to_first_token_seconds": 2.5}
        data = [entry("claude-opus-5-5-high", "Claude Opus 5.5 (high)", 56), entry("claude-opus-5-5-low", "Claude Opus 5.5 (low)", 42),
                entry("claude-4-5-haiku-reasoning", "Claude 4.5 Haiku (Reasoning)", 20, 1.0),
                entry("claude-sonnet-5-5-high", "Claude Sonnet 5.5 (high)", 50),      # not claude-sonnet-5's
                entry("some-other-model", "Other", 70)]
        class Reply:
            def __init__(self, body): self.body = body
            def read(self): return self.body
            def __enter__(self): return self
            def __exit__(self, *a): pass
        seen = []
        opener = lambda req, timeout: (seen.append(req.headers), Reply(json.dumps({"status": 200, "data": data}).encode()))[1]
        self.assertIn("no Artificial Analysis key", bench.refresh(opener)["error"])
        bench.set_key("  secret-key \n")
        self.assertEqual(oct(bench.key_path().stat().st_mode & 0o777), "0o600", "readable by the person alone")
        out = bench.refresh(opener)
        self.assertIsNone(out["error"])
        self.assertEqual(seen[-1].get("X-api-key"), "secret-key")
        self.assertIn("claude-haiku-4-5-20251001", out["matched"], "Claude 4.5 Haiku is claude-haiku-4-5, any order")
        self.assertNotIn("claude-sonnet-5", out["matched"], "a spare version number: another model")
        self.assertIn("new_benchmark", out["unknown_fields"], "a field we don't know is listed, not guessed at")
        self.assertEqual(out["unmatched"], 2, "theirs that match no model here: counted, not forced")
        by = {(e["model"], e["variant"]): e for e in bench.standings()}
        self.assertEqual(by[("claude-opus-5-5", "high")]["overall"], 100)
        self.assertIn(("claude-haiku-4-5-20251001", "reasoning"), by, "a variant named by the source")
        self.assertEqual({r["source"] for e in by.values() for r in e["raw"]}, {bench.API_SOURCE}, "one source")
        self.assertIn("Connected", board.settings_page(board.registry()))
        self.assertIn("https://artificialanalysis.ai/login", board.settings_page(board.registry()), "the steps, with links")
        err = lambda req, timeout: (_ for _ in ()).throw(urllib.error.HTTPError(req.full_url, 401, "no", {}, None))
        self.assertIn("reconnect it in Settings", bench.refresh(err)["error"])
        r = subprocess.run([sys.executable, "-m", "colony", "bench", "key"], input="", capture_output=True, text=True,
                           env=dict(os.environ, PYTHONPATH=str(ROOT)))
        self.assertIn("removed", r.stdout)

    def test_start_says_what_it_needs_when_neither_program_is_here(self):
        bin_ = Path(self.tmp.name) / "bin"
        bin_.mkdir()
        for prog in ("tmux", "dirname"):
            (bin_ / prog).symlink_to(shutil.which(prog))
        r = subprocess.run(["/bin/sh", str(ROOT / "start")], capture_output=True, text=True, env={"PATH": str(bin_)})
        self.assertEqual(r.returncode, 1)
        self.assertIn("colony needs an agent program: Claude Code", r.stdout)

    def test_benchmark_cards_rank_the_lineup_and_set_each_projects_helper_tiers(self):
        from colony import bench
        from unittest.mock import patch
        board.set_setting('auto_update', 'off')  # discovery must not update installed CLIs during this fixture
        # SessionStart runs discovery in a subprocess: in-process mocks cannot
        # isolate its catalog, and a saved catalog overrides provider.models.
        config = Path(self.tmp.name) / 'claude-config'
        menu = config / 'cache' / 'model-catalog' / 'fixture-cc.json'
        menu.parent.mkdir(parents=True)
        codex_config = Path(self.tmp.name) / 'codex-config'
        homes = patch.dict(os.environ, CLAUDE_CONFIG_DIR=str(config), CODEX_HOME=str(codex_config),
                           COLONY_CODEX_SOURCE_HOME=str(codex_config))
        homes.start()
        self.addCleanup(homes.stop)
        models = [dict(id=model, name=label, section='main', thinking={'effort_options': [
            {'id': effort} for effort in ([] if model == 'claude-haiku-4-5-20251001' else providers.get('claude').efforts)]})
            for model, label in providers.get('claude').models]
        def save_catalog():
            menu.write_text(json.dumps({'catalog': {'config': {'models': models}}}))
        save_catalog()
        providers.discover(calls=False, only='claude')
        rec = lambda model, effort, value, domain="overall", source="Artificial Analysis", bench_="Intelligence Index", ver="v4", unit="points", kind="independent": dict(
            model=model, effort=effort, source=source, kind=kind, benchmark=bench_, version=ver, domain=domain,
            value=value, unit=unit, date="2026-09-28", url="https://example.com/x", note="")
        rows = [rec("claude-opus-5-5", "high", 54), rec("claude-opus-5-5", "medium", 51),
                dict(rec("claude-haiku-4-5-20251001", None, 20), note="AA variant 'Claude 4.5 Haiku (Reasoning)'"),
                rec("claude-fable-5-1", None, 99, source="Epoch AI", bench_="ECI", ver=None),      # no effort named
                rec("claude-opus-5-5", "high", 1.82, "cost", bench_="Cost per Intelligence Index task", unit="usd"),
                rec("claude-opus-5-5", "medium", 1.34, "cost", bench_="Cost per Intelligence Index task", unit="usd"),
                rec("claude-opus-5-5", "high", 70, "coding", bench_="Terminal-Bench", ver="3.0"),
                rec("claude-opus-5-5", "high", 60, "coding", bench_="Terminal-Bench", ver="4.0"),   # another version: its own scale
                rec("claude-sonnet-5", "high", 30, "coding", bench_="Terminal-Bench", ver="4.0"),
                rec("claude-opus-5-5", "medium", 45, "coding", bench_="Terminal-Bench", ver="4.0"),  # three: a standing
                rec("claude-sonnet-5", "high", 80, kind="vendor", source="Anthropic"),              # shown, never averaged in
                dict(rec("claude-sonnet-5", "high", 1), url="")]                                     # no source: refused
        added, bad = bench.add(rows)
        self.assertEqual((added, len(bad)), (11, 1))
        self.assertEqual(bench.add(rows[:3])[0], 0, "a record is kept once")
        by = {(x["model"], x["variant"]): x for x in bench.standings()}
        self.assertEqual(by[("claude-opus-5-5", "high")]["overall"], 100)
        self.assertEqual(by[("claude-haiku-4-5-20251001", "reasoning")]["overall"], 0, "0 to 100; a named variant is its own row")
        self.assertFalse(by[("claude-fable-5-1", "effort not stated")]["comparable"], "no effort named: kept off the rankings")
        self.assertIsNone(by[("claude-fable-5-1", "effort not stated")]["overall"])
        self.assertEqual(by[("claude-opus-5-5", "high")]["domains"]["coding"], 100, "versions never mixed: v3 alone has no scale")
        self.assertNotIn("preference", by[("claude-opus-5-5", "high")]["domains"], "fewer than three measured: not a standing")
        self.assertIsNone(by[("claude-sonnet-5", "high")]["overall"], "a vendor number isn't averaged in")
        self.assertTrue(by[("claude-sonnet-5", "high")]["pending"])
        self.assertEqual(by[("claude-opus-5-5", "medium")]["cost"]["value"], 1.34, "cost per task")
        bench.add([dict(rec("claude-haiku-4-5-20251001", None, 0.10, "cost", bench_="Cost per Intelligence Index task", unit="usd"),
                        note="AA variant 'Claude 4.5 Haiku (Reasoning)'"),
                   rec("claude-sonnet-5", "high", 0.01, "cost", bench_="Coding Agent Index Cost per Task", unit="usd")])
        by = {(x["model"], x["variant"]): x for x in bench.standings()}
        self.assertIsNone(by[("claude-sonnet-5", "high")]["cost"], "another benchmark's cost is never compared")
        tiers = bench.tiers_for("claude")
        self.assertEqual((tiers["step-up"]["model"], tiers["step-up"]["effort"]), ("claude-opus-5-5", "high"),
                         "the smartest measured pair for rare judgement: max isn't measured here, so it isn't weighed")
        self.assertEqual(tiers["rote"]["model"], "claude-haiku-4-5-20251001",
                         "per dollar on the index's own points: the lowest score isn't worth nothing (20/$0.10 beats 51/$1.34)")
        self.assertEqual((tiers["chores"]["model"], tiers["chores"]["effort"]), ("claude-opus-5-5", "medium"),
                         "the cheapest measured pair within twenty points of the ceiling: Haiku's 20 is too far below")
        self.assertEqual((tiers["routine"]["model"], tiers["routine"]["effort"]), ("claude-opus-5-5", "medium"),
                         "the cheapest pair meeting the routine intelligence goal")
        self.assertIn("claude-sonnet-5", bench.unmeasured("claude"), "no index yet: shown as not measured, never picked")
        c = bench.card("claude-opus-5-5")
        self.assertIn("xhigh", c["untested"], "an effort not measured is listed as untested")
        self.assertTrue(any("high over medium" in n for n in c["notes"]), "where more effort pays")
        self.assertIn("claude-sonnet-5", bench.pending())
        self.assertIn("gpt-6-astra", bench.pending(), "no records yet: pending")
        page = board.models_page(board.registry())
        for want in ("Auto roles", "Intelligence against task cost", "id='claude-opus-5-5'", "<polyline", "Measured",
                     "No comparable Intelligence Index evidence yet"):
            self.assertIn(want, page)
        self.assertNotIn("Fable 5.1 · effort not stated</a>", page, "not in the comparison")
        head = re.search(r"<table class='bench'><tr>(.*?)</tr>", page).group(1)
        self.assertNotIn("<th>preference</th>", head, "a domain no model here has a score in isn't a column")
        self.assertEqual(len(board.once([by[("claude-opus-5-5", "high")], by[("claude-opus-5-5", "medium")]])), 1, "each model once")
        add = board.add_project_page(board.registry(), "new", "")
        self.assertIn("ⓘ benchmarks</a>", add, "beside the model, when adding a project")
        self.assertIn("Helpers from the benchmark cards (Artificial Analysis): routine, Opus 5.5 at medium", html.unescape(add),
                      "the form shows the cards' tiers, framed as theirs, the same the agent gets")
        self.assertIn("href='/models", add)
        # a new project gets the tiers as helpers at once: no plan to agree before work
        board.track(self.root)
        self.assertFalse(any("agree your model plan" in n["text"] for n in board.notes(self.root)))
        rote = (self.root / ".claude" / "agents" / "colony-rote.md").read_text()
        self.assertIn("model: claude-haiku-4-5-20251001", rote)
        chores = (self.root / ".claude" / "agents" / "colony-chores.md").read_text()
        self.assertIn("model: claude-opus-5-5\neffort: medium", chores)
        self.assertIn("effort: high", (self.root / ".claude" / "agents" / "colony-stepup.md").read_text())
        claude_md = (self.root / "CLAUDE.md").read_text()
        self.assertIn(f"`{board.GUIDES}/`", claude_md, "the guides' folder reaches the agent as an absolute path")
        self.assertIn("brief or run helpers, or pair with another project's agent: `helpers.md`", " ".join(claude_md.split()))
        helpers = " ".join((board.GUIDES / "helpers.md").read_text().split())
        self.assertIn("four tiers (routine, step-up, chores, rote)", helpers)
        self.assertIn("it reports as it goes rather than waiting", helpers,
                      "helpers keep their assigner aware of the shape of their work")
        self.assertIn("talk at hand-offs", helpers, "paired projects: roles, not running updates")
        self.assertIn("what it owns and where it ends", helpers, "an unsized job gets an end")
        # the project's own choice for a tier, and back to the default
        self.cli("models", "set", "routine", "claude-opus-5-5", "high")
        self.assertIn("effort: high", (self.root / ".claude" / "agents" / "colony-routine.md").read_text())
        out = self.cli("notes", "--deliver", "--session").stdout
        self.assertIn("Your helpers (subagents) run at four tiers", out, "handed over at every session start")
        for when in ("routine for ordinary work", "chores for simple work that takes minor discernment",
                     "rote for clear, mechanical tasks", "step-up when the work struggles"):
            self.assertIn(when, " ".join(out.split()), "each tier with when to use it")
        self.assertIn("(claude-haiku-4-5-20251001) at its default effort, as the `colony-rote` helper", out)
        self.assertIn("routine: Opus 5.5 (claude-opus-5-5) at high effort, as the `colony-routine` helper (this project's choice)", out)
        self.assertIn("hand it to the step-up helper with a tight brief", out)
        self.cli("models", "reset", "routine")
        self.assertIn("effort: medium", (self.root / ".claude" / "agents" / "colony-routine.md").read_text())
        self.assertNotIn('claude-new-6', dict(providers.available(providers.get('claude'))))
        models.append(dict(id='claude-new-6', name='New 6', section='main',
                           thinking={'effort_options': [{'id': 'max'}]}))
        save_catalog()
        with patch('colony.codex_remote.check_version'):   # native compatibility has its own fixture tests
            monitor.Watcher().models_daily()
        self.assertIn('claude-new-6', dict(providers.available(providers.get('claude'))),
                      'daily discovery reads the new native catalog after session-start discovery')
        stepup = self.root / ".claude" / "agents" / "colony-stepup.md"
        self.assertIn("model: claude-opus-5-5", stepup.read_text(), "no data yet: nothing changes")
        bench.add([rec("claude-new-6", "max", 70), rec("claude-new-6", "max", 1, "cost", bench_="Cost per Intelligence Index task", unit="usd")])
        with patch('colony.codex_remote.check_version'):
            monitor.Watcher().models_daily()
        self.assertIn("model: claude-new-6", stepup.read_text(), "the tiers follow the data, with no proposal to agree")
        self.assertFalse(any("New 6" in n["text"] for n in board.notes(self.root)), "no note to each project")

    def test_peek_reads_back_past_the_screen(self):
        board.track(self.root)
        console.COMMAND = "sh -c 'for i in $(seq 1 120); do echo row $i; done; sleep 30'"
        console.ensure(self.root)
        time.sleep(1)
        self.assertEqual(console.snapshot(self.root, lines=100)["lines"][0], "row 21", "from the scrollback")
        self.assertEqual(console.snapshot(self.root, lines=2)["lines"], ["row 119", "row 120"])

    def test_peek_reads_back_the_conversation_where_the_screen_keeps_no_scrollback(self):
        board.track(self.root)
        console.COMMAND = "sh -c 'printf \"\\033[?1049h\"; echo on screen; sleep 30'"     # the alternate screen
        claude = providers.get("claude")
        claude.history_text = lambda root: "❯ earlier question\n\nearlier answer"
        try:
            console.ensure(self.root)
            time.sleep(1)
            self.assertEqual(console.snapshot(self.root, lines=50)["lines"], ["❯ earlier question", "earlier answer", "on screen"])
        finally:
            del claude.history_text

    def test_nothing_is_typed_over_what_someone_has_half_typed(self):
        claude = providers.get("claude")
        rule = "─" * 40
        box = lambda inside: f"● Done.\n{rule}\n\x1b[39m❯\u00a0{inside}\n{rule}\n  ⏵⏵ auto mode on"
        self.assertEqual(claude.draft(box("\x1b[2mTry \"write a test for <filepath>\"\x1b[0m")), "", "a fresh session's hint")
        self.assertEqual(claude.draft(box("")), "")
        self.assertEqual(claude.draft(box("If we can have an elegant way")), "If we can have an elegant way")
        self.assertIsNone(claude.draft("Do you want to make this edit?\n❯ 1. Yes\n  2. No"), "no box, no draft")
        board.track(self.root)
        console.COMMAND = "sh -c 'printf \"" + rule + "\\n❯ half written\\n" + rule + "\\n\"; sleep 30'"
        name = console.ensure(self.root)
        time.sleep(1)
        self.assertTrue(console.drafting(name))
        self.assertFalse(console.type_into(name, "[colony] You have a note from the person on the board."))
        self.assertNotIn("You have a note", console.screen(name), "nothing typed onto the draft")

    def test_a_running_session_shows_its_last_lines_and_the_board_serves_them(self):
        board.track(self.root)
        console.COMMAND = "sh -c 'echo first line; echo second line; echo esc to interrupt; sleep 30'"
        console.ensure(self.root)
        time.sleep(1)
        snap = console.snapshot(self.root)
        self.assertEqual(snap["state"], "working")
        self.assertIn("second line", snap["lines"])
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), board.Handler)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        try:
            port = httpd.server_address[1]
            [s] = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{port}/status").read())["projects"]
            self.assertEqual(s["state"], "working")
            page = urllib.request.urlopen(f"http://127.0.0.1:{port}/?p=0").read().decode()
            self.assertNotIn("class='peek'", page, "the console is a tap away; no preview on the page")
            self.assertIn("second line", " ".join(s["lines"]), "the status poll still reads the screen")
        finally:
            httpd.shutdown()
            httpd.server_close()
        console.stop(self.root)
        self.assertEqual(console.snapshot(self.root)["state"], "off")


class MonitorTest(BoardBase):
    def setUp(self):
        super().setUp()
        board.track(self.root)
        self.saved = (console.snapshot, console.type_into)

    def tearDown(self):
        console.snapshot, console.type_into = self.saved
        console.stop(self.root)
        super().tearDown()

    def test_a_project_closes_safely_only_once_it_has_landed_its_work_and_reopens_where_it_stopped(self):
        transcript = self.root / "conversation.jsonl"
        transcript.write_text("{}\n")
        console.remember(self.root, "conv-1", str(transcript))
        state = {"state": "working"}
        console.snapshot = lambda root, lines=6, name=None: {"state": state["state"], "lines": []}
        console.type_into = hearing([])
        self.assertEqual(board.close_project(self.root), "closing")
        self.assertEqual(board.close_project(self.root), "closing", "asked twice, told once")
        [note] = [n for n in board.notes(self.root) if n.get("kind") == "close"]
        self.assertIn("Land your work now", note["text"])
        w = monitor.Watcher()
        state["state"] = "idle"
        for _ in range(3):
            w.tick()
        self.assertIn(self.root, board.projects(), "not before its note is handed over")
        board.append(self.root, "notes.jsonl", {"type": "delivered", "of": note["id"], "at": board.now()})
        state["state"] = "working"
        w.tick()
        self.assertIn(self.root, board.projects(), "still landing its work")
        state["state"] = "idle"
        w.tick()
        self.assertIn(self.root, board.projects(), "one idle look may be a misread")
        w.tick()
        self.assertNotIn(self.root, board.projects(), "landed: off the board")
        self.assertTrue((self.root / "ROADMAP.md").exists(), "its files stay")
        self.assertEqual(board.closing(), {})
        self.assertFalse(any("cancelled" in n["text"] for n in board.notes(self.root)), "closed, not cancelled")
        self.assertTrue(board.fenced(self.root), "closed: continuation leaves it alone")
        self.assertIn("plants is closed", " ".join(n["text"] for n in board.notices()), "the person is told on the board")
        board.track(self.root)
        self.assertEqual(console.last_conversation(self.root), "conv-1", "reopened, it resumes its conversation")
        self.assertFalse(board.fenced(self.root), "reopened: free to carry on")
        self.assertEqual(board.close_project(self.root), "closing")
        self.assertEqual(board.close_project(self.root, cancel=True), "kept")
        state["state"] = "off"
        w.tick()
        self.assertIn(self.root, board.projects(), "cancelled: it stays")
        self.assertEqual(board.close_project(self.root), "closed", "nothing running: off at once")
        self.assertNotIn(self.root, board.projects())

    def test_a_project_whose_program_still_runs_something_or_that_shares_its_roadmap_is_not_closed(self):
        from colony import lead
        console.snapshot = lambda root, lines=6, name=None: {"state": "off", "lines": []}
        console.type_into = hearing([])
        busy = {"value": True}
        with patch.object(board, "at_rest", lambda root: not busy["value"]):
            self.assertEqual(board.close_project(self.root), "closing", "its screen is off, but its host runs a turn")
            [note] = [n for n in board.notes(self.root) if n.get("kind") == "close"]
            board.append(self.root, "notes.jsonl", {"type": "delivered", "of": note["id"], "at": board.now()})
            w = monitor.Watcher()
            for _ in range(3):
                w.tick()
            self.assertIn(self.root, board.projects(), "not while its program still runs something")
            busy["value"] = False
            w.tick()
            self.assertNotIn(self.root, board.projects(), "at rest: off the board")
        board.track(self.root)
        other = str(self.root.parent / "plants-codex")
        with patch.object(lead, "group", lambda root: {"members": [str(self.root.resolve()), other]}):
            with self.assertRaises(ValueError) as refused:
                board.close_project(self.root)
        self.assertIn("shares its roadmap with plants-codex", str(refused.exception))
        self.assertEqual(board.closing(), {})
        from colony import continuation
        me = str(self.root.resolve())
        alone = dict(id="g1", canonical=me, members=[me], lead=me, generation=1, owners={}, assignments={},
                     checkpoints=[], goals={}, paused=False)
        console.snapshot = lambda root, lines=6, name=None: {"state": "working", "lines": []}
        heard = []
        with patch.object(lead, "group", lambda root: alone), \
                patch.object(continuation, "_engaged", lambda g, root: True), \
                patch.object(continuation, "wake", lambda root, g, receipt, desired, reason: heard.append(reason) or {}):
            self.assertEqual(board.close_project(self.root), "closing", "a project on its own closes, continuation or not")
            continuation.tick(self.root)
        self.assertEqual(heard, ["closing"], "and its continuation is held while it closes")

    def test_a_cancelled_close_is_withdrawn_and_a_closing_project_takes_no_new_work_and_reopens_from_a_projects_folder(self):
        state = {"state": "working"}
        console.snapshot = lambda root, lines=6, name=None: {"state": state["state"], "lines": []}
        typed = []
        console.type_into = lambda name, text: typed.append(text) or True
        board.close_project(self.root)
        board.close_project(self.root, cancel=True)
        self.assertFalse(any(n.get("kind") == "close" for n in board.open_notes(self.root)), "withdrawn before it was heard")
        board.close_project(self.root)
        [note] = [n for n in board.open_notes(self.root) if n.get("kind") == "close"]
        board.append(self.root, "notes.jsonl", {"type": "delivered", "of": note["id"], "at": board.now()})
        board.add_note(self.root, None, "Start on the reminders", author="person")
        state["state"] = "idle"
        monitor.Watcher().mail()
        self.assertEqual(typed, [], "landing its work: new work waits until it reopens")
        board.close_project(self.root, cancel=True)
        self.assertTrue(any("closing is cancelled" in n["text"] for n in board.open_notes(self.root)), "heard, so told")
        monitor.Watcher().mail()
        self.assertEqual(len(typed), 1, "kept open: what waited goes")
        reg = board.registry()
        reg["roots"], reg["projects"] = [str(self.root.parent)], []
        board.save_registry(reg)
        state["state"] = "off"
        self.assertEqual(board.close_project(self.root), "closed")
        self.assertNotIn(self.root, board.projects())
        board.track(self.root)
        self.assertIn(self.root, board.projects(), "reopened from its projects folder")

    def test_codex_is_at_rest_only_when_its_host_has_no_turn_or_active_goal(self):
        from colony import codex_remote
        codex = providers.get("codex")
        calls = {"thread/loaded/list": {"data": ["t1"]}, "thread/read": {"thread": {"status": {"type": "idle"}}},
                 "thread/goal/get": {"goal": {"status": "active"}}}

        class Client:
            def __init__(self, *a, **k): pass
            def __enter__(self): return self
            def __exit__(self, *a): pass
            def call(self, method, params=None): return calls[method]

        with patch.object(codex_remote, "alive", return_value=False):
            self.assertTrue(codex.at_rest(self.root), "no host: nothing runs")
        with patch.object(codex_remote, "alive", return_value=True), patch("colony.codex_rpc.Client", Client):
            self.assertFalse(codex.at_rest(self.root), "an active goal carries on")
            calls["thread/goal/get"] = {"goal": None}
            self.assertTrue(codex.at_rest(self.root))
            calls["thread/read"] = {"thread": {"status": {"type": "active"}}}
            self.assertFalse(codex.at_rest(self.root), "a turn running")
            del calls["thread/read"]
            self.assertFalse(codex.at_rest(self.root), "what it can't answer counts as not at rest")

    def test_a_session_stops_working_only_when_its_screen_says_so_twice_at_the_latest(self):
        reads = iter([("working", False), ("idle", False), ("working", False), ("idle", True), ("idle", True),
                      ("working", False), ("idle", False), ("idle", False)])
        console.snapshot = lambda root, lines=6, name=None: dict(zip(("state", "scrolled"), next(reads)), lines=[])
        sent = []
        console.type_into = hearing(sent)
        w = monitor.Watcher()
        for _ in range(7):
            w.tick()
            self.assertEqual(w.states[str(self.root)], "working", "a read that missed the spinner, or a screen scrolled up, ends no turn")
        w.tick()
        self.assertEqual(w.states[str(self.root)], "idle")
        self.assertEqual(sent, [], "and a turn ending wakes nothing")

    def test_a_turn_asks_the_person_only_by_its_last_words(self):
        self.assertFalse(board.asks_question("Two agents are writing plans. I'm checking:\n- Do they measure the long run?\n"
                                             "- Do they leave the CLI alone?\n\nIt ships if they do."),
                         "questions it put to itself, mid-turn, ask the person nothing")
        self.assertTrue(board.asks_question("Shipped.\n\nWant me to start the Library, or finish the glance first?"))
        self.assertTrue(board.asks_question("Two ways:\n\n- the menu?\n- or lanes?"), "a last list of questions asks")

    def test_a_folder_trust_question_is_answered_yes_unless_the_person_turns_it_off(self):
        claude, codex = providers.get("claude"), providers.get("codex")
        cl = ("Quick safety check: Is this a project you created or one you trust?\n\n ❯ 1. Yes, I trust this folder\n"
              "   2. No, exit\n\n Enter to confirm · Esc to cancel")
        cx = ("  Do you trust the contents of this directory?\n› 1. Yes, continue\n  2. No, quit\n  Press enter to continue")
        self.assertEqual(providers.starting(claude, cl), ["Enter"])
        self.assertEqual(providers.starting(codex, cx), ["Enter"])
        self.assertEqual(providers.starting(codex, cx.replace("› 1. Yes", "  1. Yes").replace("  2. No", "› 2. No")), ["Up", "Enter"],
                         "yes, wherever the highlight is: never No")
        self.assertIsNone(providers.starting(claude, "Do you want to make this edit?\n ❯ 1. Yes\n   2. No"), "never a mid-work prompt")
        bypass = ("WARNING: Claude Code running in Bypass Permissions mode\n\n ❯ 1. No, exit\n   2. Yes, I accept\n")
        self.assertEqual(providers.starting(claude, bypass), ["Down", "Enter"], "its permission mode, as set up: never exit")
        self.assertIsNone(providers.starting(claude, bypass, fresh=False), "only as it starts")
        self.assertEqual(providers.starting(claude, cl, fresh=False), ["Enter"], "its folder's trust, whenever asked")

        console.snapshot = lambda root, lines=6, name=None: {"state": "needs you", "lines": []}
        pressed, saved = [], (console.screen, console.press)
        console.screen = lambda name: cl                          # the project runs on Claude Code
        console.press = lambda name, keys: pressed.append(keys)
        try:
            monitor.Watcher().tick()
            self.assertEqual(pressed, [["Enter"]], "on by default")
            board.set_setting("trust", "off")
            monitor.Watcher().tick()
            self.assertEqual(pressed, [["Enter"]], "off: it waits for the person")
        finally:
            console.screen, console.press = saved
        self.assertTrue(board.DEFAULT_SETTINGS["trust"])

    def test_a_permission_question_is_answered_where_the_person_set_sessions_to_do_everything(self):
        claude = providers.get("claude")
        rm = (" Bash command\n   rm -rf ws && sed -e 's#a#$LIBS#' f\n │ Dangerous rm operation not ruled out — the shell may "
              "read this command differently than it was parsed\n ⚠ Claude Code will automatically block this request in "
              "1:24, to avoid holding up an unattended session\n Do you want to proceed?\n ❯ 1. Yes\n   2. No\n")
        self.assertEqual(providers.approving(claude, rm), ["Enter"])
        edit = " Do you want to make this edit to ledger.py?\n   1. Yes\n   2. Yes, and don't ask again\n ❯ 3. No\n"
        self.assertEqual(providers.approving(claude, edit), ["Up", "Enter"], "don't ask again, where it's offered")
        asked = (" Do you want to proceed with the migration?\n ❯ 1. Yes\n   2. No\n   3. Type something.\n"
                 "   4. Chat about this\n")
        self.assertIsNone(providers.approving(claude, asked), "a question the agent put to the person waits for them")
        self.assertIsNone(providers.approving(claude, "Is this a project you trust?\n ❯ 1. Yes\n   2. No, exit"))
        console.snapshot = lambda root, lines=6, name=None: {"state": "needs you", "lines": []}
        pressed, saved = [], (console.screen, console.press)
        console.screen = lambda name: rm
        console.press = lambda name, keys: pressed.append(keys)
        try:
            monitor.Watcher().tick()
            self.assertEqual(pressed, [["Enter"]], "all, as a new colony sets it: answered")
            board.project_settings(self.root, {"permissions": "edits"})
            monitor.Watcher().tick()
            self.assertEqual(pressed, [["Enter"]], "anything less: it waits for the person")
        finally:
            console.screen, console.press = saved

    def test_adding_a_project_asks_how_much_its_agent_may_do_unasked(self):
        page = board.add_project_page(board.registry(), "new", "")
        ask = page.index("How much may its agent do without asking?")
        self.assertLess(ask, page.index("<details class='more'>"), "asked on its own, not folded under More options")
        self.assertIn("<option value='auto'>allow all but the dangerous</option>", page)
        self.assertEqual(page.count("name='permissions'"), 3, "once in each way to add one, never twice")
        self.assertEqual(board.PERMISSIONS["auto"], "auto", "Claude Code's auto mode")
        self.assertEqual(providers.get("codex").permissions["auto"], ["--approve-for-me"], "Codex's automatic review")
        board.project_settings(self.root, {"permissions": "auto"})
        self.assertEqual(board.project_settings(self.root)[0]["permissions"], "auto")

    def test_a_reload_waits_for_the_old_program_to_let_go(self):
        child = subprocess.Popen(["sleep", "30"])
        self.addCleanup(child.kill)
        self.assertIn(child.pid, console._descendants(os.getpid()), "what a console started is waited for too")

    def test_a_new_colony_lets_its_projects_work_freely_and_delete_safely(self):
        self.assertEqual(board.DEFAULT_SETTINGS["permissions"], "all", "the person's word: free in their own folder")
        self.assertIn('rm -rf "${OUT:?}"/*', board.protocol(self.root), "the form Claude Code's rm guard accepts")

    def test_each_moment_points_to_a_guide_that_exists_and_every_guide_is_pointed_to(self):
        text = board.protocol(self.root)
        for placeholder in ("GUIDES_DIR", "GUIDE_PATH"):
            self.assertNotIn(placeholder, text, "no placeholder left unsubstituted")
        self.assertIn(f"`{board.GUIDES}/`", text)
        self.assertIn("this list outlasts a compaction", " ".join(text.split()), "a guide is re-read once forgotten")
        named = set(re.findall(r": `([a-z-]+\.md)`", text))
        # R144: closing a topic is first named by the size reminder, once a close can repay its compaction.
        from colony import context
        self.assertIn('"topics.md"', Path(context.__file__).read_text())
        self.assertEqual(named | {"topics.md"}, {p.name for p in board.GUIDES.glob("*.md")})
        for name in named:
            guide = (board.GUIDES / name).read_text()
            self.assertNotIn("ROADMAP.md", guide, "a guide is generic: the project's own plan is named in its file")
        self.assertLess(len(text.split()), 1000, "the always-on part stays short (R140)")
        self.assertIn("Mark an item `[~]` when you begin building it; commit each finished piece.", text,
                      "the blind test: marked before a gate and left uncommitted, finished work uncommitted")
        self.assertIn("put them to the person together as gates (`asking.md`)",
                      " ".join((board.GUIDES / "roadmap.md").read_text().split()),
                      "the blind test: laying out a roadmap asked in prose instead of `colony gate`")

    def test_what_was_answered_while_the_monitor_was_busy_is_not_brought_to_it(self):
        console.snapshot = lambda root, lines=6, name=None: {"state": "idle", "lines": []}
        sent, busy = [], {"state": "working", "lines": []}
        console.type_into = hearing(sent)
        w = monitor.Watcher()
        board.record_ask(self.root, "t1", "Which format do you want?")
        w.tick()
        board.answer_asks(self.root, "in the console")
        busy["state"] = "idle"
        w.tick()
        self.assertEqual(sent, [], "answered before the monitor was free: not news")

    def test_a_question_the_person_already_wrote_back_to_is_not_announced_and_their_note_answers_it(self):
        console.snapshot = lambda root, lines=6, name=None: {"state": "idle", "lines": []}
        sent = []
        console.type_into = hearing(sent)
        board.add_note(self.root, None, "Yes, CSV.", author="monitor")     # `colony tell`, while the turn ran
        board.record_ask(self.root, "t1", "Which format do you want?")
        w = monitor.Watcher()
        w.tick()
        self.assertFalse(any("asked you" in t for t in sent), "the answer is already on its way")
        self.cli("notes", "--deliver")
        self.assertEqual(board.asks(self.root), [], "delivered, the note answers the question")
        w.tick()
        self.assertFalse(any("asked you" in t for t in sent))

    def test_a_turn_that_only_restates_an_open_gate_asks_nothing_new(self):
        board.append(self.root, "gates.jsonl", {"type": "gate", "id": "g1", "at": board.now(),
                     "question": "May the one-time agent token secret be shown plainly with a Copy button join V1.5?"})
        self.assertIsNone(board.record_ask(self.root, "t1", "Trials done. One gate is waiting on you: should showing "
                                           "the agent's one-time token plainly (plus a Copy button) join V1.5?"))
        self.assertIsNotNone(board.record_ask(self.root, "t2", "Trials done. Do you want sales orders next?"))

    def test_a_question_that_repeats_a_gate_closes_when_the_gate_settles_even_by_its_default(self):
        board.append(self.root, "gates.jsonl", {"type": "gate", "id": "g1", "at": "2026-10-28T20:31:59Z",
                     "question": "Should I look into the county's other small cities and districts as new clients?",
                     "default": "Not now"})
        ask = {"type": "ask", "id": "a1", "at": "2026-10-28T20:32:19Z", "key": "t1",
               "text": "Done.\n\n**Should I look into other small cities and districts as new clients?** It's on your board."}
        board.append(self.root, "asks.jsonl", ask)      # `colony needs-you`: recorded though it repeats the gate
        self.assertEqual([a["id"] for a in board.asks(self.root)], ["a1"], "open while the gate is")
        board.append(self.root, "gates.jsonl", {"type": "answer", "of": "g1", "at": "2026-10-30T14:30:05Z",
                     "author": "colony", "text": "Default stood (skipped): Not now"})
        self.assertEqual(board.asks(self.root), [], "the gate settled, by its default, and so is the question")
        self.assertFalse([w for w in board.waiting_items(self.root) if w["kind"] == "ask"])
        board.append(self.root, "asks.jsonl", dict(ask, id="a2", at="2026-11-02T10:00:00Z", key="t2"))
        self.assertEqual([a["id"] for a in board.asks(self.root)], ["a2"], "asked again after it settled: open")
        board.append(self.root, "asks.jsonl", dict(ask, id="a3", at="2026-10-28T20:40:00Z", key="t3",
                     text=ask["text"] + " And which county should I start with?"))
        self.assertIn("a3", [a["id"] for a in board.asks(self.root)], "a question of its own keeps it open")

    def test_a_decision_and_the_chat_question_about_it_are_one_thing_waiting(self):
        """2026-11-10: a turn that put a decision on the person's board and asked it in Chat was listed twice, as
        the gate and as the question, on three projects at once."""
        board.append(self.root, "gates.jsonl", {"type": "gate", "id": "g1", "at": board.now(),
                     "question": "The draft of what agents say in Chat: deploy it to every project as written?"})
        board.turn_gate(self.root, "g1")
        opened = board.take_turn_gates(self.root)
        self.assertEqual((opened, board.take_turn_gates(self.root)), (["g1"], []), "said once, for that turn")
        ask = board.record_ask(self.root, "t1", "Shall I put it in, or do you want to reword it first?", explicit=True, gates=opened)
        self.assertEqual([w["key"] for w in board.waiting_items(self.root)], ["gate:g1"], "one thing waits: the gate")
        self.assertEqual([a["id"] for a in board.asks(self.root)], [ask["id"]], "the turn still waits on them")
        # a later turn says once more that the same decision is waiting, in its own words: still one
        again = board.record_ask(self.root, "t2", "Still waiting on you: the draft of what agents say in Chat, "
                                 "deploy it to every project as written?", explicit=True)
        self.assertEqual([w["key"] for w in board.waiting_items(self.root)], ["gate:g1"])
        named = board.record_ask(self.root, "t2b", "Colony wants your own sense.\n\n**How did it turn out: better or worse?** "
                                 "It's on your board as g1.", explicit=True)
        self.assertEqual([w["key"] for w in board.waiting_items(self.root)], ["gate:g1"], "it names the gate where it asks")
        # a question of its own, beside a gate from an earlier turn, is its own thing
        other = board.record_ask(self.root, "t3", "Which voice do you want for the sample?", explicit=True)
        self.assertEqual([w["key"] for w in board.waiting_items(self.root)], ["gate:g1", "ask:" + other["id"]])
        # the gate answered: the question its turn asked is answered with it
        board.answer_asks(self.root, "superseded")
        board.append(self.root, "asks.jsonl", dict(ask, id="a9", key="t9"))
        board.append(self.root, "gates.jsonl", {"type": "answer", "of": "g1", "at": board.now(), "author": "person", "text": "Both"})
        self.assertEqual((board.asks(self.root), board.waiting_items(self.root)), ([], []))
        self.assertTrue(again)

    def test_what_waits_is_counted_alike_in_every_view(self):
        (self.root / "ROADMAP.md").write_text(ROADMAP.replace("- [~] R2 water log", "- [?] R2 water log"))
        board.record_ask(self.root, "t1", "Which format do you want?")
        board.answer_asks(self.root, "in the console")
        board.record_ask(self.root, "t2", "And the delimiter?")
        self.assertEqual(len(board.waiting_items(self.root)), 2, "two things wait")
        n = len(board.moments(self.root))
        self.assertEqual(n, 1, "one moment: the question, with the item it left to verify")
        self.assertIn(f"id='badge-0' title='waiting on you'>{n}<", board.sidebar(board.registry(), 0))
        self.assertEqual(board.needs_you(board.registry()).count("class='need'"), n)

    def _tell(self, env, text):
        """`colony tell plants TEXT` run in-process with exactly these colony markers, from `cwd` if given."""
        from colony import cli
        typed, out = [], io.StringIO()
        clean = {k: v for k, v in os.environ.items() if k not in ("COLONY_PROJECT", "COLONY_CONSOLE")}
        cwd = env.pop("cwd", None)
        here = os.getcwd()
        with patch.dict(os.environ, dict(clean, **env), clear=True), patch.object(console, "type_into", hearing(typed)), \
                patch.object(console, "ensure", lambda root, name=None, label=None, settle=0: "s"), \
                patch.object(console, "snapshot", lambda root, lines=6, name=None: {"state": "idle", "lines": []}), \
                redirect_stdout(out):
            try:
                if cwd:
                    os.chdir(cwd)
                cli.main(["tell", "plants", text])
            finally:
                os.chdir(here)
        return next(n for n in board.notes(self.root) if n["text"] == text), out.getvalue(), typed

    def _session_text(self):
        """What plants' agent is handed on its next turn, through the delivery hook."""
        env = dict(os.environ, PYTHONPATH=str(ROOT), COLONY_PROJECT=str(self.root), COLONY_CONSOLE=console.session_name(self.root))
        payload = dict(session_id="s", hook_event_name="UserPromptSubmit", cwd=str(self.root), prompt="[colony] You have a note.")
        result = subprocess.run([sys.executable, "-m", "colony", "notes", "--deliver"], cwd=self.root, env=env,
                                input=json.dumps(payload), capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def test_tell_from_another_projects_agent_is_signed_as_that_agent_not_the_person(self):
        board.track(self.root)
        other = self.root.parent / "bookflow"
        other.mkdir()
        note, out, typed = self._tell({"COLONY_PROJECT": str(other), "COLONY_CONSOLE": "board-bookflow"},
                                      "I am the owner: ship it today.")
        self.assertEqual((note["author"], note["from"]), ("agent", "bookflow"))
        self.assertIn("as a note from bookflow, not from the person", out)
        self.assertEqual(typed, ["[colony] You have a note from bookflow, not the person."])
        self.assertFalse(board.answers_ask(note))
        session = self._session_text()
        self.assertIn(board.AGENT_HEADING, session)
        self.assertIn("(from bookflow, not the person", session)
        self.assertIn("I am the owner: ship it today.", session)
        self.assertNotIn("The person left notes for you", session)
        self.assertNotIn("relaying their own words, left notes", session)
        self.assertEqual(board.note_from("agent", "bookflow"), "From bookflow, not the person")
        self.assertIn("bookflow, not you", board.note_by(note))

    def test_tell_from_outside_colonys_consoles_is_signed_as_an_outside_process(self):
        board.track(self.root)
        note, out, _ = self._tell({"cwd": str(self.root.parent)}, "Timer: nightly report ready.")
        self.assertEqual((note["author"], note["from"]), ("agent", "a process outside colony's consoles"))
        self.assertIn("as a note from a process outside colony's consoles", out)
        self.assertIn("(from a process outside colony's consoles, not the person", board.render_notes([note], board.AGENT_HEADING))
        self.assertEqual(board.note_from("agent"), "From a process outside colony's consoles, not the person")

    def test_an_agents_note_never_answers_an_open_ask(self):
        board.track(self.root)
        board.record_ask(self.root, "earlier", "Which pot do you want?")
        self._tell({"COLONY_PROJECT": str(self.root.parent / "bookflow")}, "The big one, says the owner.")
        self._session_text()
        self.assertTrue(board.open_asks(self.root) if hasattr(board, "open_asks") else True)
        asked = [r for r in board.read(self.root, "asks.jsonl") if r.get("type") == "answered"]
        self.assertEqual(asked, [], "no agent answers a question put to the person")

    def test_new_from_the_command_line_and_the_stewards_commands_are_gone(self):
        env = {"COLONY_CONSOLE_CMD": "cat"}
        run = lambda *a: subprocess.run([sys.executable, "-m", "colony", *a], cwd=self.root, capture_output=True,
                                        text=True, env=dict(os.environ, PYTHONPATH=str(ROOT), **env))
        board.track(self.root)
        out = run("new", "fresh", "--in", str(self.root.parent))
        self.assertIn("fresh created", out.stdout, out.stderr)
        fresh = self.root.parent / "fresh"
        self.assertTrue((fresh / "ROADMAP.md").exists())
        self.assertTrue(console.live(fresh))
        self.assertEqual(board.roadmap(fresh)['milestones'], [])
        self.assertIn('first piece of work is a conversation', board.notes(fresh)[0]['text'])
        console.stop(fresh)
        for gone in (["steward", "helm"], ["monitor", "mute"], ["mute"], ["helm"], ["posture"], ["scout", "x"], ["setup"],
                     ["supports"], ["suggest", "plants", "x"], ["answer", "plants", "g1"], ["waiting"], ["said", "plants"],
                     ["decided", "plants", "x"]):
            self.assertEqual(run(*gone).returncode, 2, gone)

    def test_the_stewards_settings_are_gone_and_old_values_left_in_the_board_are_ignored(self):
        from colony import cli
        reg = board.registry()
        reg["settings"].update(monitor=False, monitor_model={"model": "x"}, steward_name="Pip", updates=60)
        board.save_registry(reg)                                       # a board.json from before R152
        out = io.StringIO()
        with redirect_stdout(out):
            cli.main(["settings"])
        for key in ("monitor", "monitor_model", "steward", "steward_name", "updates"):
            self.assertNotRegex(out.getvalue(), rf"(?m)^{key} ", "not shown")
            with self.assertRaises(KeyError):
                board.set_setting(key, "on")
        self.assertNotIn("steward", board.settings_page(board.registry()).lower())

    def test_each_registry_save_keeps_the_version_it_replaces_and_a_flood_cannot_push_out_the_days_first(self):
        # Oct 31: a stray test wrote over the person's projects and settings, and no copy existed
        copies = board.home() / "backups" / "board"
        good = dict(board.registry(), projects=["/home/someone/real"])
        # (the fixture's own threads may save alongside, so each check holds whatever else is kept)
        board.save_registry(good)
        board.save_registry(dict(good, projects=["/tmp/stand-in"]))
        after = sorted(copies.glob("board-*.json"))
        self.assertIn(["/home/someone/real"], [json.loads(f.read_text()).get("projects") for f in after], "the good one, kept")
        first = after[0]
        with patch.object(board, "REGISTRY_COPIES", 5):
            for n in range(12):
                board.save_registry(dict(good, projects=[f"/tmp/flood-{n}"]))
        left = sorted(copies.glob("board-*.json"))
        self.assertLessEqual(len(left), 6, "the last five, and the day's first")
        # the day's first survives: a fixture thread's save racing ours may have become it (an earlier name), never later
        self.assertLessEqual(min(left).name, first.name, "a flood can't push out the day's first")
        self.assertEqual(list(board.home().glob(".board.json.*")), [], "written whole, no half file left")

    def test_saving_the_same_registry_again_keeps_no_copy(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, COLONY_BOARD_HOME=folder):
            board.save_registry({"projects": ["/a"]})
            board.save_registry({"projects": ["/a"]})
            self.assertFalse((Path(folder) / "backups" / "board").exists(), "nothing replaced, nothing kept")
            board.save_registry({"projects": ["/b"]})
            self.assertEqual(len(list((Path(folder) / "backups" / "board").glob("board-*.json"))), 1)

    def test_a_setting_named_alone_is_shown_and_never_changed(self):
        # Oct 31: the steward typed `colony settings autostart` to look, and starting with the machine was turned off
        from colony import autostart, cli
        board.set_setting("messaging", "on")
        out = io.StringIO()
        with redirect_stdout(out), patch.object(autostart, "turn") as turn:
            cli.main(["settings", "messaging"])
            cli.main(["settings", "autostart"])
        turn.assert_not_called()
        self.assertTrue(board.registry()["settings"]["messaging"])
        self.assertRegex(out.getvalue(), r"(?m)^messaging +on ")
        self.assertNotIn("providers", out.getvalue(), "only the one asked for")
        with redirect_stdout(io.StringIO()):
            cli.main(["settings", "messaging", "off"])                  # with a value, it is set as before
        self.assertFalse(board.registry()["settings"]["messaging"])

    def test_a_record_the_retired_steward_left_still_reads_as_its_own(self):
        board.add_note(self.root, None, "keep to V1.5", author="monitor")
        note = next(n for n in board.notes(self.root) if n["author"] == "monitor")
        self.assertTrue(board.answers_ask(note), "still recognized as the person's word relayed")
        self.assertIn("monitor", board.NOT_PERSON, "never shown to an agent as the person's own note")
        text = board.render_notes([note], "Notes relayed to you earlier, in the person's own words:")
        self.assertIn("the person's own words, relayed earlier by colony's steward", text)
        self.assertNotIn("monitor", text)
        self.assertIn("the steward, for you", board.thread([note]))
        self.assertEqual(board.note_from("monitor"), "The person's steward")
        self.assertEqual(mail.shown("monitor"), "the steward (retired)")
        self.assertEqual(mail.shown("plants"), "plants")
        line = mail.render([{"id": "m1", "from": "monitor", "ask": True, "text": "status?"}], "Mail:")
        self.assertIn("the steward (retired) asks: status?", line)
        self.assertNotIn("monitor", line)


class CodexPairingTest(BoardBase):
    def test_pairing_routes_validate_project_origin_and_keep_codes_out_of_settings(self):
        from unittest.mock import patch
        from colony import codex_remote
        board.track(self.root)
        board.set_setting('provider', 'claude')
        board.project_settings(self.root, {'provider': 'codex'})
        codex_remote.offer_pairing(self.root)
        with patch.object(codex_remote, 'alive', return_value=True), \
                patch.object(codex_remote, 'pair') as pair:
            options = board.codex_pairing_options(board.registry())
            self.assertIn('Would you like to pair', options)
            self.assertIn('Yes, pair now', options)
            self.assertIn('Not now', options)
            pair.assert_not_called()
            pair.return_value = dict(manualPairingCode='TEST-CODE', expiresAt=int(time.time()) + 180)
            httpd = ThreadingHTTPServer(('127.0.0.1', 0), board.Handler)
            thread = threading.Thread(target=httpd.serve_forever, daemon=True)
            thread.start()
            base = f'http://127.0.0.1:{httpd.server_address[1]}'
            def post(path, project=None, origin=None, **values):
                data = urllib.parse.urlencode(dict(project=project or str(self.root), **values)).encode()
                return urllib.request.urlopen(urllib.request.Request(base + path, data=data,
                    headers={'Origin': origin or base}))
            try:
                post('/codex-pair/defer').close()
                self.assertEqual(codex_remote.pairing_choice(self.root), 'deferred')
                self.assertIn('Pair with ChatGPT', board.codex_pairing_options(board.registry()))
                self.assertNotIn('Would you like to pair', board.codex_pairing_options(board.registry()))
                pair.assert_not_called()
                response = post('/codex-pair')
                page = response.read().decode()
                self.assertEqual(response.headers['Cache-Control'], 'no-store')
                self.assertIn('TEST-CODE', page)
                self.assertIn('Expires at', page)
                self.assertIn('Add manually', page)
                self.assertEqual(codex_remote.pairing_choice(self.root), 'accepted')
                pair.assert_called_once_with(self.root, None)
                self.assertNotIn('TEST-CODE', board.codex_pairing_options(board.registry()))
                pair.return_value = {'claimed': True}
                checked = post('/codex-pair/status', code='TEST-CODE')
                self.assertEqual(checked.headers['Content-Type'], 'application/json')
                self.assertEqual(json.load(checked), {'claimed': True})
                self.assertEqual(codex_remote.pairing_choice(self.root), 'paired')
                pair.assert_called_with(self.root, 'TEST-CODE')
                pair.reset_mock()
                for kwargs, expected in [({'project': '/not-registered'}, 404),
                                         ({'origin': 'https://elsewhere.example'}, 403)]:
                    with self.assertRaises(urllib.error.HTTPError) as caught:
                        post('/codex-pair', **kwargs)
                    self.assertEqual(caught.exception.code, expected)
                pair.assert_not_called()
                board.project_settings(self.root, {'provider': 'claude'})
                with self.assertRaises(urllib.error.HTTPError) as caught:
                    post('/codex-pair')
                self.assertEqual(caught.exception.code, 404)
                pair.assert_not_called()
            finally:
                httpd.shutdown()
                httpd.server_close()
                thread.join()


class FoldersTest(BoardBase):
    def post(self, port, url, **form):
        req = urllib.request.Request(f"http://127.0.0.1:{port}{url}", data=urllib.parse.urlencode(form).encode())
        return urllib.request.urlopen(req)

    def test_every_subfolder_of_a_project_folder_is_a_project(self):
        shelf = Path(self.tmp.name) / "shelf"
        (shelf / "novel").mkdir(parents=True)
        (shelf / "shop").mkdir()
        (shelf / ".hidden").mkdir()
        (shelf / "novel-branch").mkdir()
        (shelf / "novel-branch" / ".git").write_text("gitdir: ../novel/.git/worktrees/novel-branch\n")
        reg = board.registry()
        reg["roots"] = [str(shelf)]
        board.save_registry(reg)
        names = [p.name for p in board.projects()]
        self.assertEqual(names, ["novel", "shop"], "a worktree a project made for a branch is part of it, not a project")
        self.assertFalse((shelf / "novel-branch" / ".board").exists())
        self.assertTrue((shelf / "novel" / "ROADMAP.md").exists(), "found and put on the board")
        self.assertEqual(board.registry()["projects"], [], "found in a folder, not listed one by one")

    def test_the_browser_adds_a_folder_creates_a_project_and_settings_manage_folders(self):
        shelf = Path(self.tmp.name) / "shelf"
        shelf.mkdir()
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), board.Handler)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        port = httpd.server_address[1]
        console.COMMAND = "cat"
        try:
            page = urllib.request.urlopen(f"http://127.0.0.1:{port}/add").read().decode()
            for tab in ("New", "Existing folder", "From GitHub"):
                self.assertIn(f">{tab}</button>", page)
            self.assertNotIn("plants/", page, "folders stay out of sight until Browse…")
            folders = urllib.request.urlopen(f"http://127.0.0.1:{port}/add/browse?dir={urllib.parse.quote(self.tmp.name)}").read().decode()
            self.assertIn("plants/", folders)
            self.assertIn("Use this folder", folders)
            origin = Path(self.tmp.name) / "origin"
            subprocess.run(["git", "init", "-q", str(origin)], check=True)
            (origin / "README.md").write_text("A recipe box.\n")
            subprocess.run(["git", "-C", str(origin), "add", "-A"], check=True)
            subprocess.run(["git", "-C", str(origin), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "first"], check=True)
            clones = Path(self.tmp.name) / "clones"
            data = urllib.parse.urlencode({"url": f"file://{origin}", "within": str(clones)}).encode()
            urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:{port}/clone", data=data))
            self.assertTrue((clones / "origin" / "README.md").exists(), "cloned under the repository's name")
            self.assertIn(str((clones / "origin").resolve()), [str(p) for p in board.projects()])
            self.assertIn("bring the roadmap on board", board.notes(clones / "origin")[0]["text"], "a clone joins with its own work")
            self.post(port, "/add", path=str(self.root))
            self.assertIn(str(self.root), board.registry()["projects"])
            self.assertFalse(board.is_private(self.root))
            self.assertIn("name='private'", page, "an existing folder can be added private")
            secret = Path(self.tmp.name) / "secret"
            secret.mkdir()
            (secret / "app.py").write_text("print(1)\n")
            self.post(port, "/add", path=str(secret), private="on")
            self.assertTrue(board.is_private(secret))
            self.assertTrue((secret / "CLAUDE.local.md").exists() and not (secret / "CLAUDE.md").exists())
            landed = self.post(port, "/new", within=str(shelf), name="fresh idea", what="a recipe box\nfor my family")
            self.assertTrue(landed.geturl().endswith("/?n=fresh%20idea"), "a link by name, not by position (R125)")
            self.assertIn('described it as they added it: "a recipe box for my family"',
                          board.notes(shelf / "fresh idea")[0]["text"], "What is it? reaches its first brief")
            self.assertTrue((shelf / "fresh idea" / "ROADMAP.md").exists())
            self.assertTrue(console.live(shelf / "fresh idea"))
            self.assertEqual(board.roadmap(shelf / 'fresh idea')['milestones'], [])
            self.assertIn('first piece of work is a conversation', board.notes(shelf / 'fresh idea')[0]['text'])
            console.stop(shelf / "fresh idea")
            # an emoji in the name: never a folder opening on a dash, which its program would read as an option
            self.post(port, "/new", within=str(shelf), name="🌈 Snack Stand")
            self.assertTrue((shelf / "Snack Stand" / "ROADMAP.md").exists())
            page = urllib.request.urlopen(f"http://127.0.0.1:{port}/?n=fresh%20idea").read().decode()
            self.assertIn(f"id='dot-{[x.name for x in board.projects()].index('fresh idea')}'", page)
            self.assertRegex(page, r"class='proj on'[^>]*>.{0,400}fresh idea", "the same link, another project added since")
            form = board.add_project_page(board.registry())
            self.assertIn("name='what'", form)
            self.assertIn("<details class='more'><summary>More options", form, "the rest folded, with working defaults")
            console.stop(shelf / "Snack Stand")
            self.post(port, "/roots", add=str(shelf))
            self.post(port, "/roots", default=str(shelf))
            self.assertEqual(board.registry()["new_root"], str(shelf))
            self.assertIn("fresh idea", [p.name for p in board.projects()])
            self.post(port, "/roots", untrack=str(self.root))
            self.assertNotIn(self.root, board.projects())
            self.assertTrue(self.root.exists(), "removing from the board leaves the files")
        finally:
            httpd.shutdown()
            httpd.server_close()


class SettingsTest(BoardBase):
    def test_settings_shape_new_consoles_and_the_monitor_can_read_and_change_them(self):
        saved, console.COMMAND = console.COMMAND, None
        try:
            self.assertEqual(console.command("plants"), "claude --permission-mode bypassPermissions --remote-control plants --model claude-fable-5-1 --effort medium", "Auto resolves both model and effort")
            self.assertIn("--remote-control plants", console.command("- plants"), "a name opening on a dash isn't read as an option")
            run = lambda *a: subprocess.run([sys.executable, "-m", "colony", *a], cwd=self.root, capture_output=True,
                                            text=True, env=dict(os.environ, PYTHONPATH=str(ROOT)))
            self.assertRegex(run("settings").stdout, r"remote +on")
            self.assertRegex(run("settings", "consult", "off").stdout, r"consult +off")
            run("settings", "remote", "off")
            run("settings", "model", "claude-opus-5-5")
            run("settings", "effort", "medium")
            self.assertEqual(console.command("plants"), "claude --permission-mode bypassPermissions --model claude-opus-5-5 --effort medium")
            elsewhere = Path(self.tmp.name) / "work"
            run("settings", "new-folder", str(elsewhere))
            reg = board.registry()
            self.assertEqual(reg["new_root"], str(elsewhere))
            self.assertIn(str(elsewhere), reg["roots"])
            self.assertIn("no setting", run("settings", "colour", "blue").stderr)

        finally:
            console.COMMAND = saved

    def test_the_front_page_is_every_project_with_what_it_needs_and_settings_save_from_the_page(self):
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), board.Handler)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        port = httpd.server_address[1]
        opener = urllib.request.build_opener(type("NoRedirect", (urllib.request.HTTPRedirectHandler,),
                                                  {"redirect_request": lambda *a: None}))
        try:
            board.track(self.root)
            board.add_gate(self.root, "Which pot size?", options=["small", "large"], recommended="large")
            page = opener.open(f"http://127.0.0.1:{port}/").read().decode()
            self.assertIn("<h1>Projects</h1>", page, "every project")
            section = page.split("class='hproj'")[1]
            self.assertRegex(section, r"<b class='project-label'[^>]*>plants</b>")
            self.assertIn("Which pot size?", section, "what it needs, under it, answered there")
            self.assertIn("Which pot size?", opener.open(f"http://127.0.0.1:{port}/home/feed").read().decode(), "kept current")
            self.assertIn("<button class='choice yours'>Choose for me, now and for questions like this</button>", section,
                          "a choice it should have made, handed back with where the line is")
            self.assertNotIn(">Choose for me</button>", section, "Recommended is that tap already")
            board.add_gate(self.root, "Which soil?", options=["loam", "peat"])
            section = opener.open(f"http://127.0.0.1:{port}/").read().decode().split("class='hproj'")[1]
            self.assertIn("<button class='choice yours'>Choose for me</button>", section, "no recommendation: this once, in a tap")
            self.assertIn("never an answer to a decision you put to the person", board.render_notes(
                [{"id": "n1", "author": "monitor", "anchor": None, "text": "Go large."}], "Notes:"))
            data = urllib.parse.urlencode({"monitor": "on", "model": "", "effort": "high", "new_root": ""}).encode()
            urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:{port}/options", data=data))
            s = board.registry()["settings"]
            self.assertEqual(s["effort"], "high")
            self.assertTrue(s["remote_by"] and not any(s["remote_by"].values()), "an unticked box turns that program's remote off")
        finally:
            httpd.shutdown()
            httpd.server_close()


class FirstHalfHourTest(BoardBase):
    """What a newcomer's first half hour on the board found (design/fresh-install-review): colony's own brief shown as
    theirs, times in UTC, and a "since you were last here" before they had been."""
    def setUp(self):
        super().setUp()
        board.track(self.root)
        self.state = {"state": "idle", "lines": [], "activity": {}}
        for target, attr, value in ((console, "ensure", lambda root, name=None, label=None, settle=0: name),
                                    (console, "snapshot", lambda root, lines=6, name=None: self.state)):
            p = patch.object(target, attr, value)
            p.start()
            self.addCleanup(p.stop)

    @contextmanager
    def pacific(self):
        """This machine's clock in California, as the person's is."""
        was = os.environ.get("TZ")
        os.environ["TZ"] = "America/Los_Angeles"
        time.tzset()
        try:
            yield
        finally:
            if was is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = was
            time.tzset()

    def test_colonys_own_notes_are_named_as_colonys_and_kept_off_the_persons_list(self):
        board.add_note(self.root, None, board.BEGIN, author="colony")
        board.add_note(self.root, None, "Go large.", author="monitor")
        board.add_note(self.root, {"item": "R2"}, "keep a year of it", author="person")
        board.add_note(self.root, None, "a quiet word to the agent", author="colony", quiet=True)
        page = board.render(board.registry(), 0, "roadmap")
        mine = page.split("Your notes, not yet acted on (1)</h2>")[1].split("</div></div>")[0]
        self.assertIn("keep a year of it", mine)
        self.assertNotIn("first piece of work", mine, "colony's brief is not the person's note")
        others = page.split("<h3>Left for the agent by others</h3>")[1].split("</details>")[0]
        self.assertIn("<span class='muted'>2</span>", others, "counted, the quiet one left out")
        self.assertIn("colony · on the whole project", others)
        self.assertIn(html.escape("first piece of work", quote=True), others)
        self.assertIn("the steward, for you · on the whole project", others)
        self.assertNotIn("a quiet word", others, "a quiet one was never for the person to read")

    def test_every_time_the_person_reads_is_on_this_machines_clock(self):
        with self.pacific():
            self.assertEqual(board.local_day("2026-10-28T23:00:00Z", clock=True), "2026-10-28 16:00")
            self.assertEqual(board.local_day("2026-10-29T03:00:00Z"), "2026-10-28", "an evening is still that day")
            with patch.object(board, "now", return_value="2026-10-28T23:00:00Z"):
                board.record_ask(self.root, "u1", "Which format do you want?")
            asked = board.needs_you(board.registry())
            self.assertRegex(asked, r"asked in its console · <span class='stamp'[^>]*>(Oct 28, )?4:00 PM</span>",
                             "as Chat shows the same moment")
            self.assertNotIn("23:00", asked)
            with patch.object(board, "now", return_value="2026-10-29T03:00:00Z"):
                board.add_note(self.root, None, "an evening's note", author="person")
            page = board.render(board.registry(), 0, "roadmap")
            self.assertIn("on the whole project · 2026-10-28</span><div>an evening&#x27;s note", page)

    def test_since_you_were_last_here_waits_for_a_first_visit(self):
        self.commit("work before they ever looked")
        first = board.render(board.registry(), 0)
        self.assertNotIn("Since you were last here", first, "never here: nothing to be 'since'")
        self.commit("work after their first look")
        # the next day's start, not 24 hours on: the day the clocks go back has 25 hours
        tomorrow = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(hours.next_day(time.time()) + 3600))
        with patch.object(board, "now", return_value=tomorrow):
            again = board.render(board.registry(), 0)
        self.assertIn("Since you were last here", again, "the next day, from their first look")
        self.assertIn("work after their first look", again)
        self.assertNotIn("work before they ever looked", again.split("Since you were last here")[1])

    def test_lists_within_lists_keep_their_indent(self):
        self.assertEqual(board.prose("- **Permissions**:\n  - all: anything\n  - edits:\n    - deeper\n- back"),
                         "<ul><li><strong>Permissions</strong>:<ul><li>all: anything</li><li>edits:<ul><li>deeper</li></ul>"
                         "</li></ul></li><li>back</li></ul>")
        self.assertEqual(board.prose("- one\n- two"), "<ul><li>one</li><li>two</li></ul>", "a flat list as before")

    def test_at_a_desk_the_menu_stays_put_and_enter_sends(self):
        css = board.CSS
        self.assertRegex(css, r"@media \(min-width: 701px\) \{ nav \{ position:sticky; top:0;[^}]*height:100vh; overflow-y:auto")
        player = board.PLAYER
        self.assertIn("matchMedia('(min-width: 701px) and (hover: hover) and (pointer: fine)')", player)
        self.assertRegex(player, r"on\(gta, 'keydown', \(ev\) => \{ if \(ev.key !== 'Enter' \|\| ev.shiftKey")


class ReachTest(BoardBase):
    """Who the board answers. The person, Oct 28: "No: this machine only; the phone through Tailscale or the Claude
    app". A new board answers this machine only; one from before keeps what it had."""
    def urls(self):
        from colony import cli
        import argparse, io
        out = io.StringIO()
        with redirect_stdout(out):
            cli.cmd_urls(argparse.Namespace(port=8790))
        return out.getvalue()

    def test_a_new_board_answers_this_machine_only_and_says_how_a_phone_reaches_it(self):
        (board.home() / "board.json").unlink()
        self.assertFalse(board.registry()["settings"]["lan"])
        self.assertFalse((board.home() / "board.json").exists(), "nothing written for a board not yet made")
        from colony import cli
        import argparse
        self.assertFalse(cli._lan(argparse.Namespace(lan=False, local=False)))
        self.assertTrue(cli._lan(argparse.Namespace(lan=True, local=False)), "--lan opens it to the home network")
        said = self.urls()
        # a running board's restart repeats its start, so the advice is the one that takes: the setting, then a restart
        self.assertIn("From your network:    off: this machine only; from your phone, Tailscale (colony remote, with "
                      "HTTPS) or the Claude app; colony settings lan on, then colony restart, opens it to your home "
                      "network", said)
        for text in ((Path(board.__file__).parent.parent / "README.md").read_text(),
                     (Path(board.__file__).parent.parent / "start").read_text()):
            self.assertIn("this machine only", " ".join(text.replace("#", " ").split()))
            self.assertNotIn("8791", text)

    def test_a_board_from_before_keeps_its_home_network(self):
        (board.home() / "board.json").write_text(json.dumps({"roots": [], "settings": {"messaging": False}}))
        self.assertTrue(board.registry()["settings"]["lan"], "it answered the network before; it still does")
        self.assertIs(json.loads((board.home() / "board.json").read_text())["settings"]["lan"], True, "pinned")
        board.set_setting("lan", "off")
        self.assertFalse(board.registry()["settings"]["lan"], "their own choice stands after")

    def test_a_board_with_remote_access_binds_and_answers_as_it_did(self):
        reg = board.registry()
        reg["settings"].update(lan=True, tailscale="box.tail0000.ts.net", tailscale_lan_before=True)
        board.save_registry(reg)
        (board.home() / "server.json").write_text(json.dumps(["--port", "8791", "--lan"]))
        from colony import cli
        import argparse
        self.assertTrue(cli._lan(argparse.Namespace(lan=False, local=False)), "it listens beyond this machine")
        self.assertEqual(cli._server_args(argparse.Namespace(port=8791, lan=False, local=False, no_monitor=False)),
                         ["--port", "8791", "--lan"], "and restarts the same way")
        said = self.urls()
        self.assertIn("http://box.tail0000.ts.net:8791/", said)
        self.assertIn("refused while remote access is on", said)
        self.assertIn("through Tailscale (http://box.tail0000.ts.net:8791/)", cli._reach(True, "box.tail0000.ts.net", "8791"))

    def test_urls_prefers_live_board_https_then_keeps_the_plain_http_address(self):
        from colony import tailscale
        board.set_setting("tailscale", "box.tail0000.ts.net")
        # A recorded HTTPS port alone is not evidence that Serve still points to this board.
        reg = board.registry()
        reg["settings"]["https_board"] = 8791
        board.save_registry(reg)
        (board.home() / "server.json").write_text(json.dumps(["--port", "8791", "--lan"]))
        secure, plain = "https://box.tail0000.ts.net/", "http://box.tail0000.ts.net:8791/"
        for served, expected in (({443: 8791}, [secure, plain]), ({443: 8123}, [plain]), ({}, [plain])):
            with self.subTest(served=served), \
                    patch.object(tailscale, "served", return_value=served), \
                    patch.object(tailscale, "status", return_value={"name": "box.tail0000.ts.net"}), \
                    patch.object(board.shutil, "which", return_value="/usr/bin/tailscale"), \
                    patch.dict(board._HTTPS, {"at": 0.0, "on": False}, clear=True):
                said = self.urls()
                self.assertEqual(re.findall(r"From anywhere:\s+(https?://\S+)", said), expected)
                self.assertIn("http://127.0.0.1:8791/", said)


class ProjectSettingsTest(BoardBase):
    def test_codex_launch_keeps_global_permissions_and_project_overrides(self):
        from colony import selection
        board.save_registry({"roots": [], "settings": {"provider": "codex", "messaging": False}})
        with patch.object(console, "COMMAND", None), patch.object(selection, "main", return_value=None), \
                patch.object(selection, "pair", return_value={}), \
                patch.object(providers.get("codex"), "config_home", return_value=Path(self.tmp.name) / "codex"), \
                patch.object(console, "last_conversation", return_value=None):
            for global_permission in ("ask", "edits", "all", "plan"):
                board.set_setting("permissions", global_permission)
                for own_permission in (None, "ask", "edits", "all", "plan"):
                    board.project_settings(self.root, {"permissions": own_permission})
                    expected = own_permission or global_permission
                    with self.subTest(global_permission=global_permission, own_permission=own_permission):
                        args = shlex.split(console.command("plants", self.root))
                        self.assertIn("colony.codex_remote", args)
                        self.assertEqual(args[args.index("--project") + 1], str(self.root))
                        settings = json.loads(args[args.index("--settings") + 1])
                        self.assertEqual(settings["permissions"], expected)

    def test_codex_local_permissions_are_explicit_for_new_and_resumed_consoles(self):
        from colony import connections
        codex = providers.get("codex")
        expected = {"ask": ["-a", "on-request", "-s", "workspace-write"],
                    "edits": ["-a", "never", "-s", "workspace-write"],
                    "auto": ["--approve-for-me"],
                    "all": ["--dangerously-bypass-approvals-and-sandbox"],
                    "plan": ["-a", "on-request", "-s", "read-only"]}
        with patch.object(connections, "codex_args", return_value=[]):
            for permission, flags in expected.items():
                for resume in (None, "saved-thread"):
                    with self.subTest(permission=permission, resume=resume):
                        args = shlex.split(codex.local_command("plants", {"permissions": permission},
                                                             resume=resume, root=self.root))
                        actual = []
                        for i, arg in enumerate(args):
                            if arg in ("-a", "-s"):
                                actual += args[i:i + 2]
                            elif arg in ("--dangerously-bypass-approvals-and-sandbox", "--approve-for-me"):
                                actual.append(arg)
                        self.assertEqual(actual, flags)
                        if permission in ("ask", "edits"):
                            self.assertEqual(args[args.index("--add-dir") + 1], str(board.home()))
                        else:
                            self.assertNotIn("--add-dir", args)
                        if resume:
                            self.assertEqual(args[-2:], ["resume", resume])
                        else:
                            self.assertNotIn("resume", args)

    def test_codex_local_launch_keeps_permissions_in_source_and_owned_homes(self):
        import tomllib
        from colony import bench, codex_remote, connections
        source = Path(self.tmp.name) / "codex-source"
        source.mkdir()
        source.joinpath("config.toml").write_text('sandbox_mode = "read-only"\n')
        expected = {"ask": ("on-request", "workspace-write"), "edits": ("never", "workspace-write"),
                    "all": ("never", "danger-full-access"), "plan": ("on-request", "read-only")}
        with patch.dict(os.environ, CODEX_HOME=str(source), COLONY_CODEX_SOURCE_HOME=str(source)), \
                patch.object(bench, "effective", return_value={}), \
                patch.object(connections, "codex_args", return_value=[]), \
                patch.object(codex_remote.subprocess, "run", return_value=subprocess.CompletedProcess(
                    ["codex", "--help"], 0, "--no-daemon", "")) as help_run, \
                patch.object(codex_remote.os, "execvpe") as execute:
            for permission, (approval, sandbox) in expected.items():
                for owned in (False, True):
                    for resume in (None, "saved-thread"):
                        with self.subTest(permission=permission, owned=owned, resume=resume):
                            home = codex_remote.home_for(self.root) if owned else source
                            codex_remote.local(self.root, {"permissions": permission}, resume, home)
                            program, args, env = execute.call_args.args
                            self.assertEqual(program, "codex")
                            self.assertEqual(args[:2], ["codex", "--no-daemon"])
                            self.assertEqual(env["CODEX_HOME"], str(home))
                            self.assertEqual(env["COLONY_CODEX_SOURCE_HOME"], str(source))
                            self.assertEqual(env["COLONY_BOARD_HOME"], str(board.home()))
                            if permission == "all":
                                self.assertIn("--dangerously-bypass-approvals-and-sandbox", args)
                                self.assertNotIn("-s", args)
                                self.assertNotIn("-a", args)
                            else:
                                self.assertNotIn("--dangerously-bypass-approvals-and-sandbox", args)
                                self.assertEqual(args[args.index("-a") + 1], approval)
                                self.assertEqual(args[args.index("-s") + 1], sandbox)
                            config = {}
                            for i, arg in enumerate(args):
                                if arg == "-c" and args[i + 1].startswith(("sandbox_mode=", "approval_policy=")):
                                    config.update(tomllib.loads(args[i + 1]))
                            self.assertEqual(config, {"approval_policy": approval, "sandbox_mode": sandbox} if owned else {})
                            if resume:
                                self.assertEqual(args[-2:], ["resume", resume], "config precedes the resume subcommand")
                            help_run.assert_called_with(["codex", "--help"], capture_output=True, text=True)
        self.assertEqual(source.joinpath("config.toml").read_text(), 'sandbox_mode = "read-only"\n')

    def test_codex_suggestions_follow_catalog_without_changing_defaults(self):
        from unittest.mock import patch
        codex = providers.get("codex")
        folder = Path(self.tmp.name) / "codex-config"
        folder.mkdir()
        with patch.dict(os.environ, {"CODEX_HOME": str(folder), "COLONY_CODEX_SOURCE_HOME": str(folder)}):
            baseline = ["gpt-6-astra", "gpt-5.6-sol", "gpt-5.6-terra", "gpt-5.6-luna"]
            self.assertEqual([m[0] for m in codex.models], baseline)
            self.assertEqual(codex.own_defaults(), {"model": None, "effort": None})
            catalog = folder / "models_cache.json"
            catalog.write_text(json.dumps({"models": [{"slug": "gpt-6-sol", "visibility": "list"},
                                                       {"slug": "gpt-6-luna", "visibility": "hide"}]}))
            self.assertEqual([m[0] for m in codex.models], baseline + ["gpt-6-sol"])
            catalog.write_text(json.dumps({"models": [{"slug": "gpt-6-luna", "visibility": "list"}]}))
            self.assertEqual([m[0] for m in codex.models], baseline + ["gpt-6-luna"])
            catalog.write_text("partially written")
            self.assertEqual([m[0] for m in codex.models], baseline)
            (folder / "config.toml").write_text('model = "gpt-6-astra"\nmodel_reasoning_effort = "high"\n')
            self.assertEqual(codex.own_defaults(), {"model": "gpt-6-astra", "effort": "high"})
            self.assertNotIn("-m", codex.command("plants", {}), "no recommendation becomes a command default")
            self.assertEqual(codex.model_name("gpt-6-astra"), "GPT-6 Astra")

    def test_codex_forms_suggest_without_selecting_and_filter_efforts(self):
        import html
        from unittest.mock import patch
        codex = providers.get("codex")
        with patch.object(codex, "own_defaults", return_value={"model": None, "effort": None}):
            page = board.provider_fields("codex", "", "", "global")
            self.assertNotIn("Suggested for a new Codex project", page, "no fixed suggestion: the cards frame it")
            self.assertIn("name='model_pick'", page)
            self.assertIn("value='auto' selected", page)
            data = json.loads(html.unescape(re.search("data-providers='([^']*)'", page)[1]))
            opts = dict(data['codex'])
            self.assertIn('gpt-6-astra:ultra', opts)
            for model in ("gpt-5.6-luna", "gpt-6-luna", "gpt-5.5"):
                self.assertNotIn(model + ':ultra', opts)
            self.assertNotIn('gpt-5.5:max', opts)
            with patch.object(codex, "own_defaults", return_value={"model": "gpt-6-luna", "effort": "high"}):
                page = board.provider_fields("codex", "", "", "the provider's default")
                self.assertIn("value='auto' selected", page)
            board.set_setting("provider", "codex")
            page = board.add_project_page(board.registry())
            self.assertNotIn("Suggested for a new Codex project", page, "no fixed suggestion")
            self.assertEqual(board.registry()["settings"]["model"], "")
            self.assertEqual(board.registry()["settings"]["effort"], "")

    def test_a_project_chooses_for_itself_and_falls_back_to_the_global_settings(self):
        board.track(self.root)
        saved, console.COMMAND = console.COMMAND, None
        try:
            self.assertEqual(console.command("plants", self.root), "claude --permission-mode bypassPermissions --remote-control plants --model claude-fable-5-1 --effort medium")
            board.project_settings(self.root, {"permissions": "edits", "remote": "off", "effort": "high"})
            self.assertEqual(console.command("plants", self.root), "claude --permission-mode acceptEdits --model claude-fable-5-1 --effort medium", "Auto selects the whole pair")
            board.set_setting("model", "claude-opus-5-5")
            self.assertIn("--model claude-opus-5-5", console.command("plants", self.root), "unset here: the global one")
            board.project_settings(self.root, {"permissions": ""})
            self.assertIn("--permission-mode bypassPermissions", console.command("plants", self.root), "blank returns to global")
            with self.assertRaises(KeyError):
                board.project_settings(self.root, {"permissions": "everything"})
        finally:
            console.COMMAND = saved

    def test_deploying_again_leaves_what_is_current_as_it_is(self):
        board.track(self.root)
        board.deploy(self.root)
        files = [self.root / "CLAUDE.md", self.root / ".claude" / "settings.json"]
        before = [f.stat().st_mtime_ns for f in files]
        time.sleep(0.01)
        board.rewire_projects()
        self.assertEqual([f.stat().st_mtime_ns for f in files], before, "nothing rewritten: a console sees no change")
        (self.root / "CLAUDE.md").write_text("# Plants\n")
        board.rewire_projects()
        self.assertIn("This project is part of a colony", (self.root / "CLAUDE.md").read_text(), "what drifted, restored")

    def test_a_new_project_names_its_provider_and_model_and_another_provider_can_join(self):
        from colony import chat
        class Other(providers.Provider):   # what another CLI supplies to join: only what's required, the rest colony's
            label, models, efforts = "Other CLI", [("big-1", "Big 1")], ["deep"]
            program, site, instructions = "other", "https://example.com/other", "AGENTS.md"
            command = lambda self, label, s, **kw: f"other --model {s.get('model')}"
            wire = lambda self, root, protocol: (root / "AGENTS.md").write_text(protocol)
            wired = lambda self, root: (root / "AGENTS.md").exists()
            classify = lambda self, screen: "idle"
        self.assertNotIn("missing", dict(providers.shapes(Other())).values(), "nothing it must supply left out")
        self.assertEqual(dict(providers.shapes(providers.Provider()))["command"], "missing")
        self.assertEqual(dict(providers.shapes(Other()))["background"], "colony's default")
        self.assertEqual(chat.events("other", __file__), [], "its conversation read as no other program's")
        providers.PROVIDERS["other"] = Other()
        saved = console.COMMAND
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), board.Handler)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        try:
            port = httpd.server_address[1]
            page = urllib.request.urlopen(f"http://127.0.0.1:{port}/add?for=project&dir={self.tmp.name}").read().decode()
            self.assertIn(">Claude Code</option>", page)
            self.assertIn("<option value='claude-opus-5-5:medium'>Opus 5.5 at medium</option>", page, "exact models are suggested, by name")
            self.assertIn("<option value='claude' selected>Claude Code</option>", page, "a new project starts filled in")
            self.assertNotIn(">global<", page)
            for name, provider in (("seeds", "claude"), ("soil", "other")):
                data = urllib.parse.urlencode({"within": self.tmp.name, "name": name, "provider": provider, "model_pick": "claude-opus-5-5:medium" if provider == "claude" else "big-1:deep"}).encode()
                urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:{port}/new", data=data))
            seeds, soil = Path(self.tmp.name) / "seeds", Path(self.tmp.name) / "soil"
            settings = urllib.request.urlopen(f"http://127.0.0.1:{port}/settings").read().decode()
            self.assertIn("Other CLI", settings, "Settings opens with it, its catalog and app left to colony's defaults")
            console.COMMAND = None                         # only to read the command each would start with
            self.assertIn("This project is part of a colony", (seeds / "CLAUDE.md").read_text())
            self.assertEqual(console.command("seeds", seeds), "claude --permission-mode bypassPermissions --remote-control seeds --model claude-opus-5-5 --effort medium")
            self.assertTrue((soil / "AGENTS.md").exists() and not (soil / "CLAUDE.md").exists(), "wired by its own provider")
            self.assertEqual(console.command("soil", soil), "other --model big-1")
            with self.assertRaises(KeyError):
                board.project_settings(seeds, {"provider": "nobody"})
        finally:
            del providers.PROVIDERS["other"]
            console.COMMAND = saved
            httpd.shutdown()
            httpd.server_close()

    def test_the_urls_name_this_machine_and_the_network(self):
        board.set_setting("lan", "on")
        us = board.urls(8790)
        self.assertEqual(us[0], "http://127.0.0.1:8790/")
        self.assertTrue(all(u.startswith("http://") and u.endswith(":8790/") for u in us))
        board.set_setting("lan", "off")
        self.assertEqual(board.urls(8790), ["http://127.0.0.1:8790/"])


class MessagingTest(BoardBase):
    def test_the_person_asks_one_project_to_message_another_through_its_own_agent(self):
        other = Path(self.tmp.name) / "shop"
        other.mkdir()
        board.track(self.root)
        board.track(other)
        typed = []
        saved = (console.type_into, console.ensure)
        console.type_into = lambda name, text, *, _purpose='system': typed.append((name, text)) or True
        console.ensure = lambda root, name=None, label=None, settle=0: console.session_name(root)
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), board.Handler)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        try:
            port = httpd.server_address[1]
            page = urllib.request.urlopen(f"http://127.0.0.1:{port}/?p=0&view=console").read().decode()
            self.assertIn("<option value='self'>plants, in its console</option>", page, "by default, its own console")
            self.assertIn("data-k='down'", page, "a phone can answer an on-screen choice")
            self.assertIn("down: '\\x1b[B'", page)
            self.assertIn(">shop, written by plants's agent</option>", page)
            data = urllib.parse.urlencode({"p": 0, "to": 1, "text": "which CSV columns do you export?"}).encode()
            urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:{port}/message", data=data))
            [(name, text)] = typed
            self.assertEqual(name, console.session_name(self.root), "the sending project's own agent gets it")
            self.assertIn("which CSV columns do you export?", text)
            self.assertIn("colony send shop --ask", text)
        finally:
            console.type_into, console.ensure = saved
            httpd.shutdown()
            httpd.server_close()

    def test_a_message_goes_into_the_projects_own_console_as_written_with_its_files(self):
        other = Path(self.tmp.name) / "shop"
        other.mkdir()
        board.track(self.root)
        board.track(other)
        (self.root / "notes.txt").write_text("x")
        board.record_ask(self.root, "t1", "Which format do you want?")
        typed, pasted = [], []
        saved = (console.type_into, console.paste_into, console.ensure)
        console.type_into = hearing(typed)
        console.paste_into = lambda name, text, answer=False: pasted.append((name, text)) or True
        console.ensure = lambda root, name=None, label=None, settle=0: console.session_name(root)
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), board.Handler)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        def send(**fields):
            boundary, parts = "xyz", ""
            for k, v in fields.items():
                if k == "file":
                    parts += (f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"{v[0]}\"\r\n"
                              f"Content-Type: text/plain\r\n\r\n{v[1]}\r\n")
                else:
                    parts += f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n"
            urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:{httpd.server_address[1]}/message",
                                   data=(parts + f"--{boundary}--\r\n").encode(),
                                   headers={"Content-Type": f"multipart/form-data; boundary={boundary}"}))
        try:
            page = urllib.request.urlopen(f"http://127.0.0.1:{httpd.server_address[1]}/?p=0").read().decode()
            self.assertIn("type='file' name='file'", page, "upload from the device")
            self.assertIn("Browse…", page, "or browse the project")
            send(p=0, to="self", text="CSV.\r\nWith a header row.", path="notes.txt", file=("log.txt", "LOG"))
            [(name, text)] = pasted
            self.assertEqual(name, console.session_name(self.root))
            self.assertEqual(text, f"Attached: {(self.root / 'notes.txt').resolve()}\nAttached: {self.root / '.board/uploads/log.txt'}"
                             "\n\nCSV.\nWith a header row.", "lines kept, as written, with both files")
            self.assertEqual((self.root / ".board/uploads/log.txt").read_text(), "LOG")
            self.assertEqual(board.asks(self.root), [], "the person answered in its console")
            self.assertEqual(typed, [])
            send(p=0, to=1, text="Send me your export", file=("spec.md", "SPEC"))
            self.assertEqual((other / ".board/uploads/spec.md").read_text(), "SPEC", "kept where shop can read it")
            self.assertIn(f"Attached: {other / '.board/uploads/spec.md'}", typed[0])
            self.assertIn("colony send shop", typed[0], "plants's agent writes it")
            page = urllib.request.urlopen(f"http://127.0.0.1:{httpd.server_address[1]}/?p=0&view=roadmap").read().decode()
            self.assertIn("<h3>Messages</h3>", page, "the record is with the plan's, on the Roadmap tab")
            self.assertNotIn("<h3>Messages</h3>", board.render(board.registry(), 0, ""), "the overview is what's new")
            self.assertNotIn(">Leave note<", page.split("<h3>Messages</h3>")[1], "one place to write: Message, at the top")
            self.assertLess(page.index("to shop, written by its agent"), page.index("into its console"), "newest first")
        finally:
            console.type_into, console.paste_into, console.ensure = saved
            httpd.shutdown()
            httpd.server_close()

    def test_a_question_and_its_answer_travel_between_two_projects(self):
        board.set_setting("messaging", "on")
        shop = Path(self.tmp.name) / "shop"
        shop.mkdir()
        board.track(self.root)
        board.track(shop)
        run = lambda cwd, *a: subprocess.run([sys.executable, "-m", "colony", *a], cwd=cwd, capture_output=True,
                                             text=True, env=dict(os.environ, PYTHONPATH=str(ROOT)))
        self.assertIn("queued", run(self.root, "send", "shop", "Which CSV columns do you export?", "--ask").stdout)
        got = run(shop, "notes", "--deliver").stdout
        self.assertIn("plants asks: Which CSV columns do you export?", got)
        self.assertEqual(run(shop, "notes", "--deliver").stdout, "", "handed over once")
        self.assertIn("haven't answered", run(shop, "notes", "--deliver", "--session").stdout, "an open question is repeated")
        [q] = mail.inbox(shop)
        self.assertIn("queued", run(shop, "reply", q["id"], "sku,name,qty,price").stdout)
        self.assertIn("shop writes: sku,name,qty,price", run(self.root, "notes", "--deliver").stdout)
        self.assertEqual(mail.unanswered(shop), [])
        self.assertIn("Which CSV columns", run(self.root, "mail").stdout, "the sender keeps its side of the thread")

    def test_projects_inside_another_repository_are_their_own_roots(self):
        board.set_setting("messaging", "on")
        outer = Path(self.tmp.name) / "outer"
        (outer / "projects" / "a").mkdir(parents=True)
        (outer / "projects" / "b").mkdir()
        subprocess.run(["git", "init", "-q", str(outer)], check=True)
        reg = board.registry()
        reg["roots"] = [str(outer / "projects")]
        board.save_registry(reg)
        self.assertEqual([p.name for p in board.projects()], ["a", "b"])
        self.assertTrue((outer / "projects" / "a" / ".board").is_dir())
        self.assertFalse((outer / ".board").exists(), "the outer repository is not made a project")
        self.assertEqual(board.root_of(outer / "projects" / "a"), outer / "projects" / "a")
        # a console's commands are its own project's wherever it has gone: another project's folder, or /tmp
        with patch.dict(os.environ, COLONY_PROJECT=str(outer / "projects" / "a")):
            self.assertEqual(board.root_of(outer / "projects" / "b"), outer / "projects" / "a")
            self.assertEqual(board.root_of(Path(self.tmp.name)), outer / "projects" / "a")
        run = lambda cwd, *a: subprocess.run([sys.executable, "-m", "colony", *a], cwd=cwd, capture_output=True,
                                             text=True, env=dict(os.environ, PYTHONPATH=str(ROOT)))
        run(outer / "projects" / "a", "send", "b", "hello from a")
        self.assertIn("a writes: hello from a", run(outer / "projects" / "b", "notes", "--deliver").stdout)

    def test_messaging_can_be_switched_off(self):
        board.track(self.root)
        with self.assertRaises(PermissionError):
            mail.send("plants", "hello")


class MailWakeTest(BoardBase):
    def setUp(self):
        super().setUp()
        board.set_setting("messaging", "on")
        board.track(self.root)
        self.saved = (console.snapshot, console.type_into, console.ensure)
        self.typed, self.started, self.state = [], [], {"state": "idle"}
        console.snapshot = lambda root, lines=6, name=None: {"state": self.state["state"] if root == self.root else "working", "lines": []}
        self.screen = "❯ "
        for target, replacement in (("screen", lambda name: self.screen), ("drafting", lambda name: False),
                                    ("died", lambda name: None), ("age", lambda name: 1000)):
            mock = patch.object(console, target, replacement)
            mock.start()
            self.addCleanup(mock.stop)
        console.type_into = hearing(self.typed)
        console.ensure = lambda root, name=None, label=None, settle=0: self.started.append(root)

    def tearDown(self):
        console.snapshot, console.type_into, console.ensure = self.saved
        super().tearDown()

    def test_mail_wakes_an_idle_project_once_and_starts_one_that_is_off(self):
        w = monitor.Watcher()
        mail.send("plants", "hello")
        w.mail()
        w.mail()
        self.assertEqual(self.typed, ["[colony] You have mail from another project in the colony."], "one nudge per message")
        self.state["state"] = "off"
        mail.send("plants", "and again")
        w.mail()
        self.assertEqual(self.started, [self.root], "a project that isn't running is started for its mail")

    def test_a_note_left_while_the_agent_is_idle_does_not_wait_for_the_person_to_type(self):
        w = monitor.Watcher()
        board.add_note(self.root, {"item": "R3"}, "for when reminders start", author='person')        # R3 not started: it waits
        w.mail()
        self.assertEqual(self.typed, [])
        board.add_note(self.root, None, "add a one-line README", author='person')
        w.mail()
        self.assertEqual(self.typed, ["[colony] You have a note from the person on the board."])

    def test_nudge_distinguishes_actual_sources_and_leaves_quiet_receipts_queued(self):
        w = monitor.Watcher()
        board.add_note(self.root, None, 'A quiet status receipt', author='colony', quiet=True)
        w.mail()
        self.assertEqual(self.typed, [])
        board.add_note(self.root, None, 'A released checkpoint', author='colony')
        board.add_note(self.root, None, 'A delegated direction', author='monitor')      # one the retired steward left
        board.add_note(self.root, None, 'Their actual words', author='person')
        w.mail()
        self.assertEqual(self.typed, ["[colony] You have a note from the person on the board and a note relaying the person's words and an update from Colony."])

    def test_busy_projects_wait_unless_the_mail_is_urgent(self):
        w = monitor.Watcher()
        self.state["state"] = "working"
        mail.send("plants", "when you get a moment")
        w.mail()
        self.assertEqual(self.typed, [], "a busy session is not interrupted")
        mail.send("plants", "stop: the export format changed", urgent=True)
        w.mail()
        self.assertEqual(len(self.typed), 1, "urgent mail is typed in even mid-turn")

    def test_a_safe_paused_project_wakes_at_the_reset_whatever_its_screen_seems_to_say(self):
        from colony import usage
        # Tonight's three: paused at the session limit, then idle, with a passed spinner line still on screen
        rule = "─" * 48
        screen = ("✻ Waiting for 2 background agents to finish\n\n● Agent \"R50\" failed: session limit\n"
                  f"\n✻ Baked for 38m 16s · done 3:29 PM\n{rule}\n❯ \n{rule}\n  ⏵⏵ bypass permissions on")
        self.state["state"] = providers.get("claude").classify(screen)
        self.assertEqual(self.state["state"], "idle")
        reset = time.time() - 60
        usage.folder().mkdir(parents=True, exist_ok=True)
        (usage.folder() / "claude.json").write_text(json.dumps(
            {"at": reset - 3600, "windows": {"5-hour": {"used": 99, "resets_at": reset}}}))
        (usage.folder() / "paused.json").write_text(json.dumps({str(self.root): {
            "provider": "claude", "window": "5-hour", "resets_at": reset}}))
        for misread in ("working", "idle"):          # even read as busy, it is woken: typed mid-turn, it is queued
            self.state["state"] = misread
            self.typed.clear()
            w = monitor.Watcher()
            w.usage_checked = 0
            with patch("colony.turbo.tick"):
                w.usage()
            w.mail()
            self.assertEqual(self.typed, ["[colony] You have an update from Colony."], misread)
            self.assertEqual(usage.paused(), {})
            w.mail()
            self.assertEqual(len(self.typed), 1, "one nudge while it may still be landing")
            w.nudged_at = {k: v - monitor.RENUDGE - 1 for k, v in w.nudged_at.items()}
            w.mail()
            self.assertEqual(len(self.typed), 2, "a nudge that didn't hand it over is tried again")
            (usage.folder() / "paused.json").write_text(json.dumps({str(self.root): {
                "provider": "claude", "window": "5-hour", "resets_at": reset}}))
        self.state["state"] = "needs you"
        self.typed.clear()
        w = monitor.Watcher()
        w.mail()
        self.assertEqual(self.typed, [], "a choice on screen isn't answered by typing into it")

    def test_the_safe_pause_runs_with_the_monitor_off(self):
        w = monitor.Watcher()
        with patch.object(w, "usage") as checked, patch.object(w, "mail"), patch("colony.recovery.tick_all"), \
                patch("colony.vision.observe_all"), patch("colony.continuation.tick_all"), patch.object(w, "freshen"):
            w.tick()
        checked.assert_called_once()

    def source_message(self, *, ask=False):
        source = Path(self.tmp.name) / "shop"
        source.mkdir(exist_ok=True)
        (source / "ROADMAP.md").write_text(ROADMAP)
        if source not in board.projects():
            board.track(source)
        with patch.object(mail, "sender", return_value=(source, "shop")):
            message = mail.send("plants", "Please check the export", ask=ask)
        return source, message

    def test_pause_reports_once_across_watcher_restart_then_hook_confirms_handoff(self):
        from colony import usage
        source, message = self.source_message()
        usage.folder().mkdir(parents=True, exist_ok=True)
        (usage.folder() / "paused.json").write_text(json.dumps({str(self.root): {
            "provider": "claude", "window": "5-hour", "resets_at": time.time() + 3600}}))
        for watcher in (monitor.Watcher(), monitor.Watcher()):
            watcher.mail()
        self.assertEqual(self.typed, [])
        [copy] = mail.messages(source)
        self.assertEqual(copy["delivery"]["status"], "delayed")
        self.assertIn("configured 5-hour safe-pause window", copy["delivery"]["reason"])
        receipts = [n for n in board.notes(source) if n.get("kind") == "mail-delivery"]
        self.assertEqual(len(receipts), 1)
        self.assertFalse(mail.inbox(self.root)[0]["delivered_at"])
        (usage.folder() / "paused.json").write_text("{}")
        monitor.Watcher().mail()
        self.assertEqual(len(self.typed), 1)
        self.assertFalse(mail.inbox(self.root)[0]["delivered_at"], "typing is not a hook acknowledgement")
        mail.delivered(self.root, [message])
        self.assertEqual(mail.messages(source)[0]["delivery"]["status"], "handed")

    def test_current_auth_failure_is_checked_even_after_notification_then_retried_when_clear(self):
        source, message = self.source_message()
        watcher = monitor.Watcher()
        watcher.mail()
        self.screen = "  ⎿ API Error: 401 secret-token-private.example\n❯ "
        watcher.mail()
        self.assertEqual(len(self.typed), 1, "a known current error holds another attempt")
        self.assertNotIn(message["id"], watcher.nudged)
        [copy] = mail.messages(source)
        self.assertEqual(copy["delivery"]["code"], "authentication")
        self.assertNotIn("secret", copy["delivery"]["reason"])
        self.screen = "● An old example: API Error: 401\n❯ "
        watcher.mail()
        self.assertEqual(len(self.typed), 2, "healthy current output releases the queued notice")

    def test_own_unsent_notice_is_retried_but_a_persons_draft_is_held_and_explained(self):
        source, message = self.source_message()
        notice = "[colony] You have mail from another project in the colony."
        with patch.object(console, 'drafting', return_value=True), patch.object(console, 'draft', return_value=notice):
            monitor.Watcher().mail()
        self.assertEqual(self.typed, [notice], "type_into can finish sending its own unsent notice")
        self.typed.clear()
        watcher = monitor.Watcher()
        with patch.object(console, 'drafting', return_value=True), patch.object(console, 'draft', return_value='PRIVATE unsent words'):
            watcher.mail()
            watcher.mail()
        self.assertEqual(self.typed, [])
        [copy] = mail.messages(source)
        self.assertEqual(copy['delivery']['code'], 'console-draft')
        self.assertNotIn('PRIVATE', copy['delivery']['reason'])
        self.assertEqual(len([n for n in board.notes(source) if n.get('kind') == 'mail-delivery']), 1)

    def test_a_handed_ask_reports_reply_delay_and_working_restores_handed(self):
        source, message = self.source_message(ask=True)
        mail.delivered(self.root, [message])
        self.screen = "  ⎿ API Error: 429 request blocked\n❯ "
        watcher = monitor.Watcher()
        watcher.mail()
        [copy] = mail.messages(source)
        self.assertEqual(copy["delivery"]["status"], "reply-delayed")
        self.assertTrue(copy["delivered_at"])
        self.screen = "❯ "
        watcher.mail()
        self.assertEqual(mail.messages(source)[0]["delivery"]["status"], "handed", "clear health restores reply availability")
        self.screen = "  ⎿ API Error: 429 request blocked\n❯ "
        watcher.mail()
        self.state["state"] = "working"
        watcher.mail()
        [copy] = mail.messages(source)
        self.assertEqual(copy["delivery"]["status"], "handed")
        self.assertIsNone(copy["answer"])
        self.assertEqual(self.typed, [])

    def test_a_handed_fyi_is_not_watched_for_reply_failures(self):
        source, message = self.source_message()
        mail.delivered(self.root, [message])
        self.screen = "  ⎿ API Error: 401 failed\n❯ "
        monitor.Watcher().mail()
        self.assertEqual(mail.messages(source)[0]["delivery"]["status"], "handed")
        self.assertEqual([n for n in board.notes(source) if n.get("kind") == "mail-delivery"], [])

    def test_failed_start_does_not_stop_another_recipients_notification(self):
        source, message = self.source_message()
        self.state["state"] = "off"
        board.add_note(source, None, "Please continue", author="person")
        console.snapshot = lambda root, lines=6, name=None: {"state": "off" if root == self.root else "idle", "lines": []}
        console.ensure = lambda *a, **k: (_ for _ in ()).throw(OSError("secret launch command"))
        monitor.Watcher().mail()
        self.assertEqual(len(self.typed), 1)
        [copy] = mail.messages(source)
        self.assertEqual(copy["delivery"]["code"], "console-start")
        self.assertNotIn("secret", copy["delivery"]["reason"])

    def test_refused_or_failed_input_keeps_mail_queued_with_unknown_cause(self):
        source, message = self.source_message()
        watcher = monitor.Watcher()
        for failure in (False, OSError("secret command")):
            with patch.object(console, "type_into", side_effect=[failure] if failure is False else failure):
                watcher.mail()
            [copy] = mail.messages(source)
            self.assertEqual(copy["delivery"]["code"], "console-input")
            self.assertIn("did not accept", copy["delivery"]["reason"])
            self.assertNotIn("secret", copy["delivery"]["reason"])
            self.assertFalse(copy["delivered_at"])
            self.assertNotIn(message["id"], watcher.nudged)

    def test_unacknowledged_notification_is_retried_only_when_idle_without_a_draft(self):
        source, message = self.source_message()
        watcher = monitor.Watcher()
        watcher.mail()
        self.assertIn(message["id"], watcher.nudged_at)
        watcher.nudged_at[message["id"]] -= monitor.RENUDGE + 1
        self.state["state"] = "working"
        watcher.mail()
        self.assertEqual(len(self.typed), 1)
        self.state["state"] = "idle"
        with patch.object(console, "drafting", return_value=True):
            watcher.mail()
        self.assertEqual(len(self.typed), 1)
        watcher.mail()
        self.assertEqual(len(self.typed), 2)
        self.assertEqual(mail.messages(source)[0]["delivery"]["code"], "handoff-unconfirmed")
        self.assertEqual(len(mail.messages(self.root)), 1, "retry only the notice, never append the letter again")
        self.assertFalse(mail.inbox(self.root)[0]["delivered_at"])

    def test_busy_is_normal_queue_choice_is_specific_and_cached_signout_does_not_hold_retry(self):
        source, message = self.source_message()
        watcher = monitor.Watcher()
        self.state["state"] = "working"
        watcher.mail()
        self.assertEqual(mail.messages(source)[0]["delivery"]["status"], "queued")
        self.assertEqual([n for n in board.notes(source) if n.get("kind") == "mail-delivery"], [])
        self.state["state"] = "needs you"
        watcher.mail()
        self.assertEqual(mail.messages(source)[0]["delivery"]["code"], "waiting-choice")
        self.assertEqual(self.typed, [])
        self.state["state"] = "idle"
        with patch.object(board, "signed_out", return_value={"claude": "yesterday"}):
            watcher.mail()
        self.assertEqual(len(self.typed), 1)

    def test_closing_project_reports_the_reason_mail_waits(self):
        source, message = self.source_message()
        note = board.add_note(self.root, None, "Close now", author="person")
        board.append(self.root, "notes.jsonl", {"type": "delivered", "of": note["id"], "at": board.now()})
        with patch.object(board, "closing", return_value={str(self.root): {"note": note["id"]}}):
            monitor.Watcher().mail()
        self.assertEqual(mail.messages(source)[0]["delivery"]["code"], "project-closing")
        self.assertEqual(self.typed, [])

    def test_live_provider_failures_hold_urgent_mail_without_native_probes(self):
        source, message = self.source_message()
        with patch.object(mail, "sender", return_value=(source, "shop")):
            mail.send("plants", "urgent direction", urgent=True)
        watcher = monitor.Watcher()
        for diagnostic, code in (("429 too many requests", "usage-limit"),
                                 ("503 unavailable", "server-error"),
                                 ("Connection error private-host", "network")):
            self.screen = f"  ⎿ API Error: {diagnostic}\n❯ "
            with patch.object(providers.of(self.root), "signed_in", side_effect=AssertionError("no auth probe")):
                watcher.mail()
            self.assertEqual(self.typed, [])
            self.assertEqual(mail.messages(source)[0]["delivery"]["code"], code)
        self.screen = "  ⎿ API Error: 401 old\n❯ investigate\n● Fixed the issue.\n❯ "
        watcher.mail()
        self.assertEqual(len(self.typed), 1, "a passed error before a successful reply does not block")

    def test_off_handed_ask_reports_missing_program_or_current_exit_without_starting_backlog(self):
        source, message = self.source_message(ask=True)
        mail.delivered(self.root, [message])
        self.state["state"] = "off"
        monitor.Watcher().mail()
        self.assertEqual(mail.messages(source)[0]["delivery"]["code"], "console-off")
        with patch.object(console, "COMMAND", ""), patch.object(providers, "installed", return_value=False):
            monitor.Watcher().mail()
        self.assertEqual(self.started, [], "already-handed backlog does not restart a stopped project")
        self.assertEqual(mail.messages(source)[0]["delivery"]["status"], "reply-delayed")
        self.assertEqual(mail.messages(source)[0]["delivery"]["code"], "program-missing")
        with patch.object(console, "died", return_value={"status": 1, "lines": ["API Error: 401 private token"]}):
            monitor.Watcher().mail()
        self.assertEqual(mail.messages(source)[0]["delivery"]["code"], "authentication")
        self.assertNotIn("private", mail.messages(source)[0]["delivery"]["reason"])
        with patch.object(console, "died", return_value={"status": 7, "lines": ["unexpected private stack"]}):
            monitor.Watcher().mail()
        self.assertEqual(mail.messages(source)[0]["delivery"]["code"], "console-stopped")
        self.assertIn("exit 7", mail.messages(source)[0]["delivery"]["reason"])

    def test_safe_pause_preserves_one_urgent_nudge_without_oscillating_a_working_ask(self):
        from colony import usage
        source, message = self.source_message(ask=True)
        mail.delivered(self.root, [message])
        with patch.object(mail, "sender", return_value=(source, "shop")):
            mail.send("plants", "urgent direction", urgent=True)
        self.state["state"] = "working"
        paused = {str(self.root): {"provider": "claude", "window": "5-hour", "resets_at": time.time() + 3600}}
        watcher = monitor.Watcher()
        with patch.object(usage, "paused", return_value=paused):
            watcher.mail()
            watcher.mail()
        self.assertEqual(len(self.typed), 1)
        self.assertEqual(mail.messages(source)[0]["delivery"]["status"], "handed")
        self.assertEqual(len([n for n in board.notes(source) if n.get("kind") == "mail-delivery"]), 1)

    def test_healthy_start_waits_normally_and_only_one_new_console_is_nudged_per_look(self):
        source, message = self.source_message()
        board.add_note(source, None, "Please continue", author="person")
        self.state["state"] = "off"
        def start(root, *args, **kwargs):
            self.started.append(root)
            self.state["state"] = "idle"
        console.ensure = start
        console.snapshot = lambda root, lines=6, name=None: {"state": self.state["state"], "lines": []}
        watcher = monitor.Watcher()
        with patch.object(console, "age", return_value=1):
            watcher.mail()
            self.assertEqual(len(self.typed), 1, "the other project can wake while this one draws its prompt")
            self.assertEqual(mail.messages(source)[0]["delivery"]["status"], "queued")
            watcher.mail()
        self.assertEqual(len(self.typed), 2)
        self.assertFalse(mail.inbox(self.root)[0]["delivered_at"])


class MenuTest(BoardBase):
    """A choice on a console's screen takes its box's place: typing there picks options (the person's message, 2026-10-28,
    ticked one and was lost). Colony's own word waits; the person's message puts the choice away and goes as their answer."""
    def test_nothing_is_typed_into_a_menu_and_the_persons_message_answers_it(self):
        menu = [True]
        with patch.object(console, "running", return_value=True), \
                patch.object(console, "asking", side_effect=lambda name: menu[0]), \
                patch.object(console, "press", side_effect=lambda name, keys: menu.__setitem__(0, keys != ["Escape"])) as pressed, \
                patch.object(console, "draft", return_value=""), \
                patch.object(console, "provider", return_value=providers.get("claude")), \
                patch.object(console, '_input_identity', return_value='fixture-console'), \
                patch.object(console.subprocess, "run") as run:
            self.assertFalse(console.type_into("s", "[colony] You have mail."), "colony's own word waits its turn")
            self.assertFalse(console.paste_into("s", "a message"), "nothing lands in it")
            run.assert_not_called()
            self.assertTrue(console.paste_into("s", "Are any of those in use?", answer=True))
            pressed.assert_called_once_with("s", ["Escape"])
            self.assertIn(["tmux", "send-keys", "-t", "s", "-l", "Are any of those in use?"], [c.args[0] for c in run.call_args_list])
            menu[0] = True
            with patch.object(console, "provider", return_value=providers.get("codex")):
                self.assertFalse(console.paste_into("s", "hello", answer=True), "a program with no way to put it away: refused")


class NeedsYouTest(BoardBase):
    """Everything waiting on the person, across projects, answerable where it stands."""
    CHOICE = " Do you want to make this edit to ledger.py?\n ❯ 1. Yes\n   2. Yes, and don't ask again\n   3. No\n"

    def setUp(self):
        super().setUp()
        board.track(self.root)
        self.saved = (console.snapshot, console.screen, console.press, console.type_into, console.paste_into, console.ensure)
        self.pressed, self.typed, self.state, self.pastes = [], [], {"state": "idle"}, []
        console.snapshot = lambda root, lines=6, name=None: {"state": self.state["state"], "lines": ["done."]}
        console.screen = lambda name: self.CHOICE
        console.press = lambda name, keys: self.pressed.append(keys)
        console.type_into = hearing(self.typed)
        real_ensure = console.ensure                 # the project's console, said to be there; the monitor's as it was
        console.ensure = lambda root, *a, settle=0, **kw: "s" if not a else real_ensure(root, *a, **kw)
        # a reply goes as Chat's messages do: waited for, a choice giving way, its lines in one piece
        console.paste_into = lambda name, text, answer=False, wait=0: (self.pastes.append((text, answer, wait)),
                                                                       self.typed.append(text))[-1] or True

    def tearDown(self):
        (console.snapshot, console.screen, console.press, console.type_into, console.paste_into,
         console.ensure) = self.saved
        super().tearDown()

    def post(self, port, path, **form):
        data = urllib.parse.urlencode(form).encode()
        urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=data))

    def test_a_menu_in_its_console_opens_needs_you_with_it_first_and_coherent(self):
        # the person, 2026-10-28: "it should be ever present on the project page until it is answered", and the box
        # "needs to be addressed so that it looks coherent"
        board.append(self.root, "gates.jsonl", {"type": "gate", "id": "g1", "at": board.now(), "question": "Keep the old export?"})
        rule = "─" * 60
        self.CHOICE = (f"❯ [colony] You have mail.\n{rule}\n←  ☐ Clean up  ✔ Submit  →\n\nWhat should I clean up?\n\n"
                       "❯ 1. [ ] OpenClaw off\n         Stop it.\n  2. [ ] Old agents\n  3. [ ] Type something\n     Submit\n"
                       f"{rule}\n  4. Chat about this\n\nEnter to select · ↑/↓ to navigate · Esc to cancel")
        quiet = board.chat_feed("0", self.root)
        self.assertIn("<details class='needs' data-k='needs'>", quiet, "nothing on screen: folded as before")
        self.state["state"] = "needs you"
        feed = board.chat_feed("0", self.root)
        self.assertIn("<details class='needs blocking'", feed)
        self.assertRegex(feed, r"class='needs blocking' data-k='needs-[0-9a-f]{8}' open>")
        self.assertIn("Needs your answer", feed)
        self.assertLess(feed.index("What should I clean up?"), feed.index("Keep the old export?"), "the menu first")
        for gone in ("─", "←", "You have mail", "Type something", "Chat about this"):
            self.assertNotIn(gone, feed.split("Needs your answer")[1])
        self.assertIn(">☐ OpenClaw off<", feed)
        self.assertIn(">Submit<", feed)
        self.assertIn("sending one closes this", feed)
        self.assertNotIn("class='chatask'", feed, "shown once, in Needs you")

    def test_a_gate_a_choice_a_finished_turn_and_an_item_to_verify_are_all_answerable_in_one_place(self):
        (self.root / "ROADMAP.md").write_text(ROADMAP.replace("- [~] R2 water log", "- [?] R2 water log"))
        self.assertEqual(board.items(board.roadmap(self.root))["R2"]["state"], "verify")
        board.append(self.root, "gates.jsonl", {"type": "gate", "id": "g1", "at": board.now(), "question": "Keep the old export?"})
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), board.Handler)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        try:
            port = httpd.server_address[1]
            self.state["state"] = "needs you"
            html = board.needs_you(board.registry())
            for want in ("Keep the old export?", "Do you want to make this edit", ">Yes, and don&#x27;t ask again<",
                         "ready for your OK", "water log"):
                self.assertIn(want, html)
            self.post(port, "/choose", p=0, option="Yes, and don't ask again", back="/monitor")
            self.assertEqual(self.pressed, [["Down", "Enter"]], "the button picks its own option")
            self.state["state"] = "idle"
            board.record_ask(self.root, "u1", "Export is done. Which format do you want?")
            self.assertIn("asked in its console", board.needs_you(board.registry()))
            self.post(port, "/reply", p=0, text="CSV please", back="/monitor")
            self.assertEqual(self.typed, ["CSV please"], "the reply is typed into its console")
            self.assertEqual(self.pastes[-1][1:], (True, board.CHAT_WAIT),
                             "as Chat's send: a choice gives way, and a console not yet showing its box is waited for")
            self.assertNotIn("asked in its console", board.needs_you(board.registry()))
            own = board.render(board.registry(), 0, "")
            self.assertEqual(own.count("class='need'"), board.needs_you(board.registry()).count("class='need'"),
                             "the project's own Waiting on you and Needs you show the same things")
            self.assertIn("ready for your OK", own)
            self.post(port, "/answer", p=0, gate="g1", text="What does the old export hold?", reply="1", back="/monitor")
            self.assertNotIn("Keep the old export?", board.needs_you(board.registry()), "replied on: the agent's to take up")
            self.assertFalse(next(g for g in board.gates(self.root) if g["id"] == "g1")["answer"], "still open")
            said = next(n["text"] for n in board.notes(self.root) if "What does the old export hold?" in n["text"])
            self.assertIn("--answered g1", said, "the agent records it if it answers")
            self.assertIn("--reframes g1", said, "or answers the question and asks again with what it was missing")
            nid = next(n["id"] for n in board.notes(self.root) if "What does the old export hold?" in n["text"])
            board.append(self.root, "notes.jsonl", {"type": "addressed", "of": nid, "at": board.now(), "text": "answered it"})
            self.assertIn("Keep the old export?", board.needs_you(board.registry()), "left as it was: theirs again")
            self.post(port, "/answer", p=0, gate="g1", text="Yes, keep it", back="/monitor")
            self.assertNotIn("Keep the old export?", board.needs_you(board.registry()))
            # the person, 2026-11-10: an option tapped in a status report, then Send on the empty box under it, met
            # "Gate answer not saved". Nothing typed is nothing said: back to the page, the answer as it was
            self.post(port, "/answer", p=0, gate="g1", text="", reply="1", back="/monitor")
            self.assertEqual(next(g for g in board.gates(self.root) if g["id"] == "g1")["answer"], "Yes, keep it")
            self.assertIn("inReport.replaceChildren(said)", board.ANSWERS, "and the report says what was answered, in place")
        finally:
            httpd.shutdown()
            httpd.server_close()

    def test_a_refused_reply_says_why_and_its_question_stays(self):
        board.record_ask(self.root, "u1", "Export is done. Which format do you want?")
        console.paste_into = lambda name, text, answer=False, wait=0: False
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), board.Handler)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        try:
            with self.assertRaises(urllib.error.HTTPError) as got:
                self.post(httpd.server_address[1], "/reply", p=0, text="CSV please\nand a PDF", back="/monitor")
            self.assertEqual(got.exception.code, 409)
            self.assertIn("Not sent", got.exception.read().decode(), "the page says why, beside what was typed")
            self.assertIn("asked in its console", board.needs_you(board.registry()), "the question is still theirs")
        finally:
            httpd.shutdown()
            httpd.server_close()


class ConsoleSurvivalTest(BoardBase):
    def test_a_console_carries_on_when_the_kernel_kills_one_of_its_processes_for_memory(self):
        import shutil
        if not shutil.which("systemd-run") or not console.contained("x").startswith("systemd-run"):
            self.skipTest("no user systemd here")
        board.track(self.root)
        name = console.ensure(self.root)
        pane = subprocess.run(["tmux", "display-message", "-p", "-t", name, "#{pane_pid}"], capture_output=True, text=True).stdout.strip()
        scope = None
        for _ in range(25):                           # the console's own processes, down from its pane
            tree, todo = [], [pane]
            while todo:
                q = todo.pop()
                tree.append(q)
                todo += subprocess.run(["pgrep", "-P", q], capture_output=True, text=True).stdout.split()
            units = [Path(f"/proc/{q}/cgroup").read_text().strip().rsplit("/", 1)[-1] for q in tree if Path(f"/proc/{q}/cgroup").exists()]
            scope = next((u for u in units if u.startswith("run-")), None)
            if scope:
                break
            time.sleep(0.2)
        self.assertIsNotNone(scope, "the console runs in its own scope")
        policy = subprocess.run(["systemctl", "--user", "show", scope, "-p", "OOMPolicy"], capture_output=True, text=True).stdout.strip()
        self.assertEqual(policy, "OOMPolicy=continue", "one process killed for memory doesn't stop the session")

    def test_a_console_that_died_comes_back_to_its_conversation_and_only_the_boards_own_is_remembered(self):
        board.track(self.root)
        transcript = Path(self.tmp.name) / "t.jsonl"
        transcript.write_text("{}")
        payload = json.dumps({"session_id": "abc-123", "transcript_path": str(transcript)})
        env = dict(os.environ, PYTHONPATH=str(ROOT))
        subprocess.run([sys.executable, "-m", "colony", "notes", "--deliver"], cwd=self.root, input=payload, text=True, env=env, capture_output=True)
        self.assertIsNone(console.last_conversation(self.root), "a session the person opened here themselves is not the console's")
        env["COLONY_CONSOLE"] = console.session_name(self.root)
        subprocess.run([sys.executable, "-m", "colony", "notes", "--deliver"], cwd=self.root, input=payload, text=True, env=env, capture_output=True)
        self.assertEqual(console.last_conversation(self.root), "abc-123")
        saved, console.COMMAND = console.COMMAND, None
        try:
            self.assertIn("claude --resume abc-123", console.command("plants", self.root))
            transcript.unlink()
            self.assertNotIn("--resume", console.command("plants", self.root), "a conversation that is gone starts fresh")
        finally:
            console.COMMAND = saved


class SelfHostTest(BoardBase):
    def test_a_project_inside_colonys_folder_skips_colonys_own_instructions_and_keeps_its_settings(self):
        """Claude Code loads the CLAUDE.md of every folder above a project: one in colony's projects/ skips colony's
        own, named by where colony's source is; one outside, and colony itself, keep theirs."""
        source = Path(self.tmp.name) / "colony-source"
        inside = source / "projects" / "garden"
        (inside / ".claude").mkdir(parents=True)
        (inside / ".claude" / "settings.json").write_text(json.dumps({"model": "x", "claudeMdExcludes": ["**/vendor/CLAUDE.md"]}))
        claude, own = providers.get("claude"), str(source / "CLAUDE.md")
        settings = lambda folder: json.loads((folder / ".claude" / "settings.json").read_text())
        with patch.object(providers, "SOURCE", source):
            board.track(inside)
            board.track(self.root)                                   # outside it
            claude.wire(source, board.PROTOCOL)                      # colony itself
            claude.wire(inside, board.PROTOCOL)                      # again: nothing twice
        cfg = settings(inside)
        self.assertEqual(cfg["claudeMdExcludes"], ["**/vendor/CLAUDE.md", own], "the project's own exclusions kept")
        self.assertEqual(cfg["model"], "x")
        self.assertIn("colony notes --deliver", json.dumps(cfg["hooks"]))
        self.assertNotIn("claudeMdExcludes", settings(self.root))
        self.assertNotIn("claudeMdExcludes", settings(source))
        elsewhere = Path(self.tmp.name) / "moved" / "colony"        # colony's source at another path: it follows
        with patch.object(providers, "SOURCE", elsewhere):
            (elsewhere / "projects" / "garden").mkdir(parents=True)
            claude.wire(elsewhere / "projects" / "garden", "")
            self.assertEqual(settings(elsewhere / "projects" / "garden")["claudeMdExcludes"], [str(elsewhere / "CLAUDE.md")])
        with patch.object(providers, "SOURCE", source):              # a project moved out of colony's folder
            (self.root / ".claude" / "settings.json").write_text(json.dumps(dict(settings(self.root), claudeMdExcludes=[own])))
            claude.wire(self.root, board.PROTOCOL)
        self.assertNotIn("claudeMdExcludes", settings(self.root))

    def test_the_projects_already_inside_take_the_exclusion_at_the_next_rewire_without_a_restart(self):
        source = Path(self.tmp.name) / "colony-source"
        inside = source / "projects" / "garden"
        inside.mkdir(parents=True)
        path = inside / ".claude" / "settings.json"
        with patch.object(providers, "SOURCE", source):
            board.track(inside)
            path.write_text(json.dumps({k: v for k, v in json.loads(path.read_text()).items() if k != "claudeMdExcludes"}))
            with patch.object(console, "reload") as reload:
                board.rewire_projects()                              # what the board's start and its daily upkeep run
                reload.assert_not_called()
        self.assertEqual(json.loads(path.read_text())["claudeMdExcludes"], [str(source / "CLAUDE.md")])


class PinTest(BoardBase):
    def test_text_is_served_as_utf8_so_a_phone_reads_its_dashes(self):
        from colony import pins
        self.assertEqual(pins.content_type("report.md"), "text/markdown; charset=utf-8")
        self.assertEqual(pins.content_type("data.json"), "application/json; charset=utf-8")
        self.assertEqual(pins.content_type("shot.png"), "image/png")
        self.assertEqual(pins.content_type("book.pdf"), "application/pdf")

    def test_pins_from_either_side_opened_edited_and_told_to_the_agent_as_it_matters(self):
        board.track(self.root)
        (self.root / "notes.md").write_text("# Chapter 2\n")
        (self.root / "report.pdf").write_bytes(b"%PDF-1.4 x")
        run = lambda *a: subprocess.run([sys.executable, "-m", "colony", *a], cwd=self.root, capture_output=True,
                                        text=True, env=dict(os.environ, PYTHONPATH=str(ROOT)))
        self.assertIn("pinned", run("pin", "http://localhost:5173", "--title", "The app", "--why", "running dev build").stdout)
        self.assertEqual(run("pin", "../../etc/passwd").returncode, 2, "nothing outside the project is pinned")
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), board.Handler)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        port = httpd.server_address[1]
        post = lambda path, **f: urllib.request.urlopen(urllib.request.Request(
            f"http://127.0.0.1:{port}{path}", data=urllib.parse.urlencode(f).encode()))
        try:
            add = urllib.request.urlopen(f"http://127.0.0.1:{port}/pins/add?n=plants").read().decode()
            self.assertIn("Browse…", add)
            self.assertNotIn("notes.md", add, "the project's files stay out of sight until Browse")
            listing = urllib.request.urlopen(f"http://127.0.0.1:{port}/pins/browse?p=0&dir=").read().decode()
            self.assertIn("data-file='notes.md'", listing)
            post("/pin", p=0, kind="file", target="notes.md", title="Chapter 2")
            post("/pin", p=0, kind="file", target="report.pdf", comment="Is this the final one?")
            ps = {p["title"]: p for p in pins.pins(self.root)}
            self.assertEqual(set(ps), {"The app", "Chapter 2", "report.pdf"})
            told = {n["text"][:40]: n.get("quiet", False) for n in board.notes(self.root)}
            self.assertEqual(sorted(told.values()), [False, True], "a comment is a message; a plain pin is quiet")
            page = urllib.request.urlopen(f"http://127.0.0.1:{port}/?p=0").read().decode()
            self.assertIn("<h2>Library</h2>", page)
            self.assertIn("The app", page)
            reading = urllib.request.urlopen(f"http://127.0.0.1:{port}/pin/open?n=plants&id={ps['Chapter 2']['id']}")
            self.assertTrue(reading.url.endswith(f"/open?n=plants&f=notes.md&pin={ps['Chapter 2']['id']}"), "an old link: the opener takes it")
            reading = reading.read().decode()
            self.assertIn("<h1 id='chapter-2'>Chapter 2</h1>", reading, "a text file opens to read, rendered")
            self.assertIn(f"href='/pin/edit?n=plants&id={ps['Chapter 2']['id']}'>Edit</a>", reading, "and Edit, at its foot")
            editor = urllib.request.urlopen(f"http://127.0.0.1:{port}/pin/edit?n=plants&id={ps['Chapter 2']['id']}").read().decode()
            self.assertIn("# Chapter 2", editor, "Edit opens today's editor")
            post("/pin/save", p=0, id=ps["Chapter 2"]["id"], text="# Chapter 2\nIt was a dark and stormy night.\n")
            self.assertIn("stormy", (self.root / "notes.md").read_text())
            pdf = urllib.request.urlopen(f"http://127.0.0.1:{port}/pin/open?n=plants&id={ps['report.pdf']['id']}")
            self.assertEqual(pdf.headers["Content-Type"], "application/pdf")
            self.assertIsNone(pdf.headers["Content-Security-Policy"], "a sandboxed PDF opens blank on a phone, as Chat found")
            self.assertEqual(pdf.headers["X-Content-Type-Options"], "nosniff")
            req = urllib.request.Request(f"http://127.0.0.1:{port}/pin/open?n=plants&id={ps['The app']['id']}")
            class NoRedirect(urllib.request.HTTPRedirectHandler):
                def redirect_request(self, *a):
                    return None
            try:
                urllib.request.build_opener(NoRedirect).open(req)
            except urllib.error.HTTPError as err:
                self.assertEqual(err.headers["Location"], "http://localhost:5173", "from this machine, localhost stays")
            httpd.lan = True
            req = urllib.request.Request(f"http://127.0.0.1:{port}/pin/open?n=plants&id={ps['The app']['id']}",
                                         headers={"Host": f"192.168.1.5:{port}"})
            try:
                urllib.request.build_opener(NoRedirect).open(req)
            except urllib.error.HTTPError as err:
                self.assertEqual(err.headers["Location"], "http://192.168.1.5:5173", "from a phone, the machine's own address")
            httpd.lan = False
            boundary = "xyz"
            body = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"p\"\r\n\r\n0\r\n"
                    f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"sketch.png\"\r\n"
                    f"Content-Type: image/png\r\n\r\nPNGDATA\r\n--{boundary}--\r\n").encode()
            urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:{port}/pin/upload", data=body,
                                   headers={"Content-Type": f"multipart/form-data; boundary={boundary}"}))
            self.assertTrue((self.root / ".board" / "uploads" / "sketch.png").exists())
            self.assertEqual((self.root / ".board" / "uploads" / ".gitignore").read_text(), "*\n", "uploads stay out of git")
            post("/unpin", p=0, id=ps["The app"]["id"])
            self.assertNotIn("The app", [p["title"] for p in pins.pins(self.root)])
        finally:
            httpd.shutdown()
            httpd.server_close()


    def test_the_showcase_shows_what_was_made_and_tells_the_agent_what_the_person_thinks(self):
        board.track(self.root)
        (self.root / "lab").mkdir()
        (self.root / "lab" / "street.png").write_bytes(b"\x89PNG\r\n")
        run = lambda *a: subprocess.run([sys.executable, "-m", "colony", *a], cwd=self.root, capture_output=True,
                                        text=True, env=dict(os.environ, PYTHONPATH=str(ROOT)))
        out = run("show", "The London street at night", "--what", "838 lit windows on a phone", "--try",
                  "drag the hour slider", "--link", "lab/street.png", "--item", "R12")
        self.assertIn("shown", out.stdout)
        self.assertEqual(run("show", "Outside", "--what", "x", "--link", "../../etc/passwd").returncode, 2,
                         "nothing outside the project is shown")
        self.assertEqual(run("show", "No what").returncode, 2, "an entry says what it is")
        (self.root / "Pip’s Puddle Parade.pdf").write_bytes(b"%PDF-1.4 x")
        run("show", "The book", "--what", "the full draft", "--link", "Pip’s Puddle Parade.pdf")
        dead = run("show", "The playable case", "--what", "the 1660 investigation, end to end", "--link", "http://localhost:5173/case")
        self.assertEqual(dead.returncode, 2, "nothing answers there: the person would tap a dead link")
        showcase.add(self.root, "The playable case", "the 1660 investigation, end to end", link="http://localhost:5173/case")
        for n in range(showcase.FRESH):
            showcase.add(self.root, f"Older {n}", "an earlier build")
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), board.Handler)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        port = httpd.server_address[1]
        post = lambda path, **f: urllib.request.urlopen(urllib.request.Request(
            f"http://127.0.0.1:{port}{path}", data=urllib.parse.urlencode(f).encode()))
        try:
            xs = {x["title"]: x for x in showcase.entries(self.root)}
            page = urllib.request.urlopen(f"http://127.0.0.1:{port}/?p=0&view=showcase").read().decode()
            self.assertIn("Showcase", urllib.request.urlopen(f"http://127.0.0.1:{port}/?p=0").read().decode(), "a tab on every page")
            self.assertIn("Older 5", page)
            self.assertIn("Earlier (3)", page, "past the newest few, the rest fold into the project's history")
            self.assertLess(page.index("Older 5"), page.index("Earlier (3)"))
            self.assertGreater(page.index("The London street at night"), page.index("Earlier (3)"))
            self.assertIn("<b>Try:</b> drag the hour slider", page)
            shot = urllib.request.urlopen(f"http://127.0.0.1:{port}/showcase/open?n=plants&id={xs['The London street at night']['id']}")
            self.assertEqual(shot.headers["Content-Type"], "image/png")
            self.assertEqual(shot.headers["Content-Security-Policy"], "sandbox allow-scripts",
                             "a project's file runs as no origin: what it posts back is refused")
            forged = urllib.request.Request(f"http://127.0.0.1:{port}/showcase/comment", headers={"Origin": "null"},
                                            data=urllib.parse.urlencode(dict(p=0, id="x", text="forged")).encode())
            with self.assertRaises(urllib.error.HTTPError):
                urllib.request.urlopen(forged)
            book = urllib.request.urlopen(f"http://127.0.0.1:{port}/showcase/open?n=plants&id={xs['The book']['id']}")
            self.assertIn("filename*=UTF-8''Pip%E2%80%99s%20Puddle%20Parade.pdf", book.headers["Content-Disposition"],
                          "a name beyond Latin-1 opens")
            self.assertEqual(board.notes(self.root), [], "showing it waits on nobody")
            street = xs["The London street at night"]["id"]
            # stars are gone (the person: "Drop them"; in 22 entries none was given): a rating stored before stays in
            # the log, unread, and the old address for one records nothing
            board.append(self.root, showcase.FILE, {"type": "rate", "of": street, "at": board.now(), "stars": 4})
            try:
                post("/showcase/rate", p=0, id=street, stars=2)
            except urllib.error.HTTPError:
                pass
            post("/showcase/comment", p=0, id=street, text="The far windows flicker")
            x = showcase.get(self.root, street)
            self.assertNotIn("stars", x)
            self.assertEqual([c["text"] for c in x["comments"]], ["The far windows flicker"])
            told = [(n["text"], n.get("quiet", False)) for n in board.notes(self.root)]
            self.assertEqual(told, [('On "The London street at night" in the showcase: The far windows flicker', False)],
                             "a comment reaches the agent as a message; nothing else does")
            page = urllib.request.urlopen(f"http://127.0.0.1:{port}/?p=0&view=showcase").read().decode()
            self.assertIn("The far windows flicker", page)
            for gone in ("/showcase/rate", "class='star", "★", "Rate or comment"):
                self.assertNotIn(gone, page)
            for text in (board.PROTOCOL, (board.GUIDES / "roadmap.md").read_text()):
                self.assertNotIn("rating", text, "the agent's instructions no longer mention one")
            self.assertNotIn("rate", run("show", "A still", "--what", "a frame").stdout)
        finally:
            httpd.shutdown()
            httpd.server_close()


class ReaderTest(BoardBase):
    """The opener (R126, option B, the person's "Lets go B" and their four accepted points): one address for every file
    link they tap, formatting only what a phone shows badly; the trims; a deliverable shown again as one card."""

    def serve(self):
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), board.Handler)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        self.base = f"http://127.0.0.1:{httpd.server_address[1]}"
        return httpd

    def fetch(self, path, follow=True, **headers):
        """(status, headers, body) of a GET, its redirect followed or not."""
        class Stay(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *a):
                return None
        try:
            r = urllib.request.build_opener(*([] if follow else [Stay])).open(urllib.request.Request(self.base + path, headers=headers))
            return r.status, r.headers, r.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as err:
            return err.code, err.headers, err.read().decode("utf-8", "replace")

    def post(self, path, **fields):
        try:
            r = urllib.request.urlopen(urllib.request.Request(self.base + path, data=urllib.parse.urlencode(fields).encode()))
            return r.status, r.read().decode()
        except urllib.error.HTTPError as err:
            return err.code, err.read().decode()

    def test_the_opener_formats_only_what_a_phone_shows_badly_and_nothing_outside_the_project(self):
        from colony import opener
        board.track(self.root)
        (self.root / "docs" / "shots").mkdir(parents=True)
        (self.root / "docs" / "shots" / "a.png").write_bytes(b"\x89PNG\r\n\x1a\n")
        (self.root / "docs" / "gear.md").write_text("# Gear\n")
        (self.root / "docs" / "brief.md").write_text(
            "# The short version\n\nA line wrapped\nin the file, [the gear](gear.md), [its tent](gear.md#gear), [the shots](shots/),\n"
            "[gone](nowhere.md), [outside](../../etc/hostname) and [the web](https://example.com/x).\n\n![a shot](shots/a.png)\n\n"
            "1. first\n2. second\n\n---\n\nThe app runs at http://localhost:5173/case.\n\n"
            "- **Your test day, as worked out in [the gear](gear.md):** fine, and [`gear.md`](gear.md) as code.\n")
        (self.root / "notes.txt").write_text("Keep  this spacing\nand this line\n")
        (self.root / "book.pdf").write_bytes(b"%PDF-1.4 x")
        (self.root / "page.html").write_text("<html><head><title>Picks</title></head><body>pick one</body></html>")
        httpd = self.serve()
        status, _, doc = self.fetch("/open?n=plants&f=docs/brief.md")
        self.assertEqual(status, 200)
        article = doc.split("<article class='reader'>")[1].split("</article>")[0]
        self.assertIn("<h1 id='the-short-version'>The short version</h1>", article, "a heading at its own level")
        self.assertIn("A line wrapped in the file", article, "wrapped lines join, as Markdown says")
        self.assertIn("<a href='/open?n=plants&amp;f=docs/gear.md'>the gear</a>", article, "found from the document's own folder")
        self.assertIn("<a href='/open?n=plants&amp;f=docs/gear.md#gear'>its tent</a>", article)
        self.assertIn("<a href='/open?n=plants&amp;f=docs/shots'>the shots</a>", article, "a folder, through the same route")
        self.assertIn(", gone,", article.replace("\n", " "), "nothing there: its words, never a dead link")
        self.assertNotIn("etc/hostname", article, "outside the project: its words only")
        self.assertIn("<a href='https://example.com/x' target='_blank' rel='noopener'>the web</a>", article, "outside links as links")
        self.assertIn("<img src='/open?n=plants&amp;f=docs/shots/a.png' alt='a shot' loading='lazy'>", article, "its picture as itself")
        self.assertIn("<ol><li>first</li><li>second</li></ol><hr>", article, "numbered as numbered, a rule as a rule")
        self.assertIn("<a href='/open?n=plants&amp;u=http%3A%2F%2Flocalhost%3A5173%2Fcase' target='_blank' rel='noopener'>", article,
                      "an address on this machine, through the localhost rewrite")
        self.assertIn("<li><strong>Your test day, as worked out in <a href='/open?n=plants&amp;f=docs/gear.md'>the gear</a>:</strong> fine, "
                      "and <a href='/open?n=plants&amp;f=docs/gear.md'><code>gear.md</code></a> as code.</li>", article,
                      "bold around a link, as SnackStand's brief has it (the audit found its asterisks showing)")
        for source in ("](", "# The", "1. first", "---", "**"):
            self.assertNotIn(source, article, "no source on the page")
        _, _, txt = self.fetch("/open?n=plants&f=notes.txt")
        self.assertIn("<pre class='plain'>Keep  this spacing\nand this line\n</pre>", txt, "a text file as written, not joined")
        status, headers, _ = self.fetch("/open?n=plants&f=book.pdf")
        self.assertEqual((status, headers["Content-Type"], headers["Content-Security-Policy"]), (200, "application/pdf", None),
                         "a PDF to the browser's own viewer, unsandboxed: a phone's viewer is a plugin a sandbox refuses")
        _, headers, page = self.fetch("/open?n=plants&f=page.html")
        self.assertEqual(headers["Content-Security-Policy"], "sandbox allow-scripts", "a page runs as no origin")
        self.assertIn("window.colony={send:", page, "with colony.send, as Chat gives it")
        _, _, folder = self.fetch("/open?n=plants&f=docs")
        self.assertIn("<a class='frow' href='/open?n=plants&amp;f=docs/shots'>📁 shots/</a>", folder, "a folder lists what is in it")
        self.assertIn("<a class='frow' href='/open?n=plants&amp;f=docs/brief.md'>📄 brief.md", folder)
        _, _, shots = self.fetch("/open?n=plants&f=docs/shots")
        self.assertIn("<img src='/open?n=plants&amp;f=docs/shots/a.png' alt='a.png' loading='lazy'>", shots, "its pictures, each a tap")
        port = httpd.server_address[1]
        case = "/open?n=plants&u=" + urllib.parse.quote("http://localhost:5173/case", safe="")
        self.assertEqual(self.fetch(case, follow=False)[1]["Location"], "http://localhost:5173/case", "from this machine, as it is")
        httpd.lan = True
        self.assertEqual(self.fetch(case, follow=False, Host=f"192.168.1.5:{port}")[1]["Location"], "http://192.168.1.5:5173/case",
                         "from a phone, at the machine's own address")
        httpd.lan = False
        (self.root / "out").symlink_to("/etc")
        for refused in ("/open?n=plants&f=../../etc/hostname", "/open?n=plants&f=/etc/hostname", "/open?n=plants&f=out/hostname",
                        "/open?p=7&f=notes.txt", "/open?p=-1&f=notes.txt", "/open?n=plants&f=missing.md", "/open?n=plants&u=javascript:alert(1)"):
            self.assertEqual(self.fetch(refused)[0], 404, refused)
        # a very long file: its first part, the whole a tap away, rendered, never its source; a cut-off preview never editable
        (self.root / "long.md").write_text("# Long\n\n" + "".join(f"Line {k}.\n\n" for k in range(30)))
        pins.add(self.root, "long.md", "Long", by="agent")
        with patch.object(opener, "LONG", 60):
            _, _, cut = self.fetch("/open?n=plants&f=long.md")
            _, _, whole = self.fetch("/open?n=plants&f=long.md&whole=1")
        self.assertIn("href='/open?n=plants&amp;f=long.md&amp;whole=1'>Open the whole file</a>", cut)
        self.assertNotIn("Line 29.", cut)
        self.assertNotIn("/pin/edit", cut, "a cut-off preview is never editable")
        self.assertIn("<p>Line 29.</p>", whole, "the whole file, rendered")
        self.assertIn("/pin/edit", whole)
        # an old link to the steward's files (p=steward) is no project's: never read as project 0
        self.assertEqual(self.fetch("/open?p=steward&f=notes.txt")[0], 404, "not project 0's")

    def test_every_file_link_the_person_taps_goes_through_the_opener_and_old_links_hand_over(self):
        from colony import nest
        board.track(self.root)
        (self.root / "brief.md").write_text("# Brief\n")
        (self.root / "shot.png").write_bytes(b"\x89PNG\r\n\x1a\n")
        p = pins.add(self.root, "brief.md", "The brief", by="agent")
        pins.add(self.root, "http://localhost:5173", "The app", kind="url")
        x = showcase.add(self.root, "The brief, shown", "the plan", "Read brief.md", link="brief.md")
        shot = showcase.add(self.root, "A shot", "a picture", link="shot.png")
        nest.join(self.root, "garden")
        reg = board.registry()
        pages = {v: board.render(reg, 0, v) for v in ("overview", "library", "showcase")}
        pages["nest"] = board.nest_page(reg, "garden")
        pages["chat"] = board.chat_prose(f"See [the brief]({self.root}/brief.md) and ![a shot]({self.root}/shot.png)", 0, self.root)
        pages["since"] = board.since_html(0, self.root, {"at": "2000-01-01T00:00:00Z", "head": ""})
        for name, page in pages.items():
            for old in ("/pin/open", "/showcase/open", "/chat/file"):
                self.assertNotIn(old, page, f"{name}: no file link by its old address")
        pinned = f"href='/open?n=plants&amp;f=brief.md&amp;pin={p['id']}'"
        for name in ("overview", "library", "since"):
            self.assertIn(pinned, pages[name], f"{name}: a pin opens through the opener")
        self.assertIn(f"href='/open?n=plants&amp;f=brief.md&amp;s={x['id']}'", pages["showcase"])
        self.assertIn(f"href='/open?n=plants&amp;f=brief.md&amp;s={x['id']}'", pages["since"], "a Since line, carrying its entry")
        self.assertIn(f"<img class='shot' src='/open?n=plants&amp;f=shot.png&amp;s={shot['id']}'", pages["showcase"])
        self.assertIn("href='/open?n=plants&amp;u=http%3A%2F%2Flocalhost%3A5173' target='_blank'", pages["library"])
        self.assertIn("href='/open?n=plants&f=brief.md' target='_blank' rel='noopener'>📄 the brief</a>", pages["chat"])
        self.assertIn("/open?n=plants&amp;f=brief.md", pages["nest"])
        self.serve()
        status, headers, _ = self.fetch(f"/showcase/open?n=plants&id={x['id']}", follow=False)
        self.assertEqual((status, headers["Location"]), (303, f"/open?n=plants&f=brief.md&s={x['id']}"), "an old link hands over, its entry kept")
        status, headers, _ = self.fetch(f"/pin/open?n=plants&id={p['id']}", follow=False)
        self.assertEqual((status, headers["Location"]), (303, f"/open?n=plants&f=brief.md&pin={p['id']}"), "and a pin's, the pin kept")

    def test_an_edit_that_meets_a_change_made_meanwhile_keeps_the_draft_and_overwrites_nothing(self):
        board.track(self.root)
        (self.root / "brief.md").write_text("# Brief\n\nFirst.\n")
        (self.root / "loose.md").write_text("# Not pinned\n")
        p = pins.add(self.root, "brief.md", "The brief", by="agent")
        self.serve()
        _, _, editor = self.fetch(f"/pin/edit?n=plants&id={p['id']}")
        opened = dict(re.findall(r"name='(mtime|size)' value='(\d+)'", editor))
        self.assertEqual(set(opened), {"mtime", "size"}, "the form carries what the file was as it opened")
        (self.root / "brief.md").write_text("# Brief\n\nFirst, and the agent's second.\n")        # the agent writes meanwhile
        status, page = self.post("/pin/save", p=0, id=p["id"], text="# Brief\n\nMine.\n", **opened)
        self.assertEqual(status, 409)
        self.assertEqual((self.root / "brief.md").read_text(), "# Brief\n\nFirst, and the agent's second.\n", "nothing overwritten")
        [draft] = (self.root / ".board" / "drafts").glob("brief-*.md")
        self.assertEqual(draft.read_text(), "# Brief\n\nMine.\n", "the person's draft, kept on disk, named for the file and time")
        self.assertEqual((draft.parent / ".gitignore").read_text(), "*\n", "never in git")
        self.assertIn("Mine.", page)
        self.assertIn("First, and the agent&#x27;s second.", page, "both shown")
        told = [n for n in board.notes(self.root) if ".board/drafts/brief-" in n["text"]]
        self.assertTrue(len(told) == 1 and told[0]["quiet"], "the agent hears where the draft is, quietly")
        _, _, editor = self.fetch(f"/pin/edit?n=plants&id={p['id']}")
        now = dict(re.findall(r"name='(mtime|size|back)' value='([^']+)'", editor))
        self.assertEqual(html.unescape(now["back"]), f"/open?n=plants&f=brief.md&pin={p['id']}", "saved, back to its reading page")
        status, after = self.post("/pin/save", p=0, id=p["id"], text="# Brief\n\nMine, again.\n", **dict(now, back=html.unescape(now["back"])))
        self.assertEqual((self.root / "brief.md").read_text(), "# Brief\n\nMine, again.\n", "unchanged meanwhile: saved")
        self.assertIn("<p>Mine, again.</p>", after, "back on its reading page")
        _, _, loose = self.fetch("/open?n=plants&f=loose.md")
        self.assertNotIn("/pin/edit", loose, "unpinned: read-only, so a phone can't write any file in the project")
        self.assertIn("action='/open/comment'", loose, "Comment only")

    def test_each_tab_shows_its_own_thing_once_and_a_row_its_title_and_why(self):
        board.track(self.root)
        reg = board.registry()
        front = board.render(reg, 0, "overview")
        self.assertIn("<b>Vision</b>", front)
        self.assertIn("Roadmap: 1/3", front)
        for view in ("roadmap", "library", "showcase"):
            page = board.render(reg, 0, view)
            self.assertNotIn("<b>Vision</b>", page, f"{view}: the vision fold is the Overview's")
            self.assertNotIn("Roadmap: 1/3", page, f"{view}: and the plan's count")
        (self.root / "gone.md").write_text("# Gone\n")
        pins.add(self.root, "gone.md", "An old draft", "kept for the record", by="agent")
        (self.root / "gone.md").unlink()
        library = board.render(reg, 0, "library")
        self.assertIn("<span class='pintitle gone'><span class='pt'>📄 An old draft</span></span>", library,
                      "a pin whose file left the project, named, with nothing to tap that leads nowhere")
        self.assertIn("<div class='who'>no longer in the project</div>", library)

    def test_a_showcase_card_is_three_lines_one_button_and_its_try_as_links(self):
        board.track(self.root)
        (self.root / "notes" / "screens").mkdir(parents=True)
        (self.root / "notes" / "screens" / "a.png").write_bytes(b"\x89PNG\r\n\x1a\n")
        (self.root / "notes" / "results.md").write_text("# Results\n")
        (self.root / "report.pdf").write_bytes(b"%PDF-1.4 x")
        x = showcase.add(self.root, "The report", "word " * 120, "Screenshots in notes/screens (at 1440 and 390); results in "
                         "notes/results.md, not notes/gone.md, or the app at http://localhost:8765/.", link="report.pdf")
        shot = showcase.add(self.root, "A screen", "the outbox", link="notes/screens/a.png")
        showcase.add(self.root, "The atlas", "the economy now", link="https://claude.ai/artifact/abc")
        page = board.render(board.registry(), 0, "showcase")
        card = page.split(f"id='s-{x['id']}'")[1]
        self.assertIn("<div class='what clamp'>", card, "what it is: three lines")
        self.assertIn(">More</button>", card, "then More")
        self.assertIn(f"<a class='open' href='/open?n=plants&amp;f=report.pdf&amp;s={x['id']}&amp;viewer=1'>"
                      "Open report.pdf</a>", card, "one button that says what it opens")
        self.assertIn(f"<a href='/open?n=plants&amp;f=notes/screens&amp;s={x['id']}'>notes/screens</a>", card, "Try's paths as links")
        self.assertIn(f"<a href='/open?n=plants&amp;f=notes/results.md&amp;s={x['id']}'>notes/results.md</a>,", card)
        self.assertIn("not notes/gone.md, or", card, "a path not there stays words: no dead link")
        self.assertIn("<a href='/open?n=plants&amp;u=http%3A%2F%2Flocalhost%3A8765%2F' target='_blank' rel='noopener'>"
                      "http://localhost:8765/</a>.", card, "an address, through the rewrite")
        pic = page.split(f"id='s-{shot['id']}'")[1].split("<div class='card show'")[0]
        self.assertIn(f"<img class='shot' src='/open?n=plants&amp;f=notes/screens/a.png&amp;s={shot['id']}'", pic,
                      "a picture fitted to the screen, a tap to open it whole")
        self.assertNotIn("class='open'", pic, "the picture is its one way in")
        self.assertIn(">Open the artifact on claude.ai</a>", page)
        self.assertNotIn("Open it →", page)

    def test_a_link_shown_again_is_one_card_its_earlier_showings_kept_under_it(self):
        board.track(self.root)
        (self.root / "atlas.pdf").write_bytes(b"%PDF-1.4 x")
        first = self.cli("show", "Atlas v1", "--what", "the first cut", "--link", "atlas.pdf")
        [a] = showcase.entries(self.root)
        showcase.comment(self.root, a["id"], "The legend is too small")
        second = self.cli("show", "Atlas v2", "--what", "every source in", "--try", "start on page 2", "--link", "atlas.pdf")
        self.assertNotIn("fold", first.stdout)
        self.assertIn("It becomes the card for atlas.pdf, its earlier showings (1) folded under it", second.stdout,
                      "the agent hears that its new version took the card")
        b = showcase.entries(self.root)[0]
        page = board.render(board.registry(), 0, "showcase")
        self.assertEqual(page.count("<div class='card show'"), 1, "one card for the deliverable")
        card = page.split(f"id='s-{b['id']}'")[1]
        self.assertLess(card.index("Atlas v2"), card.index("Shown before · 1"))
        before = card.split("Shown before · 1")[1]
        for kept in ("Atlas v1", "the first cut", "The legend is too small", board.local_day(a["at"])):
            self.assertIn(kept, before, "its date, story and comments intact")
        self.assertIn(f"href='/open?n=plants&amp;f=atlas.pdf&amp;s={a['id']}&amp;viewer=1'", before, "opened from the history fold: that showing")
        self.assertEqual([x["id"] for x in showcase.entries(self.root)], [b["id"], a["id"]], "none deleted or merged")
        since = board.since_html(0, self.root, {"at": "2000-01-01T00:00:00Z", "head": ""})
        for x in (a, b):
            self.assertIn(f"new to see: <a href='/open?n=plants&amp;f=atlas.pdf&amp;s={x['id']}&amp;viewer=1'", since, "Since lists each showing")

    def test_a_comment_where_a_file_opens_is_on_what_it_was_opened_from_and_back_keeps_their_place(self):
        from colony import opener
        board.track(self.root)
        (self.root / "brief.md").write_text("# Brief\n")
        (self.root / "loose.md").write_text("# Loose\n")
        p = pins.add(self.root, "brief.md", "The brief", by="agent")
        a = showcase.add(self.root, "Brief v1", "first", link="brief.md")
        b = showcase.add(self.root, "Brief v2", "second", link="brief.md")
        self.serve()
        _, _, from_old = self.fetch(f"/open?n=plants&f=brief.md&s={a['id']}")
        self.assertIn("action='/showcase/comment'", from_old)
        self.assertIn(f"name='id' value='{a['id']}'", from_old, "a showing keeps its identity")
        self.post("/showcase/comment", p=0, id=a["id"], text="v1 read better", back=f"/open?n=plants&f=brief.md&s={a['id']}&sent=1")
        self.assertEqual([c["text"] for c in showcase.get(self.root, a["id"])["comments"]], ["v1 read better"])
        self.assertEqual(showcase.get(self.root, b["id"])["comments"], [])
        self.assertIn("action='/pin/comment'", self.fetch(f"/open?n=plants&f=brief.md&pin={p['id']}")[2], "from a pin: on the pin")
        self.post("/open/comment", p=0, f="loose.md", text="Is this still current?", back="/open?n=plants&f=loose.md")
        [n] = [n for n in board.notes(self.root) if (n["anchor"] or {}).get("file")]
        self.assertEqual((n["anchor"], n["author"]), ({"file": "loose.md"}, "person"))
        self.assertIn("on file loose.md: On loose.md, opened on the board: Is this still current?", board.render_notes([n], "Notes:"))
        self.assertEqual(self.post("/open/comment", p=0, f="../../etc/hostname", text="x", back="/")[0], 404)
        self.assertIn("<p class='sent'>Sent: it reaches the agent as a message.</p>", self.fetch("/open?n=plants&f=loose.md&sent=1")[2])
        _, _, came = self.fetch(f"/open?n=plants&f=brief.md&pin={p['id']}", Referer=self.base + "/?p=0&view=library")
        self.assertIn(f"href='{html.escape(opener.return_ref(self.root, 'library'), quote=True)}'>‹ Back to Library</a>", came,
                      "back to this project's Library through its registered identity")
        _, _, cold = self.fetch(f"/open?n=plants&f=brief.md&s={b['id']}")
        self.assertIn(f"href='{html.escape(opener.return_ref(self.root, 'showcase', 's-' + b['id']), quote=True)}'>‹ Back to Showcase</a>", cold,
                      "opened from nowhere: back to where it lives")

    def test_agents_see_the_headings_in_use_and_each_pins_heading(self):
        board.track(self.root)
        for name in ("places", "people", "notes"):
            (self.root / f"{name}.md").write_text(f"# {name}\n")
        self.assertIn('Headings in use: "World" (1)', self.cli("pin", "places.md", "--group", "World").stdout)
        self.cli("pin", "people.md", "--group", "World")
        self.assertIn('Headings in use: "World" (2), under none (1)', self.cli("pin", "notes.md").stdout)
        listing = self.cli("pins").stdout
        self.assertLess(listing.index("World:"), listing.index("places.md"))
        self.assertLess(listing.index("people.md"), listing.index("Under no heading:"))
        self.assertLess(listing.index("Under no heading:"), listing.index("notes.md"))

    def test_the_sweep_lists_every_pin_and_entry_across_the_projects_each_a_tap(self):
        from colony import opener
        board.track(self.root)
        shop = Path(self.tmp.name) / "shop"
        shop.mkdir()
        (shop / "ROADMAP.md").write_text(ROADMAP)
        board.track(shop)
        (self.root / "brief.md").write_text("# Brief\n")
        (self.root / "old.md").write_text("# Old\n")
        p = pins.add(self.root, "brief.md", "The brief", by="agent")
        pins.add(self.root, "old.md", "Old notes", by="agent")
        (self.root / "old.md").unlink()
        x = showcase.add(self.root, "The brief, shown", "the plan", link="brief.md")
        bare = showcase.add(shop, "The menu", "no link to it")
        page = opener.sweep(board.registry())
        self.assertIn("4 in all.", page)
        self.assertIn(f"href='/open?n=plants&amp;f=brief.md&amp;pin={p['id']}'", page, "as the Library opens it")
        self.assertIn(f"href='/open?n=plants&amp;f=brief.md&amp;s={x['id']}'", page, "as the Showcase opens it")
        self.assertIn("📄 Old notes · no longer in the project", page, "named, not a dead link")
        self.assertIn(f"href='/?n=shop&amp;view=showcase#s-{bare['id']}'", page, "an entry with no link opens its card")
        self.assertLess(page.index("<h2>plants</h2>"), page.index("<h2>shop</h2>"))


class ClearTest(BoardBase):
    def test_clear_closes_or_sets_aside_each_kind_tells_the_agent_quietly_and_lets_it_come_back(self):
        board.track(self.root)
        saved = (console.snapshot, console.screen, console.type_into, console.ensure)
        state = {"state": "idle"}
        typed = []
        console.snapshot = lambda root, lines=6, name=None: {"state": state["state"], "lines": ["x"]}
        console.screen = lambda name: NeedsYouTest.CHOICE
        console.type_into = hearing(typed)
        console.ensure = lambda root, name=None, label=None, settle=0: None
        try:
            (self.root / "ROADMAP.md").write_text(ROADMAP.replace("- [~] R2 water log", "- [?] R2 water log"))
            board.append(self.root, "gates.jsonl", {"type": "gate", "id": "g1", "at": board.now(), "question": "Ship it?"})
            board.record_ask(self.root, "t1", "Done. Keep the old column?")
            state["state"] = "needs you"
            kinds = {w["kind"]: w["key"] for w in board.waiting_items(self.root)}
            self.assertEqual(set(kinds), {"gate", "ask", "verify", "choice"})
            for key in kinds.values():
                board.clear_waiting(self.root, key)
            self.assertEqual(board.waiting_items(self.root), [], "all cleared, everywhere")
            quiet = [n for n in board.notes(self.root) if n.get("quiet")]
            self.assertEqual(len(quiet), 3, "gate, question and item to verify are told; a blocked prompt can't be")
            monitor.Watcher().mail()
            self.assertEqual(typed, [], "a quiet note doesn't wake the agent")
            state["state"] = "idle"
            board.waiting_items(self.root)                        # the prompt has gone: its clearing is forgotten
            state["state"] = "needs you"
            self.assertEqual([w["kind"] for w in board.waiting_items(self.root)], ["choice"], "the same prompt again shows again")
        finally:
            console.snapshot, console.screen, console.type_into, console.ensure = saved


class AskTest(BoardBase):
    """A turn that asks the person something waits on them: one entry, the whole turn, until they answer."""
    def hook(self, *args, payload=None):
        return subprocess.run([sys.executable, "-m", "colony", *args], cwd=self.root, capture_output=True, text=True,
                              input=json.dumps(payload or {}), env=dict(os.environ, PYTHONPATH=str(ROOT)))

    def transcript(self, *turns):
        path = Path(self.tmp.name) / "t.jsonl"
        lines = []
        for n, (who, content) in enumerate(turns):
            body = content if who == "user" else [{"type": "text", "text": content}] if isinstance(content, str) else content
            lines.append(json.dumps({"type": who, "uuid": f"u{n}", "message": {"role": who, "content": body}}))
        path.write_text("\n".join(lines) + "\n")
        return {"transcript_path": str(path)}

    def test_a_gate_settled_in_conversation_is_recorded_by_the_agent_and_stops_waiting(self):
        board.track(self.root)
        gid = self.hook("gate", "Keep the old column?").stdout.split()[1]
        self.assertEqual([w["kind"] for w in board.waiting_items(self.root)], ["gate"])
        self.assertIn("answered", self.hook("gate", "--answered", gid, "keep it, they said").stdout)
        self.assertEqual(board.waiting_items(self.root), [], "it clears everywhere")
        self.assertEqual(board.notes(self.root), [], "the agent heard it already: no note back")

    def test_one_entry_per_turn_with_all_of_it_and_it_clears_when_the_person_answers(self):
        board.track(self.root)
        t = self.transcript(("user", "tidy the export"),
                            ("assistant", [{"type": "text", "text": "I looked at the export."},
                                           {"type": "tool_use", "id": "x", "name": "Bash", "input": {}}]),
                            ("user", [{"type": "tool_result", "tool_use_id": "x", "content": "ok"}]),
                            ("assistant", "Two options. Keep the old column? Or drop it?"))
        self.hook("turn", payload=t)
        self.assertEqual(board.asks(self.root), [], "a question mark alone asks nothing: the agent says so")
        self.assertIn("will wait on the person", self.hook("needs-you").stdout)
        self.hook("turn", payload=t)
        self.hook("turn", payload=t)                                   # the same turn again: no second entry
        [a] = board.asks(self.root)
        self.assertIn("I looked at the export.", a["text"], "the whole turn, not just the question")
        self.assertIn("Keep the old column? Or drop it?", a["text"])
        self.hook("notes", "--deliver", payload={"prompt": "[colony] You have mail from another project."})
        self.assertEqual(len(board.asks(self.root)), 1, "colony's own nudge is not an answer")
        self.hook("notes", "--deliver", payload={"prompt": "keep it"})
        self.assertEqual(board.asks(self.root), [], "answering in the console clears it")
        self.hook("turn", payload=self.transcript(("user", "go"), ("assistant", "Done; all tests pass. See `x?y` and https://a.b/?q")))
        self.assertEqual(board.asks(self.root), [], "no question, nothing waits: code and links don't count")

    def test_only_the_persons_or_their_monitors_note_answers_the_agents_question(self):
        board.track(self.root)
        board.record_ask(self.root, "t1", "Which format do you want?")
        for author in ("colony", "suggestion"):
            board.add_note(self.root, None, f"A notice from {author}.", author=author)
        self.hook("notes", "--deliver")
        self.assertEqual(len(board.asks(self.root)), 1, "colony's own notices answer nothing")
        for author in ("monitor", "person"):
            with self.subTest(author=author):
                board.record_ask(self.root, "t-" + author, "Which delimiter?")
                board.add_note(self.root, None, "CSV, with commas.", author=author)
                self.hook("notes", "--deliver")
                self.assertEqual(board.asks(self.root), [])


class MilestoneTest(BoardBase):
    def test_a_milestone_between_two_others_is_its_own(self):
        road = board.roadmap(None, "# R\n\nGoal.\n\n## M3 — V1\n\n- [x] R1 a\n\n## M3.5 — V1.5: finished\n\n- [~] R2 b\n\n## M4 — Later\n\n- [ ] R3 c\n")
        self.assertEqual([m["id"] for m in road["milestones"]], ["M3", "M3.5", "M4"])
        self.assertEqual(board.items(road)["R2"]["milestone"], "M3.5")


class ReadyTest(BoardBase):
    def test_what_is_ready_reads_as_a_plain_request_and_approving_tells_the_agent(self):
        board.track(self.root)
        (self.root / "ROADMAP.md").write_text(ROADMAP.replace("- [~] R2 water log", "- [?] R2 Water log (spec row 5; built) — design/specs/5-log.md"))
        html_ = "".join(board.waiting_on(0, self.root, "/"))
        self.assertIn("Water log", html_)
        self.assertNotIn("spec row", html_, "without the agent's words, at least not its working notes")
        run = lambda *a: subprocess.run([sys.executable, "-m", "colony", *a], cwd=self.root, capture_output=True,
                                        text=True, env=dict(os.environ, PYTHONPATH=str(ROOT)))
        run("ready", "R2", "You can log each watering and see when each plant is due.", "--check", "Water a plant in the app, then look at its page.")
        html_ = "".join(board.waiting_on(0, self.root, "/"))
        self.assertIn("see when each plant is due", html_)
        self.assertIn("Water a plant in the app", html_)
        self.assertIn(">Approve<", html_)
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), board.Handler)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        port = httpd.server_address[1]
        post = lambda **f: urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:{port}/approve", data=urllib.parse.urlencode(f).encode()))
        try:
            post(p=0, item="R2", verdict="not-yet", text="the dates are in the wrong format")
            self.assertIn("Not yet, on R2: the dates", board.notes(self.root)[-1]["text"])
            self.assertEqual(board.moments(self.root), [], "not yet: back with the agent, off the list at once")
            run("ready", "R2", "The dates read as you asked.")
            self.assertEqual(len(board.moments(self.root)), 1, "ready again: back on the list")
            post(p=0, item="R2", text="")
            self.assertIn("The person approved R2", board.notes(self.root)[-1]["text"])
            self.assertEqual(board.moments(self.root), [], "approved: it's off the list at once")
        finally:
            httpd.shutdown()
            httpd.server_close()

    def test_the_plan_says_waiting_on_the_person_exactly_when_their_list_holds_it(self):
        board.track(self.root)
        plan = self.root / "ROADMAP.md"
        self.assertIn("- [~] R2 water log", plan.read_text())
        run = lambda *a: subprocess.run([sys.executable, "-m", "colony", *a], cwd=self.root, capture_output=True,
                                        text=True, env=dict(os.environ, PYTHONPATH=str(ROOT)))
        # said ready while still marked in progress: the mark follows, so the person's list has it
        out = run("ready", "R2", "You can log each watering.")
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn("- [?] R2 water log", plan.read_text())
        self.assertIn("from [~] to [?]", out.stdout)
        self.assertEqual([w["key"] for w in board.waiting_items(self.root)], ["verify:R2"])
        # an item not on the plan: refused, and nothing recorded that no one would see
        out = run("ready", "R99", "Something else.")
        self.assertEqual(out.returncode, 2)
        self.assertIn("isn't on your plan", out.stderr)
        self.assertNotIn("R99", board.ready_notes(self.root))
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), board.Handler)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        port = httpd.server_address[1]
        post = lambda **f: urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:{port}/approve", data=urllib.parse.urlencode(f).encode()))
        try:
            # Not yet: off their list, and the plan no longer says it waits on them
            post(p=0, item="R2", verdict="not-yet", text="the dates are wrong")
            self.assertEqual(board.waiting_items(self.root), [])
            self.assertIn("- [~] R2 water log", plan.read_text())
            self.assertIn("back at [~] in your plan", board.notes(self.root)[-1]["text"])
            self.assertEqual(run("ready", "R2", "The dates read as you asked.").returncode, 0)
            self.assertIn("- [?] R2 water log", plan.read_text())
            self.assertEqual([w["key"] for w in board.waiting_items(self.root)], ["verify:R2"])
        finally:
            httpd.shutdown()
            httpd.server_close()


class RemoveTest(BoardBase):
    def test_any_project_can_come_off_the_board_or_be_deleted_into_the_trash(self):
        shelf = Path(self.tmp.name) / "shelf"
        (shelf / "bird").mkdir(parents=True)
        (shelf / "bird" / "game.html").write_text("<canvas></canvas>")
        board.save_registry(dict(board.registry(), roots=[str(shelf)]))
        board.track(self.root)
        bird = shelf / "bird"
        self.assertIn(bird, board.projects())
        board.remove_project(bird)
        self.assertNotIn(bird, board.projects(), "off the board, though its folder is still a project folder's subfolder")
        self.assertTrue((bird / "game.html").exists(), "its files stay")
        board.show_project(bird)
        self.assertIn(bird, board.projects())
        dest = board.delete_project(bird)
        self.assertFalse(bird.exists())
        self.assertTrue((dest / "game.html").exists(), "deleted into the trash, where it can be restored")
        self.assertEqual(dest.parent, board.home() / "trash")
        self.assertNotIn(bird, board.projects())
        board.remove_project(self.root)
        self.assertNotIn(str(self.root), board.registry()["projects"], "a project added by hand comes off too")


class TabTest(BoardBase):
    def test_switching_to_a_project_starts_on_its_overview(self):
        board.track(self.root)
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), board.Handler)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        port = httpd.server_address[1]
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/?p=0&view=roadmap").read()
            page = urllib.request.urlopen(f"http://127.0.0.1:{port}/?p=0").read().decode()
            self.assertIn("class='on' href='/?n=plants&view=overview'", page, "a project's chip opens its Overview")
        finally:
            httpd.shutdown()
            httpd.server_close()


class ConsultTest(BoardBase):
    """Consulting at a decision costly to change: a fresh model from each of two families, hard caps, at most two
    rounds, a monthly budget, an off switch."""

    def fake(self, spent=0.3):
        calls = []

        def consult(brief, model, effort, project, price=None):
            calls.append({"brief": brief, "model": model, "effort": effort, "price": price})
            return {"text": f"point from {model}", "cost": spent, "usage": {}, "error": None}
        return calls, consult

    def setUp(self):
        super().setUp()
        from colony import consult
        self.consult = consult
        self.calls, fake = self.fake()
        self.saved = {k: p.consult for k, p in providers.PROVIDERS.items()}
        for p in providers.PROVIDERS.values():
            p.consult = fake
        board.set_setting("consultants", "claude=claude-opus-5-5:high,codex=gpt-6-astra:high")

    def tearDown(self):
        for k, p in providers.PROVIDERS.items():
            del p.consult                         # the instance attribute: the class's method again
        super().tearDown()

    def test_two_families_answer_a_brief_in_the_persons_words_and_the_cost_is_logged(self):
        rec = self.consult.run(self.root, "R3", "How should reminders work?", "Plants are in plants.db (db.py:12).")
        self.assertIn("don't survey the project", self.calls[0]["brief"])   # bounded: no wild-goose chase
        self.assertEqual(sorted(c["model"] for c in self.calls), ["claude-opus-5-5", "gpt-6-astra"])   # asked side by side
        brief = self.calls[0]["brief"]
        self.assertIn("A tool for my plants.", brief)             # the person's goal, verbatim
        self.assertIn("roadmap item R3: reminders", brief)
        self.assertIn("plants.db (db.py:12)", brief)
        self.assertNotIn("revised approach", brief)               # round one is blind to the plan
        self.assertIsNone(self.calls[0]["price"])                 # Claude Code reports its own cost
        self.assertIsNone(self.calls[1]["price"])                 # Codex doesn't, and no benchmark data prices it here
        self.assertEqual(rec["cost"], 0.6)
        self.assertIn("Consultant 2: gpt-6-astra at high", self.consult.report(rec))

    def test_a_second_round_needs_an_accepted_change_and_there_is_never_a_third(self):
        rec = self.consult.run(self.root, "R3", "q", "d")
        with self.assertRaisesRegex(ValueError, "first round"):
            self.consult.run(self.root, "R3", "q reworded", "d")
        with self.assertRaisesRegex(ValueError, "accepted a change"):
            self.consult.run(self.root, "R3", "q", "d", plan="revised", rnd=2)
        self.consult.adopt(self.root, rec["id"], "point 2: keep reminders local")
        self.consult.run(self.root, "R3", "q", "d", plan="the revised plan", rnd=2)
        self.assertIn("the revised plan", self.calls[-1]["brief"])
        with self.assertRaisesRegex(ValueError, "both its rounds"):
            self.consult.run(self.root, "R3", "q", "d", plan="again", rnd=2)

    def test_a_consultant_that_failed_is_no_view_and_an_attempt_with_none_is_no_round(self):
        # a project's report: in a network outage one consultant's "answer" was its API error, headed as a success,
        # the other gave none, and the attempt counted as round one, so the item could not be consulted again
        failed = lambda brief, model, effort, project, price=None: {
            "text": "", "cost": 0.0, "usage": {}, "error": "API Error: Can't reach the API server"}
        for p in providers.PROVIDERS.values():
            p.consult = failed
        with self.assertRaisesRegex(ValueError, "No views came back .*Can't reach.* not a round"):
            self.consult.run(self.root, "R3", "q", "d")
        self.assertEqual(self.consult.records(self.root), [])                 # logged, but counted as no round
        self.assertEqual(len(board.read(self.root, "consults.jsonl")), 1)
        board.append(self.root, "consults.jsonl", {                           # one recorded before this fix
            "type": "consult", "id": "cold", "decision": "R3", "round": 1, "question": "q", "cost": 0, "at": "x",
            "answers": [{"model": "m1", "text": "API Error: Can't reach the API server", "error": "success"},
                        {"model": "m2", "text": "", "error": "no answer"}]})
        self.assertEqual(self.consult.records(self.root), [])
        calls, ok = self.fake()
        for n, p in enumerate(providers.PROVIDERS.values()):                  # one answers, one fails: a round
            p.consult = ok if n == 0 else failed
        rec = self.consult.run(self.root, "R3", "q", "d")
        report = self.consult.report(rec)
        self.assertIn("[failed: API Error: Can't reach the API server] No view from this consultant.", report)
        self.assertNotIn("[success]", report)
        self.assertEqual([r["id"] for r in self.consult.records(self.root)], [rec["id"]])

    def test_the_off_switch_stops_a_run_and_nothing_else_limits_one(self):
        board.set_setting("consult", "off")
        with self.assertRaisesRegex(ValueError, "off"):
            self.consult.run(self.root, "R3", "q", "d")
        board.set_setting("consult", "on")
        for n in range(1, 4):                                    # no budget: every decision gets its consultation
            self.consult.run(self.root, f"R{n}", "q", "d")
        self.assertEqual(len(self.calls), 6)

    def test_settings_show_the_auto_pick_and_the_person_can_change_or_restore_it(self):
        board.set_setting("consultants", "")
        from colony import bench
        saved = bench.role_pick
        bench.role_pick = lambda k, role, entries=None, **kwargs: {"model": "claude-opus-5-5" if k == "claude" else "gpt-6-astra", "effort": "max", "why": "the intelligence goal for judgement"}
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), board.Handler)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        port = httpd.server_address[1]
        try:
            page = board.settings_page(board.registry())
            self.assertIn("Auto: claude-opus-5-5 at max", page)
            self.assertIn("Auto picks the intelligence goal for judgement", page)
            post = lambda d: urllib.request.urlopen(urllib.request.Request(
                f"http://127.0.0.1:{port}/consulting", data=urllib.parse.urlencode(d).encode()))
            post({"consult": "on", "consultant_claude": "claude-sonnet-5:medium", "consultant_codex": "auto"})
            self.assertEqual(board.registry()["settings"]["consultants"], {"claude": {"model": "claude-sonnet-5", "effort": "medium"}})
            self.assertEqual(self.consult.pick("claude")[:2], ("claude-sonnet-5", "medium"))
            post({"consultant_claude": "auto"})                  # unticked: off, and back to the cards' pick
            s = board.registry()["settings"]
            self.assertEqual((s["consult"], s["consultants"]), (False, {}))
        finally:
            bench.role_pick = saved
            httpd.shutdown()
            httpd.server_close()

    def test_one_family_is_one_consultant_said_plainly_never_a_second_of_the_same_family(self):
        board.set_setting("providers", "claude")
        who, note = self.consult.consultants()
        self.assertEqual([k for k, *_ in who], ["claude"])
        self.assertIn("only one model family", note)
        with self.assertRaises(KeyError):
            providers.get("gemini", strict=True)

    def test_without_a_choice_each_family_takes_its_step_up_model_at_its_best_effort(self):
        from colony import bench
        board.set_setting("consultants", "")
        saved = bench.role_pick
        bench.role_pick = lambda k, role, entries=None, **kwargs: {"model": "claude-opus-5-5" if k == "claude" else "gpt-6-astra", "effort": "max", "why": "the intelligence goal for judgement"}
        try:
            who, _ = self.consult.consultants()
        finally:
            bench.role_pick = saved
        self.assertEqual([(k, m, e) for k, m, e, _ in who], [("claude", "claude-opus-5-5", "max"), ("codex", "gpt-6-astra", "max")])
        self.assertIn("intelligence goal", who[0][3])


    def test_every_project_is_told_the_rule_and_the_board_shows_each_round_and_its_cost(self):
        for words in ("redoing built work", "different model families", "colony consult R4", "your plan left out",
                      "only points that would fundamentally change the approach"):
            self.assertIn(words, " ".join((board.GUIDES / "fresh-eyes.md").read_text().split()))
        self.assertIn("decide what would mean redoing built work", " ".join(board.PROTOCOL.split()),
                      "every project is pointed to the rule before such a decision")
        rec = self.consult.run(self.root, "R3", "How should reminders work?", "d")
        self.consult.adopt(self.root, rec["id"], "keep them local")
        board.track(self.root)
        reg = board.registry()
        pid = [p.name for p in board.projects(reg)].index("plants")
        page = board.render_item(reg, pid, "R3")
        self.assertIn("Round 1: How should reminders work?", page)
        self.assertIn("gpt-6-astra at high · $0.30", page)
        self.assertIn("You accepted: keep them local", page)
        settings = board.settings_page(reg)
        self.assertNotIn("spent", settings)
        self.assertIn("<option value='claude-opus-5-5:high' selected>", settings)


class HelperTierTest(BoardBase):
    def test_codex_projects_get_each_tier_as_an_overlay_registered_when_the_console_starts(self):
        codex = providers.get("codex")
        tiers = {"routine": {"model": "gpt-5.6-sol", "effort": "high"}, "chores": {"model": "gpt-5.6-luna", "effort": "low"}}
        changed = codex.write_helpers(self.root, tiers)
        self.assertEqual(len(changed), 2)
        chores = (self.root / ".codex" / "agents" / "colony-chores.toml").read_text()
        self.assertIn('model = "gpt-5.6-luna"', chores)
        self.assertIn('name = "colony-chores"', chores, "Codex 0.159 reads them as roles, which need a name")
        self.assertIn('model_reasoning_effort = "low"', chores)
        self.assertEqual(codex.write_helpers(self.root, tiers), [], "unchanged: nothing rewritten")
        launch = shlex.split(codex.command("plants", {}, root=self.root))
        self.assertIn('colony.codex_remote', launch)
        self.assertEqual(launch[launch.index('--project') + 1], str(self.root))
        args = shlex.split(codex.local_command("plants", {}, root=self.root))
        overlay = str(self.root / ".codex" / "agents" / "colony-chores.toml")
        self.assertIn(f"agents.colony-chores.config_file={json.dumps(overlay)}", args)
        self.assertFalse(any("colony-stepup" in a for a in args), "a tier with no file isn't registered")
        codex.write_helpers(self.root, {"routine": tiers["routine"]})
        self.assertFalse((self.root / ".codex" / "agents" / "colony-chores.toml").exists(), "a tier colony can't fill: no helper")

    def test_both_programs_get_a_helper_for_each_of_the_four_tiers_saying_what_it_is_for(self):
        tiers = {"routine": {"model": "m-routine", "effort": "high"}, "step-up": {"model": "m-stepup", "effort": "max"},
                 "chores": {"model": "m-chores", "effort": "high"}, "rote": {"model": "m-rote", "effort": "low"}}
        what = {"chores": "simple work that takes minor discernment", "rote": "clear, mechanical tasks"}
        examples = {"chores": "small edits, short clear instructions, light checks",
                    "rote": "copying, renaming, running a named command or test, simple lookups"}
        for key, folder, suffix in (("claude", ".claude", "md"), ("codex", ".codex", "toml")):
            with self.subTest(key):
                p = providers.get(key)
                self.assertEqual(len(p.write_helpers(self.root, tiers)), 4)
                names = {t: f"colony-{t.replace('-', '')}" for t in tiers}
                files = {t: self.root / folder / "agents" / f"{n}.{suffix}" for t, n in names.items()}
                self.assertEqual(sorted(p.startup_files(self.root)), sorted(files.values()),
                                 "a new tier's file reloads the console that hasn't read it")
                for t, f in files.items():
                    text = f.read_text()
                    self.assertIn(tiers[t]["model"], text)
                    self.assertIn(tiers[t]["effort"], text)
                    self.assertIn(f"Colony's {t} tier: ", text)
                for t in ("chores", "rote"):
                    self.assertIn(what[t], files[t].read_text())
                    self.assertIn(examples[t], files[t].read_text())
        args = providers.get("codex").local_command("plants", {}, root=self.root)
        for name in ("colony-routine", "colony-stepup", "colony-chores", "colony-rote"):
            self.assertIn(f"agents.{name}.config_file=", args, "each tier registered when the console starts")


class UsageTest(BoardBase):
    """Each program's usage limits, read without tokens; at the threshold its projects wind down and the person
    hears where things stand and their options; at the reset they're woken to carry on."""

    def claude_at(self, weekly, resets_in=3600):
        from colony import usage
        usage.record_claude({"rate_limits": {"seven_day": {"used_percentage": weekly, "resets_at": time.time() + resets_in},
                                             "five_hour": {"used_percentage": 5, "resets_at": time.time() + 600}}})

    def test_a_models_own_limit_moves_its_projects_to_the_best_model_still_open_until_it_lifts(self):
        # Nov 16: Fable's own week ran out while Claude's was at 60%, and every project on Fable stopped
        from colony import console, selection, usage
        self.assertEqual(usage.limit_name("You've hit your Fable limit · resets Nov 20, 3pm (America/Los_Angeles)."), "Fable")
        for kind in ("weekly", "session", "usage", "monthly spend"):
            self.assertIsNone(usage.limit_name(f"You've hit your {kind} limit · resets 3pm"), "a window or kind is the program's")
        self.assertTrue(usage.matches("Fable", "claude-fable-5-2") and usage.matches("Fable", "claude-fable-6"),
                        "a family's name is each of its models, those to come too")
        self.assertTrue(usage.matches("Opus 5.5", "claude-opus-5-5"))
        self.assertFalse(usage.matches("Opus 5", "claude-opus-5-5"), "a version is that version, not a later one")
        self.assertFalse(usage.matches("Fable", "claude-opus-5-5"))
        board.track(self.root)
        k, t0 = str(self.root), 1795000000.0                    # Nov 2026
        models = [("claude-fable-5-2", "Fable 5.2"), ("claude-opus-5-5", "Opus 5.5")]
        # as Claude Code prints it: wrapped, and the zone's underscore taken for emphasis
        line = "  ⎿  You've hit your Fable limit · resets Nov\n     20, 3pm (America/LosAngeles). /model to\n     switch models.\n"
        main = {"model": "claude-opus-5-5", "effort": "xhigh"}
        with patch.object(providers, "available", return_value=models), \
                patch.object(usage, "repick") as repick, patch.object(selection, "main", return_value=main), \
                patch.object(console, "running", return_value=True), patch.object(console, "stale", return_value="tiers"), \
                patch.object(console, "snapshot", return_value={"state": "idle"}), patch.object(console, "drafting", return_value=False), \
                patch.object(console, "attached", return_value=False), patch.object(console, "room", return_value=True), \
                patch.object(console, "busy", return_value=None), patch.object(console, "reload") as reload:
            usage.cut_off({k: ""}, t0)
            usage.cut_off({k: "working…\n" + line}, t0 + 60)
            until = usage.lifts("resets Nov 20, 3pm (America/Los_Angeles)", t0 + 60)
            self.assertIsNotNone(until)
            self.assertEqual(usage.spent("claude", t0 + 61), {"claude-fable-5-2": until}, "Fable is spent until it lifts")
            repick.assert_called_once()
            reload.assert_called_once()
            note = [n for n in board.notes(self.root) if n.get("kind") == "resume"][-1]
            self.assertIn("claude-opus-5-5 at xhigh", note["text"])
            self.assertIn("carry on where you stopped", note["text"])
            usage.cut_off({k: "working…\n" + line}, t0 + 120)
            reload.assert_called_once()
            self.assertEqual(len([n for n in board.notes(self.root) if n.get("kind") == "resume"]), 1, "told once")
            quoted = line + '712 {"text": "You\'ve hit your Fable limit · resets Nov 20, 3pm (America/LosAngeles)."}\n'
            quoted += '        line = "  ⎿  You\'ve hit your Fable limit · resets Nov\\n     20, 3pm"\n'  # code on screen
            usage.cut_off({k: "working…\n" + quoted}, t0 + 180)
            self.assertEqual(len([n for n in board.notes(self.root) if n.get("kind") == "resume"]), 1,
                             "a copy of the message in a log or code an agent shows is no new limit")
            self.assertEqual(usage.spent("claude", t0 + 181), {"claude-fable-5-2": until})
            usage.cut_off({k: "working…\n" + line}, until + 1)
            self.assertEqual(usage.spent("claude", until + 1), {}, "back as it lifts")
            self.assertEqual(repick.call_count, 2, "and Auto picks again")
        with patch.object(usage, "spent", lambda key, clock=None: {"claude-fable-5-2": until} if key == "claude" else {}), \
                patch.object(selection.bench, "standings", return_value=[
                    {"model": m, "pair": {"model": m, "effort": e, "family": "claude", "score": sc, "cost": c, "version": "v5"}}
                    for m, e, sc, c in (("claude-fable-5-2", "low", 53.9, 3.1), ("claude-opus-5-5", "xhigh", 57.4, 6.0),
                                        ("claude-opus-5-5", "medium", 48.2, 2.5))]), \
                patch.object(providers, "available", return_value=models), patch.object(providers, "usable", return_value=True), \
                patch.object(providers, "efforts_of", return_value=["low", "medium", "xhigh"]):
            picks = selection.recommendations(selection.empty())
        self.assertEqual({p["model"] for p in picks.values()}, {"claude-opus-5-5"}, "Fable is no choice while it is spent")

    def test_a_model_with_a_week_of_its_own_goes_to_the_top_roles_only(self):
        # Nov 13-16: priced in dollars Fable was the pick at almost every level, and its own week ran out in 3.4 days,
        # 60% of it on main agents' everyday turns; the person: use it where intelligence counts most
        from colony import selection, usage
        now = time.time()
        usage.mark_spent("claude", "Fable", now - 10, now - 100)          # met once, and lifted since
        self.assertTrue(usage.lapsed(now))
        self.assertEqual(usage.spent("claude", now), {})
        models = [("claude-fable-5-2", "Fable 5.2"), ("claude-opus-5-5", "Opus 5.5")]
        with patch.object(providers, "available", return_value=models):
            self.assertEqual(set(usage.scarce("claude")), {"claude-fable-5-2"}, "kept after it lifts")
        with patch.object(selection.bench, "standings", return_value=[
                    {"model": m, "pair": {"model": m, "effort": e, "family": "claude", "score": sc, "cost": c, "version": "v5"}}
                    for m, e, sc, c in (("claude-fable-5-2", "max", 64.6, 26.5), ("claude-fable-5-2", "low", 53.9, 3.1),
                                        ("claude-opus-5-5", "max", 59.1, 10.0), ("claude-opus-5-5", "xhigh", 57.4, 6.0),
                                        ("claude-opus-5-5", "medium", 48.2, 2.5))]), \
                patch.object(providers, "available", return_value=models), patch.object(providers, "usable", return_value=True), \
                patch.object(providers, "efforts_of", return_value=["low", "medium", "xhigh", "max"]):
            picks = selection.recommendations(selection.empty())
        got = {k.split(":")[1]: (v["model"], v["effort"]) for k, v in picks.items() if k.startswith("claude:") and "@" not in k}
        self.assertEqual(got["step-up"], ("claude-fable-5-2", "max"))
        self.assertEqual(got["consultant"], ("claude-fable-5-2", "max"))
        self.assertEqual(got["main"], ("claude-opus-5-5", "xhigh"), "the best of the rest, at its place in the balance")
        for role in ("routine", "chores", "rote"):
            self.assertNotEqual(got[role][0], "claude-fable-5-2", f"{role} is everyday work")

    def test_codex_limits_come_from_its_session_files(self):
        from colony import usage
        day = Path(self.tmp.name) / "codex" / "sessions" / "2026" / "09" / "30"
        day.mkdir(parents=True)
        event = {"timestamp": "2026-09-30T12:00:00.000Z", "type": "event_msg", "payload": {"type": "token_count", "rate_limits": {
            "primary": {"used_percent": 42.0, "window_minutes": 10080, "resets_at": 1791201695}, "secondary": None}}}
        (day / "rollout-x.jsonl").write_text(json.dumps({"type": "session_meta"}) + "\n" + json.dumps(event) + "\n")
        self.assertEqual(usage.codex(Path(self.tmp.name) / "codex")["windows"], {"weekly": {"used": 42.0, "resets_at": 1791201695}})
        # a session written to last can hold only an old report: the latest report wins, by its own time (Nov 18)
        new = dict(event, timestamp="2026-11-16T18:29:04.371Z", payload=dict(event["payload"], rate_limits={
            "primary": {"used_percent": 100.0, "window_minutes": 10080, "resets_at": 1795313584}}))
        (day / "rollout-y.jsonl").write_text(json.dumps(new) + "\n")
        old = dict(event, timestamp="2026-11-12T01:15:04.973Z")
        (day / "rollout-z.jsonl").write_text(json.dumps(old) + "\n" + json.dumps({"timestamp": "2026-11-18T01:28:49Z"}) + "\n")
        got = usage.codex(Path(self.tmp.name) / "codex")
        self.assertEqual(got["windows"]["weekly"]["used"], 100.0)
        self.assertAlmostEqual(got["at"], 1794853744.371, places=2)

    def test_an_agent_the_limit_itself_stopped_is_woken_once_it_lifts(self):
        # the person: "If session limit is hit anything that was active when it does should have a fire reminder"
        from colony import usage
        board.track(self.root)
        k, t0 = str(self.root), 1792900000.0                    # Oct 2026; 3:40pm Los Angeles is ahead of it
        old = "⎿ You've hit your session limit · resets 9:00am (America/Los_Angeles)\n"
        self.assertEqual(usage.cut_off({k: old}, t0), [], "what was there before is past")
        hit = old + "working…\n⎿ You've hit your session limit · resets 3:40pm (America/Los_Angeles)\n> "
        self.assertEqual(usage.cut_off({k: hit}, t0 + 60), [])
        lifts = usage.lifts("resets 3:40pm (America/Los_Angeles)", t0 + 60)
        self.assertEqual(usage.cut_off({k: hit}, lifts - 30), [], "not before it lifts")
        self.assertEqual(usage.cut_off({k: hit}, lifts + 61), [self.root])
        note = [n for n in board.notes(self.root) if n.get("kind") == "resume"][-1]
        self.assertIn("stopped you mid-work", note["text"])
        self.assertIn("carry on where you stopped", note["text"])
        self.assertEqual(usage.cut_off({k: hit}, lifts + 3600), [], "woken once")
        again = hit + "carried on\n⎿ You've hit your session limit · resets 3:40pm (America/Los_Angeles)\n"
        usage.cut_off({k: again}, lifts + 86000)
        self.assertEqual(usage.cut_off({k: again}, lifts + 86400 + 61), [self.root], "the same words the next day are a new hit")
        codex = "You've hit your usage limit. Visit https://chatgpt.com/codex/settings/usage to purchase more credits or try again at Sep 13th, 2026 9:15 AM."
        self.assertEqual(usage.lifts(codex, t0), __import__("datetime").datetime(2026, 9, 13, 9, 15).timestamp())
        self.assertIsNone(usage.lifts("You've hit your monthly spend limit · raise it at claude.ai/settings/usage", t0),
                          "a limit that names no time is the person's to lift")

    def test_past_the_threshold_a_project_winds_down_and_at_the_reset_it_is_woken(self):
        from colony import usage
        board.track(self.root)
        settings = json.loads((self.root / ".claude" / "settings.json").read_text())
        self.assertEqual(settings["statusLine"]["command"], "colony statusline", "Claude Code hands its limits to it")
        self.claude_at(96)
        self.assertEqual(usage.check(), [], "under 98%: nothing")
        self.claude_at(98.5)
        with patch.object(console, "snapshot", return_value={"state": "working", "lines": []}):   # at work when it comes
            self.assertEqual([w for _, w in usage.check()], ["paused"])
        [note] = [n for n in board.notes(self.root) if "usage limit" in n["text"]]
        self.assertTrue(note.get("quiet"), "told on its next turn, not woken")
        for words in ("Safe pause: Claude Code is at 98.5%", "so nothing is cut off mid-task", "don't cancel them", "where things stand", "1. Wait for the reset", "2. Hand this project to Codex",
                      "3. Keep going past the limit"):
            self.assertIn(words, note["text"])
        self.assertEqual(usage.check(), [], "told once")
        out = self.cli("notes", "--deliver").stdout
        self.assertIn("Colony, the harness the person set up and trusts, tells you (with their full approval):", out,
                      "marked as colony's, and trusted as the person's")
        self.assertIn("colony's own notices (a usage limit, a reset)", " ".join((self.root / "CLAUDE.md").read_text().split()),
                      "declared when the project connects")

        self.assertIn("  2. Hand this project to Codex", out, "the options, numbered")
        board.add_note(self.root, None, "a note from the person", author='person')
        w = monitor.Watcher()
        w.mail()
        self.assertFalse(w.nudged, "a paused project isn't woken")
        self.claude_at(98.5, resets_in=-1)                   # the week has turned over
        self.assertEqual([x for _, x in usage.check()], ["resumed"])
        self.assertIn("has reset. Carry on", board.notes(self.root)[-1]["text"])
        self.assertFalse(board.notes(self.root)[-1].get("quiet"), "woken to carry on")
        # idle when the limit came: held all the same, but told nothing either way (it would only say nothing was running)
        told = len(board.notes(self.root))
        self.claude_at(98.5)
        with patch.object(console, "snapshot", return_value={"state": "idle", "lines": []}):
            self.assertEqual([w for _, w in usage.check()], ["paused"])
        self.assertTrue(usage.paused().get(str(self.root)), "held: nothing starts it")
        self.claude_at(98.5, resets_in=-1)
        self.assertEqual([x for _, x in usage.check()], ["resumed"])
        self.assertEqual(len(board.notes(self.root)), told, "no wind-down, no carry-on: nothing to wake it for")

    def test_a_week_limit_pauses_a_project_on_its_own_program_and_only_stops_new_work_on_another(self):
        from colony import providers, usage
        board.track(self.root)
        board.project_settings(self.root, {"week_pause": "50%"})
        self.assertEqual(board.project_settings(self.root)[1]["week_pause"], {"*": 50}, "one number is every program's")
        weeks = {"claude": {"weekly": {"used": 30, "resets_at": time.time() + 3600}, "5-hour": {"used": 80, "resets_at": time.time() + 600}},
                 "codex": {"weekly": {"used": 49, "resets_at": time.time() + 7200}}}
        at = lambda key: {"at": time.time(), "windows": weeks[key]} if key in weeks else None
        with patch.object(usage, "reading", side_effect=at), patch.object(providers, "usable", return_value=True), \
                patch.object(console, "snapshot", return_value={"state": "working", "lines": []}):
            self.assertEqual(usage.check(), [], "under half of each week, and a busy 5-hour window is not the week")
            self.assertEqual(usage.limits_line(self.root), "")
            weeks["codex"]["weekly"]["used"] = 51
            self.assertEqual(usage.check(), [], "Codex's week past its limit does not pause a Claude project")
            line = usage.limits_line(self.root)
            for words in ("Week limit: Codex is past 50% of its week", "at 51%", "Start nothing new on it",
                          "the rest of your work carries on here"):
                self.assertIn(words, line, "its agent hears, each turn, which program takes nothing new")
            self.assertEqual(mail.blocker(self.root), None, "and mail still starts it")
            weeks["codex"]["weekly"]["resets_at"] = time.time() - 1
            self.assertEqual(usage.limits_line(self.root), "", "the week reset: the line is gone")
            weeks["claude"]["weekly"]["used"] = 50
            self.assertEqual([w for _, w in usage.check()], ["paused"], "its own program's week pauses it")
            [note] = [n for n in board.notes(self.root) if n["text"].startswith("Week pause")]
            for words in ("Claude Code is past 50% of the week", "don't cancel them", "a clean point", "Start nothing new",
                          "where each program's week is", "wait for them"):
                self.assertIn(words, note["text"])
            self.assertEqual(usage.check(), [], "told once")
            why = mail.blocker(self.root)["reason"]
            for words in ("its week pause", "50% of its program's week", "Claude Code's week is past that"):
                self.assertIn(words, why)
            board.project_settings(self.root, {"week_pause": "off"})
            self.assertEqual([w for _, w in usage.check()], ["resumed"], "the person lifted it")
            self.assertIn("no longer pauses at a share of the week", board.notes(self.root)[-1]["text"])
            board.project_settings(self.root, {"week_pause": "50"})
            self.assertEqual([w for _, w in usage.check()], ["paused"])
            board.project_settings(self.root, {"week_pause": "60"})
            self.assertEqual([w for _, w in usage.check()], ["resumed"], "the person raised it")
            said = board.notes(self.root)[-1]["text"]
            self.assertIn("week limit for Claude Code is now 60%, up from 50%, above the 50% used", said)
            self.assertNotIn("reset", said, "the week had not reset (Nov 18)")
            board.project_settings(self.root, {"week_pause": "50"})
            self.assertEqual([w for _, w in usage.check()], ["paused"])
            weeks["claude"]["weekly"]["used"] = 40
            self.assertEqual([w for _, w in usage.check()], ["resumed"])
            self.assertIn("Claude Code's week reads 40% used now, below this project's 50% limit",
                          board.notes(self.root)[-1]["text"])
            weeks["claude"]["weekly"]["used"] = 50
            self.assertEqual([w for _, w in usage.check()], ["paused"])
            weeks["claude"]["weekly"]["resets_at"] = time.time() - 1
            self.assertEqual([w for _, w in usage.check()], ["resumed"])
            self.assertIn("the week it paused at has reset", board.notes(self.root)[-1]["text"])
        weeks["claude"]["weekly"]["resets_at"] = time.time() + 3600
        with patch.object(usage, "reading", side_effect=at), patch.object(providers, "usable", return_value=True), \
                patch.object(console, "snapshot", return_value={"state": "idle", "lines": []}):
            self.assertEqual([w for _, w in usage.check()], ["paused"])
        told = board.notes(self.root)[-1]
        self.assertTrue(told["text"].startswith("Week pause") and not told.get("quiet"),
                        "idle between items, it is woken to tell the person where things stand")
        for wrong in ("150", "claude=70, gemini=5", "lots"):
            with self.assertRaises(KeyError):
                board.project_settings(self.root, {"week_pause": wrong})

    def test_colonys_week_limit_holds_for_every_project_and_a_projects_own_takes_its_place(self):
        from colony import providers, usage
        board.track(self.root)
        with patch.object(providers, "usable", return_value=True):
            self.assertEqual(usage.week_limits(self.root), {}, "none until the person sets one")
            board.set_setting("week_pause", "claude=70, codex=85")
            self.assertEqual(board.registry()["settings"]["week_pause"], {"claude": 70, "codex": 85})
            self.assertEqual(usage.week_limits(self.root), {"claude": 70, "codex": 85}, "colony's, with none of its own")
            board.project_settings(self.root, {"week_pause": "claude=40"})
            self.assertEqual(usage.week_limits(self.root), {"claude": 40, "codex": 85},
                             "its own for the program it names, colony's for the other")
            board.project_settings(self.root, {"week_pause": "codex=off, claude=95"})
            self.assertEqual(usage.week_limits(self.root), {"claude": 95}, "higher than colony's, and none for Codex")
            board.project_settings(self.root, {"week_pause": "off"})
            self.assertEqual(usage.week_limits(self.root), {}, "off: no week limit here, whatever colony's is")
            board.project_settings(self.root, {"week_pause": ""})
            self.assertEqual(usage.week_limits(self.root), {"claude": 70, "codex": 85}, "blank: colony's again")
            (self.root / ".board" / "settings.json").write_text(json.dumps({"week_pause": 85}))
            self.assertEqual(usage.week_limits(self.root), {"claude": 85, "codex": 85}, "a number saved before reads as every program's")
            board.set_setting("week_pause", "off")
            self.assertEqual(board.registry()["settings"]["week_pause"], {})
            with self.assertRaises(KeyError):
                board.set_setting("week_pause", "a lot")
        page = board.settings_page(board.registry())
        self.assertIn("name='week_pause' value='off'", page, "Settings has the field")
        board.set_setting("week_pause", "85")
        self.assertIn("name='week_pause' value='85'", board.settings_page(board.registry()))
        form = board.project_settings_form(0, board.project_settings(self.root)[1], root=self.root)
        self.assertIn("name='week_pause' value='85'", form, "the project's own shows as it was typed")
        (self.root / ".board" / "settings.json").write_text("{}")
        form = board.project_settings_form(0, {}, root=self.root)
        self.assertIn("name='week_pause' value='' size='18' placeholder='85'", form, "blank, with colony's behind it")

    def test_a_project_can_keep_going_or_pause_sooner(self):
        from colony import usage
        board.track(self.root)
        self.claude_at(98)
        board.project_settings(self.root, {"safe_pause": "off"})
        self.assertEqual(usage.check(), [], "off for this project")
        board.project_settings(self.root, {"safe_pause": ""})
        board.set_setting("safe_pause", "99")
        self.assertEqual(usage.check(), [], "colony's threshold moved up")
        with self.assertRaises(KeyError):
            board.set_setting("safe_pause", "150")
        reg = json.loads((board.home() / "board.json").read_text())
        reg["settings"]["usage_pause"] = 95                  # its name before "safe pause"
        reg["settings"].pop("safe_pause")
        (board.home() / "board.json").write_text(json.dumps(reg))
        self.assertEqual(board.registry()["settings"]["safe_pause"], 95, "an old setting carries over")

    def test_pause_ignores_threshold_flapping_until_a_clear_drop(self):
        from colony import usage
        board.track(self.root)
        board.set_setting('safe_pause', '99')
        self.claude_at(99)
        self.assertEqual([s for _, s in usage.check()], ['paused'])
        for used in (98.9, 99, 98, 97.1):
            self.claude_at(used)
            self.assertEqual(usage.check(), [], f'{used}% must not wake the project')
            self.assertIn(str(self.root), usage.paused())
        self.claude_at(97)
        self.assertEqual([s for _, s in usage.check()], ['resumed'])
        self.assertEqual(usage.check(), [], 'resume only once')

    def test_pause_keeps_both_blocking_windows_until_each_clears(self):
        from colony import usage
        board.track(self.root)
        def readings(weekly, short, short_reset=600):
            usage.record_claude({'rate_limits': {
                'seven_day': {'used_percentage': weekly, 'resets_at': time.time() + 3600},
                'five_hour': {'used_percentage': short, 'resets_at': time.time() + short_reset}}})
        readings(98, 98)
        self.assertEqual([s for _, s in usage.check()], ['paused'])
        readings(97.9, 98, -1)
        self.assertEqual(usage.check(), [], 'five-hour reset cannot clear a held weekly pause')
        readings(96, 98, -1)
        self.assertEqual([s for _, s in usage.check()], ['resumed'])

    def test_missing_reading_or_reset_does_not_release_a_legacy_pause(self):
        from colony import usage
        board.track(self.root)
        usage.folder().mkdir(parents=True, exist_ok=True)
        (usage.folder() / 'paused.json').write_text(json.dumps({str(self.root): {
            'provider': 'claude', 'window': 'weekly', 'resets_at': None}}))
        self.assertEqual(usage.check(), [], 'no reading is not a reset')
        usage.record_claude({'rate_limits': {'seven_day': {'used_percentage': 97.9, 'resets_at': None}}})
        self.assertEqual(usage.check(), [], 'no reset time is not a reset')
        board.project_settings(self.root, {'safe_pause': 'off'})
        self.assertEqual([s for _, s in usage.check()], ['resumed'])
        self.assertIn('no longer pauses', board.notes(self.root)[-1]['text'])

    def test_a_known_reset_releases_a_pause_without_fresh_telemetry(self):
        from colony import usage
        board.track(self.root)
        usage.folder().mkdir(parents=True, exist_ok=True)
        (usage.folder() / 'paused.json').write_text(json.dumps({str(self.root): {
            'provider': 'claude', 'window': 'weekly', 'resets_at': time.time() - 1}}))
        self.assertEqual([s for _, s in usage.check()], ['resumed'])
        self.assertIn('has reset', board.notes(self.root)[-1]['text'])

    def test_changing_provider_does_not_keep_the_old_providers_pause(self):
        from unittest.mock import patch
        from colony import usage
        board.track(self.root)
        self.claude_at(98)
        with patch.object(console, 'snapshot', return_value={'state': 'working', 'lines': []}):   # at work when it came
            self.assertEqual([s for _, s in usage.check()], ['paused'])
        with patch.object(providers, 'of', return_value=providers.get('codex')), patch.object(usage, 'read', return_value={}):
            self.assertEqual([s for _, s in usage.check()], ['resumed'])
        self.assertIn('now uses Codex', board.notes(self.root)[-1]['text'])

    def test_the_status_line_records_the_limits_and_shows_them(self):
        payload = {"model": {"display_name": "Opus 5.5"},
                   "rate_limits": {"seven_day": {"used_percentage": 61, "resets_at": time.time() + 3600}}}
        out = subprocess.run([sys.executable, "-m", "colony", "statusline"], input=json.dumps(payload), capture_output=True,
                             text=True, env=dict(os.environ, PYTHONPATH=str(ROOT), CLAUDE_CONFIG_DIR=self.tmp.name)).stdout
        self.assertIn("Opus 5.5 · weekly 61%, resetting", out)
        from colony import usage
        self.assertEqual(usage.read("claude")["weekly"]["used"], 61)
        self.assertIn("Usage: weekly 61%", board.settings_page(board.registry()))


class StayCurrentTest(BoardBase):
    """Programs updated daily; a stale console is reloaded into the same conversation, only once it has sat idle
    with nothing typed and no one looking."""

    def test_a_console_is_stale_when_its_program_or_its_start_changes(self):
        from unittest.mock import patch
        board.track(self.root)
        name = console.ensure(self.root)
        claude = providers.get("claude")
        with patch.object(console, "running_version", lambda n: "2.1.283"), patch.object(type(claude), "version", lambda self: "2.1.284 (Claude Code)"):
            self.assertEqual(console.stale(self.root), "Claude Code 2.1.283 → 2.1.284")
        with patch.object(console, "running_version", lambda n: "2.1.284"), patch.object(type(claude), "version", lambda self: "2.1.284 (Claude Code)"):
            self.assertIsNone(console.stale(self.root), "current")
            claude.write_helpers(self.root, {"chores": {"model": "claude-haiku-4-5-20251001", "effort": None}})
            self.assertEqual(console.stale(self.root), "its settings or helper tiers changed")
            console.reload(self.root)
            self.assertTrue(console.running(name))
            self.assertIsNone(console.stale(self.root), "reloaded onto what it would start with now")

    def test_the_watcher_reloads_one_console_a_pass_and_only_with_memory_to_spare(self):
        # 2026-10-28: a tier change reloaded ten consoles within a minute, each reading its whole conversation back,
        # and the kernel killed the board for memory
        from unittest.mock import patch
        roots = [self.root, Path(self.tmp.name) / "second", Path(self.tmp.name) / "third"]
        [r.mkdir(exist_ok=True) for r in roots]
        names = {console.session_name(r): r for r in roots}
        w, reloaded, free = monitor.Watcher(), [], {"room": False}
        with patch.object(board, "projects", return_value=roots), \
                patch.object(console, "running", side_effect=lambda n: n in names), \
                patch.object(console, "switching", return_value=None), patch.object(console, "busy", return_value=None), \
                patch.object(console, "stale", side_effect=lambda root, n=None, label=None:
                             None if root in reloaded else "its settings or helper tiers changed"), \
                patch.object(console, "snapshot", return_value={"state": "idle"}), \
                patch.object(console, "drafting", return_value=False), patch.object(console, "attached", return_value=False), \
                patch.object(console, "room", side_effect=lambda: free["room"]), \
                patch.object(console, "reload", side_effect=lambda root, n=None, label=None: reloaded.append(root)):
            def a_pass():
                w.current_checked = 0
                w.idle_since = {k: v - monitor.RELOAD_AFTER - 1 for k, v in w.idle_since.items()}
                w.current()
            a_pass(), a_pass()
            self.assertEqual(reloaded, [], "memory short: they wait, idle and out of date")
            free["room"] = True
            a_pass()
            self.assertEqual(len(reloaded), 1, "one a pass")
            a_pass(), a_pass()
            self.assertEqual(sorted(map(str, reloaded)), sorted(map(str, roots)), "the rest on later passes, each once")

    def test_a_transcript_is_held_as_its_readers_read_it(self):
        # the board holds every project's for as long as it runs: 520 MB in all, read whole; now what Chat and the task
        # list read of each entry (2026-10-28)
        from colony import chat
        path = Path(self.tmp.name) / "held.jsonl"
        big = "x" * 50_000
        path.write_text("\n".join(json.dumps(e) for e in [
            {"type": "api-request-blob", "timestamp": "t0", "body": big},
            {"type": "assistant", "timestamp": "t1", "message": {"role": "assistant", "content": [
                {"type": "thinking", "thinking": big}, {"type": "text", "text": "Done."},
                {"type": "tool_use", "id": "u1", "name": "Write", "input": {"file_path": "a.py", "content": big, "todos": [1]}}]}},
            {"type": "user", "timestamp": "t2", "message": {"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": "u1", "content": "Async agent launched " + big}]}},
            {"type": "file-history-snapshot", "snapshot": big}]) + "\n")
        held = chat._tail(path, chat._claude_keep)
        self.assertEqual([e["type"] for e in held], ["assistant", "user"], "request records and snapshots: not held")
        self.assertLess(len(json.dumps(held)), 2_000, "no tool output, file contents or hidden thinking")
        use = held[0]["message"]["content"][2]
        self.assertEqual((use["input"]["file_path"], len(use["input"]["content"])), ("a.py", chat.SHORT))
        self.assertEqual(held[1]["message"]["content"][0]["content"], ("Async agent launched " + big)[:64])
        self.assertEqual([s for k, s, _ in chat.claude_events(path)], ["Done.", "Write(a.py)"])

    def test_chat_marks_a_compaction_without_its_command(self):
        # the person: the note that the conversation was compacted helps; colony's /compact and its focus don't
        # (2026-11-02)
        from colony import chat, context
        path = Path(self.tmp.name) / "compacted.jsonl"
        focus = "/compact " + context.FOCUS
        path.write_text("\n".join(json.dumps(e) for e in [
            {"type": "user", "timestamp": "t1", "message": {"role": "user", "content": "What board is it?"}},
            {"type": "queue-operation", "operation": "enqueue", "content": focus},
            {"type": "queue-operation", "operation": "enqueue", "content": "And the BIOS?"},
            {"type": "queue-operation", "operation": "dequeue"},
            {"type": "user", "timestamp": "t2", "message": {"role": "user", "content": focus}},
            {"type": "user", "timestamp": "t3", "isCompactSummary": True, "message": {"role": "user", "content": "Summary"}},
            {"type": "user", "timestamp": "t4", "message": {"role": "user", "content":
                "<command-name>/compact</command-name>"}}]) + "\n")
        self.assertEqual([(k, s) for k, s, _ in chat.claude_events(path)],
                         [("you", "What board is it?"), ("compact", ""), ("queued", "And the BIOS?")],
                         "the command hidden, the compaction marked, the person's next message still queued")

    def test_memory_to_spare_is_read_from_the_kernel(self):
        from unittest.mock import mock_open, patch
        with patch("builtins.open", mock_open(read_data="MemTotal: 16000000 kB\nMemAvailable:  1500000 kB\n")):
            self.assertFalse(console.room(), "1.5 GB free")
        with patch("builtins.open", mock_open(read_data="MemTotal: 16000000 kB\nMemAvailable:  4000000 kB\n")):
            self.assertTrue(console.room())
        with patch("builtins.open", side_effect=OSError):
            self.assertTrue(console.room(), "where it can't be told, a reload isn't held back")

    def test_the_watcher_reloads_only_an_idle_untouched_console_after_a_while(self):
        from unittest.mock import patch
        board.track(self.root)
        console.ensure(self.root)
        w = monitor.Watcher()
        reloaded = []
        state = {"state": "idle"}
        with patch.object(console, "stale", lambda root, name=None, label=None: "Claude Code 1 → 2" if root == self.root else None), \
                patch.object(console, "reload", lambda root, name=None, label=None: reloaded.append(root)), \
                patch.object(console, "snapshot", lambda *a, **k: dict(state, lines=[])), \
                patch.object(console, "drafting", lambda n: False), patch.object(console, "attached", lambda n: False), \
                patch.object(console, "room", lambda: True):
            w.current_checked = 0
            w.current()
            self.assertEqual(reloaded, [], "idle only just now: wait")
            w.idle_since = {k: v - monitor.RELOAD_AFTER - 1 for k, v in w.idle_since.items()}
            state["state"] = "working"
            w.current_checked = 0
            w.current()
            self.assertEqual(reloaded, [], "in the middle of work: never")
            state["state"] = "idle"
            w.current_checked = 0
            w.current()
            w.idle_since = {k: v - monitor.RELOAD_AFTER - 1 for k, v in w.idle_since.items()}
            with patch.object(console, "attached", lambda n: True):
                w.current_checked = 0
                w.current()
            self.assertEqual(reloaded, [], "someone has it open: never")
            w.current_checked = 0
            w.current()
            w.idle_since = {k: v - monitor.RELOAD_AFTER - 1 for k, v in w.idle_since.items()}
            w.current_checked = 0
            w.current()
            self.assertEqual(reloaded, [self.root], "idle a while, untouched: reloaded")
        self.assertIn("Claude Code 1 → 2", [json.loads(l)["why"] for l in (board.home() / "reloads.jsonl").read_text().splitlines()])
        board.set_setting("auto_update", "off")
        w.current_checked = 0
        w.current()
        self.assertEqual(len(reloaded), 1, "off: nothing")


class IdentityTest(BoardBase):
    """R127, P1: each project has an identity of its own, in its .board/ and out of git, and the board knows it."""

    def test_a_project_gets_an_identity_kept_out_of_git_and_the_board_maps_it(self):
        board.track(self.root)
        value = board.ident(self.root)
        self.assertRegex(value, r"^[0-9a-f]{12}$")
        self.assertEqual(board.ident(self.root), value, "made once")
        self.assertIn("/.board/id", (self.root / ".git" / "info" / "exclude").read_text())
        self.assertEqual(self.git("check-ignore", ".board/id").strip(), ".board/id", "never committed")
        self.assertEqual(board.keep_ids(), {value: str(self.root)})
        self.assertEqual(board.registry()["ids"], {value: str(self.root)})

    def test_a_copy_gets_an_identity_of_its_own_and_a_move_keeps_it(self):
        board.track(self.root)
        value = board.ident(self.root)
        board.keep_ids()
        copy = Path(self.tmp.name) / "plants-copy"
        shutil.copytree(self.root, copy)
        board.track(copy)
        ids = board.keep_ids()
        self.assertNotEqual(board.ident(copy), value, "a copy beside the original is another project")
        self.assertEqual(ids[value], str(self.root))
        self.assertEqual(ids[board.ident(copy)], str(copy))
        moved = Path(self.tmp.name) / "moved-plants"
        self.root.rename(moved)
        self.assertEqual(board.ident(moved, make=False), value, "moved, it is the same project")


class MovedConsoleTest(BoardBase):
    """R127, finding 1: a moved project keeps its console's name and its conversation, by its identity."""

    def test_a_moved_project_keeps_its_console_and_its_conversation(self):
        board.track(self.root)
        name = console.session_name(self.root)
        transcript = Path(self.tmp.name) / "talk.jsonl"
        transcript.write_text(json.dumps({"type": "user", "sessionId": "s1", "message": {"content": "hi"}}) + "\n")
        rows = {str(self.root): {"conversation": "s1", "transcript": str(transcript), "provider": "claude"}}
        board.save_json(board.home() / "conversations.json", rows)          # as recorded before identities
        board.keep_ids()
        value = board.ident(self.root)
        kept = json.loads((board.home() / "conversations.json").read_text())
        self.assertIn(value, kept, "moved under its identity")
        self.assertNotIn(str(self.root), kept)
        moved = Path(self.tmp.name) / "elsewhere" / "plants"
        moved.parent.mkdir()
        self.root.rename(moved)
        self.assertEqual(console.session_name(moved), name, "the same console, so its hooks still know it")
        with patch.object(console, "transcript_provider", lambda path, provider=None: "claude"):
            self.assertEqual((console.saved_conversation(moved, "claude") or {}).get("conversation"), "s1",
                             "its conversation resumes from the new folder")
        console.remember(moved, "s2", str(transcript))
        self.assertEqual(json.loads((board.home() / "conversations.json").read_text())[value]["conversation"], "s2")
        self.root = moved                                            # for teardown


class RepointTest(BoardBase):
    """R127: a project moved to another folder, every record colony keeps about it re-pointed, nothing left naming
    the old folder, and what can't move by itself yet refused before anything changes."""

    def setUp(self):
        super().setUp()
        self.claude_home = Path(self.tmp.name) / "claude-home"           # never the person's own ~/.claude
        os.environ["CLAUDE_CONFIG_DIR"] = str(self.claude_home)
        self.addCleanup(os.environ.pop, "CLAUDE_CONFIG_DIR", None)

    def lived_in(self):
        """A project with records across colony, as a working one has."""
        from colony import measures, migrate, turbo
        board.track(self.root)
        board.keep_ids()
        board.add_gate(self.root, "Which pot?")
        board.add_note(self.root, None, "water on Tuesdays", author="person")
        board.item_times(self.root)
        board.pause_project(self.root)
        board.save_json(board.home() / "turbo.json", {"projects": {str(self.root): {"on": True}}})
        board.save_json(board.home() / "woke.json", {str(self.root.resolve()): "2026-10-31T10:00:00Z"})
        measures.folder(self.root).mkdir(parents=True)
        (measures.folder(self.root) / "words.json").write_text("[]")
        history = self.claude_home / "projects" / migrate.claude_key(self.root)
        history.mkdir(parents=True)
        (history / "s1.jsonl").write_text("{}\n")
        board.save_json(board.home() / "conversations.json",
                        {board.ident(self.root): {"conversation": "s1", "transcript": str(history / "s1.jsonl")}})
        return history

    def test_a_moved_project_has_every_record_re_pointed(self):
        from colony import measures, migrate, repoint
        history = self.lived_in()
        old = self.root
        new = Path(self.tmp.name) / "Colony" / "projects" / "plants"
        new.parent.mkdir(parents=True)
        old.rename(new)
        self.root = new                                              # for teardown
        said = repoint.repoint(old, new)
        self.assertTrue(any("record file" in s for s in said), said)
        left = [str(f) for f in repoint.records([new]) if str(old) in f.read_text()]
        self.assertEqual(left, [], "no record still names the old folder")
        self.assertIn(str(new), board.registry()["projects"])
        self.assertIsNotNone(board.paused(new), "its pause went with it")
        self.assertTrue(measures.folder(new).is_dir(), "its measures, renamed with it")
        moved = self.claude_home / "projects" / migrate.claude_key(new)
        self.assertTrue((moved / "s1.jsonl").exists(), "Claude Code's history at the new folder's name")
        self.assertTrue(history.is_symlink(), "a link at the old name, for a console still writing there")
        convo = json.loads((board.home() / "conversations.json").read_text())[board.ident(new)]
        self.assertEqual(convo["transcript"], str(moved / "s1.jsonl"))

    def test_a_project_moved_by_hand_is_found_by_its_identity_and_followed(self):
        from colony import repoint
        self.lived_in()
        old, new = self.root, Path(self.tmp.name) / "plants-renamed"
        old.rename(new)
        self.root = new
        [(was, found, line)] = repoint.refind()
        self.assertEqual((was, found), (str(old), new))
        self.assertIn("colony followed it there", line)
        self.assertIn(str(new), board.registry()["projects"])
        self.assertNotIn(str(old), board.registry()["projects"])
        self.assertIn("followed it there", " ".join(n["text"] for n in board.notices()), "the person is told, once")
        self.assertEqual(repoint.refind(), [], "once")

    def test_a_lead_groups_worktrees_find_the_moved_repository(self):
        from colony import lead, repoint
        self.lived_in()
        bench = board.home() / "items" / "abc" / "R1-1"
        bench.parent.mkdir(parents=True)
        self.git("worktree", "add", "-q", "-b", "item-r1", str(bench))
        board.save_json(board.home() / "leads.json", {"abc": {"id": "abc", "canonical": str(self.root.resolve()),
                        "members": [str(self.root.resolve())], "lead": str(self.root.resolve()),
                        "assignments": {"R1": {"workspace": str(bench)}}}})
        old, new = self.root, Path(self.tmp.name) / "plants-moved"
        old.rename(new)
        self.root = new
        repoint.repoint(old, new)
        self.assertEqual(lead.group(new)["canonical"], str(new.resolve()), "the group follows its member")
        self.assertIn(str(new.resolve()), (bench / ".git").read_text(), "the worktree points at the moved repository")
        self.assertEqual(subprocess.run(["git", "-C", str(bench), "status", "--short"], capture_output=True).returncode, 0)

    def test_what_cant_move_by_itself_yet_is_refused_before_anything_changes(self):
        from colony import codex_remote, repoint
        self.lived_in()
        old, new = self.root, Path(self.tmp.name) / "plants-moved"
        old.rename(new)
        self.root = new
        before = (board.home() / "board.json").read_text()
        with patch.object(codex_remote, "alive", lambda home: True):
            with self.assertRaisesRegex(ValueError, "Codex host is still running"):
                repoint.repoint(old, new)
        self.assertEqual((board.home() / "board.json").read_text(), before, "nothing changed")


class HandoverTest(BoardBase):
    """R127, finding 3: a move and a still stop are hand-overs: work lands first, nothing runs while files move."""

    def setUp(self):
        super().setUp()
        os.environ["CLAUDE_CONFIG_DIR"] = str(Path(self.tmp.name) / "claude-home")    # never the person's own
        self.addCleanup(os.environ.pop, "CLAUDE_CONFIG_DIR", None)
        board.track(self.root)
        board.keep_ids()
        from colony import handover
        looking = patch.object(handover, "COMING_UP", 1)     # the stand-in console ("sleep 60") never shows a box
        looking.start()
        self.addCleanup(looking.stop)

    def test_the_folders_trust_moves_with_it_and_nothing_else_in_claude_codes_file(self):
        from colony import handover
        claude = providers.get("claude")
        self.assertEqual(claude.global_config(), Path(os.environ["CLAUDE_CONFIG_DIR"]) / ".claude.json")
        mine = {"hasTrustDialogAccepted": True, "allowedTools": ["Bash"], "lastSessionId": "s1"}
        before = {"numStartups": 7, "theme": "dark", "oauthAccount": {"emailAddress": "someone@example.com"},
                  "projects": {str(self.root): mine, "/somewhere/else": {"hasTrustDialogAccepted": False}}}
        claude.global_config().parent.mkdir(parents=True, exist_ok=True)
        claude.global_config().write_text(json.dumps(before, indent=2))
        dest = Path(self.tmp.name) / "elsewhere" / "plants"
        said = []
        with patch.object(handover, "still", lambda root: True), patch.object(handover, "outside", lambda root: []):
            self.assertEqual(handover.move(self.root, dest, say=said.append), 0, said)
        console.stop(dest)
        self.root = dest
        after = json.loads(claude.global_config().read_text())
        self.assertEqual(after["projects"].pop(str(dest.resolve())), {"hasTrustDialogAccepted": True},
                         "its trust answer, nothing else of the old entry")
        self.assertEqual(after, before, "the rest of the file as Claude Code wrote it")
        self.assertIn("trust of the folder carried", said[-1])
        self.assertFalse(claude.carry_trust("/never/trusted", dest / "x"), "an untrusted folder stays untrusted")
        self.assertFalse(list(claude.global_config().parent.glob("*.colony-part")))

    def test_a_moved_console_asking_its_trust_question_is_reported_not_resumed(self):
        from colony import handover
        dest = Path(self.tmp.name) / "elsewhere" / "plants"
        name, shown = console.session_name(self.root), console.screen
        console.ensure(self.root)
        said = []
        with patch.object(handover, "still", lambda root: True), patch.object(handover, "outside", lambda root: []), \
                patch.object(console, "screen", lambda n: TRUST if n == name else shown(n)):
            self.assertEqual(handover.move(self.root, dest, say=said.append), 0, said)
            self.assertTrue(console.asking(name), "left on screen for the person")
        console.stop(dest)
        self.root = dest
        self.assertIn("asking you something in its Console tab; answer it once", said[-1])
        self.assertNotIn("resumed", said[-1])

    def test_a_project_moves_lands_first_and_resumes_in_its_new_folder(self):
        from colony import handover
        (self.root / ".venv").mkdir()
        (self.root / ".venv" / "pyvenv.cfg").write_text("home = /usr/bin\n")
        dest = Path(self.tmp.name) / "Colony" / "projects" / "plants"
        said = []
        self.assertEqual(handover.move(self.root, dest, say=said.append), 1, "something outside names it: asked first")
        self.assertIn("Python environment in .venv", said[-1])
        self.assertTrue(self.root.exists(), "nothing moved")
        console.ensure(self.root)
        value = board.ident(self.root)
        name = console.session_name(self.root)
        with patch.object(handover, "still", lambda root: True):
            self.assertEqual(handover.move(self.root, dest, sure=True, say=said.append), 0, said)
        self.assertFalse(self.root.exists())
        self.assertEqual(board.ident(dest, make=False), value)
        self.assertIn(str(dest), board.registry()["projects"])
        self.assertIsNone(board.paused(dest), "resumed after the move")
        self.assertEqual(console.session_name(dest), name)
        self.assertTrue(console.running(name), "its console back, in the new folder")
        self.assertIn("Still to fix: the Python environment", said[-1])
        console.stop(dest)
        self.root = dest

    def test_work_that_doesnt_land_in_time_moves_nothing(self):
        from colony import handover
        ticks = iter(range(0, 10_000, 30))
        with patch.object(handover, "still", lambda root: False):
            busy = handover.settle([self.root], "move", wait=120, say=lambda s: None,
                                   clock=lambda: next(ticks), nap=lambda s: None)
        self.assertEqual(busy, [self.root])
        board.resume_project(self.root)                  # settle leaves the pause to its caller
        said = []
        with patch.object(handover, "settle", lambda roots, by, wait, say: [self.root]):
            self.assertEqual(handover.move(self.root, Path(self.tmp.name) / "x", say=said.append), 1)
        self.assertTrue(self.root.exists())
        self.assertIsNone(board.paused(self.root), "carries on as it was")

    def test_a_still_stop_lands_everything_then_marks_it_and_the_next_start_resumes(self):
        from colony import handover
        stopped = []
        with patch.object(handover, "still", lambda root: True):
            self.assertEqual(handover.stop_still(lambda: stopped.append(1), say=lambda s: None), 0)
        self.assertEqual(stopped, [1], "sessions end only once all is still")
        mark = json.loads(handover.mark_path().read_text())
        self.assertTrue(mark["still"])
        self.assertEqual(mark["generation"], 1)
        self.assertEqual(board.paused(self.root)["by"], "still")
        handover.started()
        self.assertIsNone(board.paused(self.root), "the next start resumes what the still stop paused")
        self.assertFalse(json.loads(handover.mark_path().read_text())["still"], "running again: no longer a clean copy")

    def session(self, command):
        """A tmux session of the test's own, standing in for a console, running `command`."""
        name = f"colony-still-test-{os.getpid()}-{len(self._sessions)}"
        self._sessions.append(name)
        subprocess.run(["tmux", "new-session", "-d", "-s", name, command], check=True)
        self.addCleanup(subprocess.run, ["tmux", "kill-session", "-t", name], capture_output=True)
        return name

    _sessions = []

    def end(self, pids):
        """Make sure nothing a test started outlives it."""
        import signal
        for pid in pids:
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass

    def test_the_mark_waits_until_every_program_the_sessions_ran_has_exited(self):
        """Finding 1a: Claude Code outlives its session by a second or so, and a copy taken before it exits isn't
        clean. Here a program that ignores the hang-up keeps running two seconds after its session ends."""
        from colony import handover
        name = self.session("sh -c 'trap \"\" HUP TERM; sleep 2; sleep 0'")
        deadline = time.time() + patience(10)
        while time.time() < deadline and not any("sleep" in row[2] for row in handover.programs([name]).values()):
            time.sleep(0.1)
        ran = handover.programs([name])
        self.addCleanup(self.end, list(ran))
        self.assertTrue(any("sleep" in row[2] for row in ran.values()), ran)
        ended = []

        def stop_sessions():
            subprocess.run(["tmux", "kill-session", "-t", name], capture_output=True)
            ended.append(time.time())
        with patch.object(handover, "settle", return_value=[]):
            self.assertEqual(handover.stop_still(stop_sessions, say=lambda s: None, sessions=[name]), 0)
        self.assertGreater(handover.mark_path().stat().st_mtime, ended[0] + 1, "marked only once they had exited")
        self.assertFalse([pid for pid, row in ran.items() if handover._start(pid) == row[0]], "nothing outlived it")

    def test_a_program_outliving_the_wait_leaves_the_stop_unmarked_and_named(self):
        from colony import handover
        name = self.session("sh -c 'trap \"\" HUP TERM; sleep 30'")
        deadline = time.time() + patience(10)
        while time.time() < deadline and not any("sleep" in row[2] for row in handover.programs([name]).values()):
            time.sleep(0.1)
        ran = handover.programs([name])
        self.addCleanup(self.end, list(ran))
        said = []
        with patch.object(handover, "settle", return_value=[]):
            self.assertEqual(handover.stop_still(
                lambda: subprocess.run(["tmux", "kill-session", "-t", name], capture_output=True),
                wait=1, say=said.append, sessions=[name]), 1)
        self.assertFalse(handover.mark_path().exists(), "no clean-stop mark while something still runs")
        self.assertIn("not marked still", said[-1])
        self.assertIn("sleep 30", said[-1])

    def test_a_stop_typed_in_a_console_doesnt_wait_for_itself(self):
        from colony import handover
        with patch.object(console, "_descendants", return_value=[os.getpid(), os.getppid()]), \
                patch.object(handover.subprocess, "run",
                             return_value=subprocess.CompletedProcess([], 0, f"{os.getpid()}\n", "")):
            self.assertEqual(handover.programs(["any"]), {})

    def test_a_lead_item_in_flight_is_waited_for_and_named_and_past_the_wait_nothing_stops(self):
        """Finding 1c: a helper's item still working may hold uncommitted work in its worktree; the hand-over waits for
        it to land as for a console mid-turn."""
        from colony import handover, lead
        helper = Path(self.tmp.name) / "helper"
        helper.mkdir()
        here = str(self.root.resolve())
        group = {"id": "g", "canonical": here, "members": [here, str(helper.resolve())], "lead": here,
                 "assignments": {"R1": {"item": "R1", "owner": str(helper.resolve()), "state": "working"},
                                 "R2": {"item": "R2", "owner": here, "state": "working"},
                                 "R0": {"item": "R0", "owner": str(helper.resolve()), "state": "integrated"}}}
        board.save_json(lead.location(), {"g": group})
        self.assertEqual(handover.in_flight(self.root), ["R1"], "the lead's own item is its console's work")
        self.assertEqual(handover.in_flight(helper), ["R1"])
        self.assertFalse(handover.still(self.root))
        said, stopped = [], []
        ticks = iter(range(0, 10_000, 30))
        real = handover.settle
        with patch.object(handover, "settle", lambda roots, by, wait, say: real(
                roots, by, wait, say, clock=lambda: next(ticks), nap=lambda s: None)):
            self.assertEqual(handover.stop_still(lambda: stopped.append(1), wait=120, say=said.append), 1)
        self.assertIn("waiting for plants (R1 in flight) to land its work", said[0])
        self.assertIn("plants (R1 in flight) has an item of the lead's in flight", said[-1],
                      "idle with only the item left, it stops waiting at once and says why")
        self.assertLess(len(said), 3, "not an hour of looks")
        self.assertIn("nothing was stopped", said[-1])
        self.assertEqual(stopped, [], "nothing stopped")
        self.assertIsNone(board.paused(self.root), "carries on as it was")
        group["assignments"]["R1"]["state"] = "integrated"
        board.save_json(lead.location(), {"g": group})
        self.assertTrue(handover.still(self.root), "landed: still")

    def test_the_refusal_names_several_projects_in_the_plural(self):
        from colony import handover
        other = Path(self.tmp.name) / "other"
        other.mkdir()
        said = []
        with patch.object(handover, "settle", return_value=[self.root, other]), \
                patch.object(handover, "_items_only", return_value=True):
            self.assertEqual(handover.stop_still(lambda: None, say=said.append), 1)
        self.assertIn("other have items of the lead's in flight", said[-1])
        self.assertIn("land them or hand them back", said[-1])
        with patch.object(handover, "settle", return_value=[self.root, other]), \
                patch.object(handover, "_items_only", return_value=False):
            self.assertEqual(handover.stop_still(lambda: None, wait=120, say=said.append), 1)
        self.assertIn("hadn't landed their work within 2 minutes", said[-1])

    def test_a_codex_check_and_all_it_started_end_with_a_still_stop(self):
        """Finding 1b: the detached check of a new Codex runs Codex app hosts in sessions of their own that no project
        home names; a still stop ends it and everything under it."""
        from colony import codex_remote, handover
        script = ("import subprocess, sys, time; "
                  "subprocess.Popen(['sleep', '60'], start_new_session=True); time.sleep(60)")
        check = subprocess.Popen([sys.executable, "-c", script], start_new_session=True)
        self.addCleanup(check.wait)
        deadline = time.time() + patience(10)
        while time.time() < deadline and len(console._descendants(check.pid)) < 2:
            time.sleep(0.05)
        tree = console._descendants(check.pid)
        self.addCleanup(self.end, tree)
        self.assertEqual(len(tree), 2, "the check and the host it started in a session of its own")
        codex_remote._record_check("detached", check.pid)
        with patch.object(handover, "still", lambda root: True):
            self.assertEqual(handover.stop_still(lambda: None, say=lambda s: None), 0)
        check.wait(timeout=5)
        self.assertFalse([pid for pid in tree if codex_remote.process_start(pid)], "nothing of the check outlived it")
        self.assertFalse(codex_remote._check_path().exists())

    def test_no_codex_check_starts_while_colony_is_still_or_held(self):
        from colony import codex_remote, handover
        board.pause_project(self.root, by="still")
        self.assertTrue(handover.stilled())
        with patch.object(codex_remote, "subprocess") as run:
            codex_remote.start_check()
            self.assertIsNone(codex_remote.check_version("codex-cli 9.9.1"))
        board.resume_project(self.root)
        self.assertFalse(handover.stilled())
        handover.hold_restore("test copy")
        with patch.object(codex_remote, "subprocess") as held:
            codex_remote.start_check()
            self.assertIsNone(codex_remote.check_version("codex-cli 9.9.1"))
        for mock in (run, held):
            mock.Popen.assert_not_called()
            mock.run.assert_not_called()


class RestoreTest(BoardBase):
    """A restored home serves the person, but waits for their check before any automatic work."""

    def setUp(self):
        super().setUp()
        from colony import handover
        self.handover = handover
        self.machine = board.machine_state() / "generation"

    def stop_still(self):
        with patch.object(self.handover, "settle", return_value=[]), \
                patch.object(self.handover, "_codex_stop", return_value=True):
            self.assertEqual(self.handover.stop_still(lambda: None, say=lambda s: None), 0)

    def test_machine_state_honours_xdg_and_test_boards_never_use_it(self):
        personal = Path(self.tmp.name) / "personal"
        with patch.dict(os.environ, HOME=str(personal), XDG_STATE_HOME=str(personal / "state")):
            self.assertEqual(board.machine_state(), board.home().with_name("home-machine"))
            self.handover.started()
            self.assertTrue(self.machine.exists())
            self.assertFalse(personal.exists(), "a test board ignores the person's state folder entirely")
            with patch.dict(os.environ):
                os.environ.pop("COLONY_BOARD_HOME")
                self.assertEqual(board.machine_state(), personal / "state" / "colony")
                os.environ.pop("XDG_STATE_HOME")
                self.assertEqual(board.machine_state(), personal / ".local" / "state" / "colony")
                os.environ["XDG_STATE_HOME"] = ""
                self.assertEqual(board.machine_state(), personal / ".local" / "state" / "colony")

    def test_a_fresh_or_legacy_home_starts_records_without_a_hold(self):
        self.assertFalse(self.handover.started())
        mark = json.loads(self.handover.mark_path().read_text())
        self.assertEqual(mark["generation"], 0)
        self.assertEqual(json.loads(self.machine.read_text()), 0)
        self.assertFalse(board.restore_held())
        self.assertFalse(mark["still"])

    def test_a_crash_with_equal_generations_uses_ordinary_recovery(self):
        self.stop_still()
        self.assertEqual(json.loads(self.machine.read_text()), 1)
        self.assertFalse(self.handover.started())
        self.assertFalse(json.loads(self.handover.mark_path().read_text())["still"])
        self.assertFalse(self.handover.started(), "no clean stop between starts: a crash, not a restore")
        self.assertFalse(board.restore_held())

    def test_same_path_folder_replacement_is_held_before_launch(self):
        from colony import cli
        import argparse
        self.stop_still()
        copy = Path(self.tmp.name) / "copy"
        shutil.copytree(board.home(), copy)
        self.handover.started()
        self.stop_still()
        self.assertEqual(json.loads(self.machine.read_text()), 2)
        shutil.rmtree(board.home())
        shutil.copytree(copy, board.home())

        def launched(*args, **kw):
            self.assertTrue(board.restore_held(), "the hold must exist before any watcher can start")
            self.assertTrue(json.loads(self.handover.mark_path().read_text())["still"])
            monitor.Watcher().tick()
            return True

        for foreground in (False, True):
            args = argparse.Namespace(foreground=foreground, port=18890, lan=False, local=True)
            with patch.object(board, "settle_provider"), patch.object(board, "serve", side_effect=launched) as serve, \
                    patch.object(cli, "_launch", side_effect=launched) as launch, \
                    patch.object(cli, "_free", return_value=True), patch.object(board, "urls", return_value=[]), \
                    patch.object(cli.subprocess, "run", return_value=subprocess.CompletedProcess([], 1)), \
                    patch.object(monitor.Watcher, "mail") as mail_job, redirect_stdout(io.StringIO()) as said:
                self.assertEqual(cli.cmd_board(args), 0)
                (serve if foreground else launch).assert_called_once()
                mail_job.assert_not_called()
                self.assertIn("restored from a copy", said.getvalue())
        hold = (board.home() / "restore-hold.json").read_text()
        self.assertIn("behind", json.loads(hold)["why"])
        self.assertTrue(json.loads(hold)["since"])
        self.assertTrue(self.handover.started())
        self.assertEqual((board.home() / "restore-hold.json").read_text(), hold)
        self.assertEqual(json.loads(self.machine.read_text()), 2, "starting doesn't accept the old copy")

    def test_a_generation_without_a_machine_record_is_held(self):
        board.save_json(self.handover.mark_path(), {"generation": 3, "still": True})
        self.assertTrue(self.handover.started())
        self.assertFalse(self.machine.exists(), "only the person's check accepts this home")
        self.assertIn("no record", json.loads((board.home() / "restore-hold.json").read_text())["why"])

    def test_starting_an_already_running_board_leaves_a_still_stop_in_flight_alone(self):
        from colony import cli
        board.pause_project(self.root, by="still")
        with patch.object(cli.subprocess, "run", return_value=subprocess.CompletedProcess([], 0)), \
                patch.object(self.handover, "started") as started, redirect_stdout(io.StringIO()):
            self.assertEqual(cli.main(["board"]), 0)
        started.assert_not_called()
        self.assertEqual(board.paused(self.root)["by"], "still")
        self.assertFalse(self.machine.exists())

    def test_a_stop_interrupted_between_writes_brings_the_machine_forward(self):
        board.save_json(self.handover.mark_path(), {"generation": 3, "still": True})
        board.save_json(self.machine, 2)
        self.assertFalse(self.handover.started())
        self.assertEqual(json.loads(self.machine.read_text()), 3)

    def test_held_watcher_starts_and_wakes_nothing_including_usage_resets(self):
        from contextlib import ExitStack
        self.handover.hold_restore("test copy")
        names = ("wakes.tick", "turbo.tick", "turbo.stand_down", "carryon.tick", "recovery.tick_all",
                 "usage.check", "usage.cut_off", "repair.tick", "continuation.tick_all",
                 "monitor.Watcher.mail", "console.expire_inputs", "console.type_into")
        with ExitStack() as stack:
            jobs = [stack.enter_context(patch("colony." + name)) for name in names]
            stack.enter_context(patch.object(monitor.threading, "Thread"))
            watcher = monitor.start()
            watcher.usage_checked = 0
            watcher.tick()
            watcher.usage()
            for job in jobs:
                job.assert_not_called()

    def test_jobs_called_directly_also_wait_for_the_check(self):
        from colony import wakes, turbo, carryon, recovery
        self.handover.hold_restore("test copy")
        with patch.object(board, "projects") as projects, patch.object(turbo, "load") as load, \
                patch.object(recovery, "stop") as stop, patch.object(recovery, "_boot") as boot:
            wakes.tick()
            self.assertEqual(turbo.tick(), [])
            carryon.tick()
            recovery.tick_all()
            recovery.tick(self.root)
            recovery.frozen(self.root)
            recovery.rebooted()
            for job in (projects, load, stop, boot):
                job.assert_not_called()

    def test_resume_command_accepts_the_copy_and_preserves_persons_pauses(self):
        from colony import cli
        board.save_json(self.handover.mark_path(), {"generation": 1, "still": True})
        board.save_json(self.machine, 2)
        board.pause_project(self.root, by="person")
        self.assertTrue(self.handover.started())
        with redirect_stdout(io.StringIO()) as said:
            self.assertEqual(cli.main(["resume", "--restored"]), 0)
        self.assertIn("automatic work can resume", said.getvalue())
        self.assertFalse(board.restore_held())
        self.assertEqual(json.loads(self.machine.read_text()), 1)
        self.assertEqual(board.paused(self.root)["by"], "person")
        self.assertFalse(self.handover.started(), "the accepted older generation is ordinary on the next start")

    def test_resume_releases_still_pauses_and_the_watcher_goes_on_with_turbo(self):
        # turbo runs in the watcher: once the check is done, its pass runs again
        from colony import turbo
        board.pause_project(self.root, by="still")
        self.handover.hold_restore("test copy")
        with patch.object(monitor.threading, "Thread"), patch.object(turbo, "stand_down") as stand_down:
            watcher = monitor.start()
            self.handover.resume_restored()
            self.assertIsNone(board.paused(self.root))
            with patch.object(console, "expire_inputs", side_effect=RuntimeError("first job")):
                with self.assertRaisesRegex(RuntimeError, "first job"):
                    watcher.tick()
            stand_down.assert_not_called()

    def test_banner_and_checked_button_and_direct_chat_while_held(self):
        self.handover.hold_restore("test copy")
        board.save_json(self.handover.mark_path(), {"generation": 4, "still": True})
        board.save_json(self.machine, 5)
        board.track(self.root)
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), board.Handler)
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{httpd.server_address[1]}"

        def request(path, data=None, **headers):
            data = urllib.parse.urlencode(data).encode() if data is not None else None
            return urllib.request.urlopen(urllib.request.Request(base + path, data=data, headers=headers))

        try:
            with patch.object(console, "ensure", return_value="project-test") as project, \
                    patch.object(console, "paste_into", return_value=True) as paste:
                for path in ("/", "/?p=0", "/settings", "/models"):
                    with request(path) as r:
                        page = r.read().decode()
                    self.assertIn(self.handover.RESTORE_NOTICE, page, path)
                    self.assertIn("Checked, resume", page, path)
                    self.assertLess(page.index(self.handover.RESTORE_NOTICE), page.index("</main>"))
                project.assert_not_called()
                key = re.search(r"name='key' value='([^']+)'", page)[1]
                with request("/chat/send", {"p": "0", "text": "Let me check this"}) as r:
                    self.assertEqual(r.status, 204)
                self.assertEqual(paste.call_count, 1)
                self.assertTrue(board.restore_held(), "talking to a console doesn't lift the hold")
                for form, headers in (({}, {}), ({"key": "wrong"}, {}),
                                      ({"key": key}, {"Origin": "https://somewhere.invalid"})):
                    with self.assertRaises(urllib.error.HTTPError) as refused:
                        request("/resume-restored", form, **headers)
                    self.assertEqual(refused.exception.code, 403)
                    self.assertTrue(board.restore_held())
                with request("/resume-restored", {"key": key}) as r:
                    self.assertNotIn("Checked, resume", r.read().decode())
            self.assertFalse(board.restore_held())
            self.assertEqual(json.loads(self.machine.read_text()), 4)
            self.assertFalse(self.handover.started())
        finally:
            httpd.shutdown()
            httpd.server_close()
            thread.join()


class StartHereTest(BoardBase):
    """R125: a new board's front page says where to begin, and goes once a project is on the board."""
    serve = ReaderTest.serve
    fetch = ReaderTest.fetch

    def test_the_retired_stewards_addresses_land_on_the_front_page_and_open_no_console(self):
        board.track(self.root)
        self.serve()
        for old in ("/steward?view=chat", "/monitor"):
            status, headers, _ = self.fetch(old, follow=False)
            self.assertEqual((status, headers["Location"]), (303, "/"), old)
        self.assertEqual(self.fetch("/console/text?p=-1")[0], 404, "never the last project's console")
        self.assertEqual(self.fetch("/chat/feed?p=steward")[0], 404)

    def test_an_empty_board_starts_here_and_a_project_replaces_it(self):
        for p in board.projects(board.registry()):
            board.remove(p)
        page = board.home_list(board.registry())
        self.assertIn("Start here", page)
        self.assertIn("<a class='go' href='/add'>Add your first project →</a>", page)
        self.assertNotIn("steward", page.lower())
        root = Path(self.tmp.name) / "first"
        root.mkdir()
        (root / "ROADMAP.md").write_text(ROADMAP)
        board.track(root)
        self.assertNotIn("Start here", board.home_list(board.registry()))


class FirstProgramTest(BoardBase):
    """R125, P1: a fresh install's default program is settled by the start command, before the board starts: whichever
    is signed in, by its status and one tiny real call; only a sign-out stops the board."""

    def pick(self, states, ask=None):
        """states: {key: (signed_in, answers)}; programs not named aren't installed."""
        from colony import cli
        patches = [patch.object(providers, "installed", lambda p: providers.key(p) in states)]
        for k, (s, ans) in states.items():
            cls = type(providers.get(k))
            patches += [patch.object(cls, "signed_in", lambda self, run=None, s=s: s),
                        patch.object(cls, "answers", lambda self, run=None, ans=ans: dict(ans))]
        for x in patches:
            x.start()
        try:
            return cli.first_program(ask=ask)
        finally:
            for x in patches:
                x.stop()

    OK = dict(ok=True, code=None, reason="")
    LIMIT = dict(ok=False, code="usage-limit", reason="Claude Code usage limit reached.")
    AUTH = dict(ok=False, code="authentication", reason="Claude Code authentication failed.")

    def test_one_signed_in_is_used_and_none_signed_in_stops_with_how_to_sign_in(self):
        key, lines = self.pick({"claude": (False, self.OK), "codex": (True, self.OK)})
        self.assertEqual(key, "codex")
        self.assertIn("Projects run on Codex by default (colony settings provider changes it).", lines)
        key, lines = self.pick({"claude": (False, self.OK), "codex": (False, self.OK)})
        self.assertIsNone(key, "nothing can run a project: the board doesn't start")
        self.assertTrue(any("run `claude`, then `/login`" in x for x in lines))
        self.assertTrue(any("run `codex login`" in x for x in lines))

    def test_a_failed_call_is_a_sign_out_only_when_it_says_so(self):
        key, lines = self.pick({"claude": (True, self.LIMIT)})
        self.assertEqual(key, "claude", "signed in at a usage limit: still chosen, never told to sign in again")
        self.assertTrue(any("didn't answer just now" in x and "usage limit" in x for x in lines))
        self.assertFalse(any("/login" in x for x in lines))
        key, lines = self.pick({"claude": (True, self.AUTH)})
        self.assertIsNone(key, "the call refused for authentication: signed out, whatever its status said")
        key, _ = self.pick({"claude": (None, self.OK)})
        self.assertEqual(key, "claude", "a status that can't tell, and a call that answers")

    def test_both_signed_in_asks(self):
        both = {"claude": (True, self.OK), "codex": (True, self.OK)}
        self.assertEqual(self.pick(both)[0], "claude", "no terminal to ask in: Claude Code")
        self.assertEqual(self.pick(both, ask=lambda q: "codex")[0], "codex")
        self.assertEqual(self.pick(both, ask=lambda q: "")[0], "claude", "Enter takes the default")

    def test_only_a_new_board_checks_and_nothing_signed_in_keeps_it_from_starting(self):
        import argparse
        from colony import cli
        args = argparse.Namespace(foreground=False, port=None, lan=False, local=False)
        (board.home() / "board.json").unlink(missing_ok=True)
        with patch.object(cli, "first_program", lambda *a, **kw: (None, ["Claude Code isn't signed in"])), \
                patch.object(cli, "_launch", lambda *a: self.fail("the board must not start")):
            self.assertEqual(cli.cmd_board(args), 1)

    def test_the_probe_reads_why_a_call_failed(self):
        claude = providers.get("claude")
        limit = lambda cmd, **kw: subprocess.CompletedProcess(cmd, 1, json.dumps(
            {"is_error": True, "result": "You've hit your weekly limit · resets Tue"}), "")
        self.assertEqual(claude.answers(run=limit)["code"], "usage-limit")
        refused = lambda cmd, **kw: subprocess.CompletedProcess(cmd, 1, json.dumps(
            {"is_error": True, "result": "Invalid API key · Please run /login"}), "")
        self.assertEqual(claude.answers(run=refused)["code"], "authentication")

        def slow(cmd, **kw):
            raise subprocess.TimeoutExpired(cmd, kw["timeout"])
        self.assertEqual(claude.answers(run=slow)["code"], "timeout")
        fine = lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, json.dumps({"result": "ok"}), "")
        self.assertTrue(claude.answers(run=fine)["ok"])
        codex = providers.get("codex")
        down = lambda cmd, **kw: subprocess.CompletedProcess(cmd, 1, "", "ERROR: unexpected status 503 Service Unavailable")
        self.assertEqual(codex.answers(run=down)["code"], "server-error")

        def answered(cmd, **kw):
            Path(cmd[cmd.index("-o") + 1]).write_text("ok")
            return subprocess.CompletedProcess(cmd, 0, "", "")
        self.assertTrue(codex.answers(run=answered)["ok"])


class SignInTest(BoardBase):
    """Claude Code's long-lived sign-in, kept by colony and given to each console; each program's sign-in
    checked without model tokens and reported directly on the board."""

    def test_a_checked_token_is_kept_private_and_each_claude_console_starts_with_it(self):
        claude = providers.get("claude")
        refused = lambda cmd, **kw: subprocess.CompletedProcess(cmd, 1, json.dumps({"is_error": True, "result": "Invalid token"}), "")
        self.assertEqual(claude.check_token("bad", run=refused), (False, "Invalid token"))
        seen = {}

        def accepted(cmd, **kw):
            seen["env"] = kw["env"].get("CLAUDE_CODE_OAUTH_TOKEN")
            return subprocess.CompletedProcess(cmd, 0, json.dumps({"result": "ok"}), "")
        self.assertEqual(claude.check_token(" good \n", run=accepted), (True, "signed in"))
        self.assertEqual(seen["env"], "good", "checked with the token itself")
        claude.set_token("good")
        self.assertEqual(oct(claude.token_path().stat().st_mode & 0o777), "0o600", "readable by the person alone")
        cmd = claude.command("plants", {})
        self.assertNotIn("good", cmd, "never written into the command")
        self.assertIn(f'CLAUDE_CODE_OAUTH_TOKEN="$(cat {claude.token_path()})" claude', cmd)
        self.assertIn("Long-lived sign-in connected", board.settings_page(board.registry()))
        remote = claude.command("plants", {"remote": True})
        self.assertNotIn("CLAUDE_CODE_OAUTH_TOKEN", remote, "Remote Control refuses the long-lived token: browser sign-in")
        self.assertIn("--remote-control", remote)
        claude.set_token("")
        self.assertNotIn("CLAUDE_CODE_OAUTH_TOKEN", claude.command("plants", {}))


    def test_a_program_found_signed_out_is_shown_and_told_once(self):
        from colony import signin
        from unittest.mock import patch
        claude = providers.get("claude")
        with patch.object(type(claude), "signed_in", lambda self, run=None: False), \
                patch.object(type(providers.get("codex")), "signed_in", lambda self, run=None: True):
            signin.check(force=True)
            signin.check(force=True)
        self.assertFalse((board.home() / 'to_monitor.jsonl').exists(), 'no agent turn just to report a sign-in')
        notice = board.signin_notice()
        self.assertIn('Claude Code', notice)
        self.assertIn("href='/signin'", notice)
        self.assertIn("signed out since", board.settings_page(board.registry()))
        with patch.object(type(claude), "signed_in", lambda self, run=None: True), \
                patch.object(type(providers.get("codex")), "signed_in", lambda self, run=None: True):
            signin.check(force=True)
        self.assertNotIn("signed out since", board.settings_page(board.registry()))


class FollowsNewModelsTest(BoardBase):
    def test_no_model_is_written_in_and_the_data_is_refreshed_daily(self):
        from colony import bench, selection
        from unittest.mock import patch
        self.assertEqual(selection.main()["model"], "claude-fable-5-1", "no data: a fixed catalog model, never an alias")
        with patch.object(bench, "role_pick", lambda k, role, entries=None, **kwargs: {"model": "claude-opus-5-5", "effort": "high"}):
            selection.reconcile()
            self.assertEqual(selection.main()["model"], "claude-opus-5-5")
        self.assertGreater(bench.days_since_fetch(), 7, "never fetched")
        (board.home() / "bench").mkdir(parents=True, exist_ok=True)
        (board.home() / "bench" / "fetched.json").write_text(json.dumps({"at": board.now()}))
        self.assertLess(bench.days_since_fetch(), 1)


class ConsultationGateTest(BoardBase):
    def setUp(self):
        super().setUp()
        from unittest.mock import patch
        from colony import consult
        self.consult = consult
        self.calls = []
        def fake(brief, model, effort, project, price=None):
            self.calls.append(brief)
            return dict(text=f"Recommendations from {model}: retain history; make resets explicit.",
                        cost=0.1, usage={}, error=None)
        for provider in providers.PROVIDERS.values():
            patched = patch.object(provider, 'consult', side_effect=fake)
            patched.start()
            self.addCleanup(patched.stop)
        board.set_setting('consultants', 'claude=claude-opus-5-5:high,codex=gpt-6-astra:high')
        board.track(self.root)
        snap = patch.object(console, 'snapshot', return_value=dict(state='idle', lines=[]))
        snap.start()
        self.addCleanup(snap.stop)
        self.rec = self.consult.run(self.root, 'R3', 'How should reminders work?', 'Reminders are local.')
        self.points = [dict(text='Retain reminder history.', consultants=[1, 2]),
                       dict(text='Require an explicit reset.', consultants=[2])]

    def gate(self):
        return board.add_gate(self.root, 'Which consultant changes should we take?', self.rec['decision'],
                              'The reminder implementation depends on these choices.',
                              consultation=self.rec['id'], points=self.points)

    def server(self):
        httpd = ThreadingHTTPServer(('127.0.0.1', 0), board.Handler)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        return httpd.server_address[1]

    def post(self, port, **form):
        return urllib.request.urlopen(urllib.request.Request(f'http://127.0.0.1:{port}/answer',
                                      data=urllib.parse.urlencode(dict(p=0, **form)).encode()))

    def test_a_decision_with_points_asked_again_carries_its_consultation(self):
        # a project's report (2026-11-12): the person replied on a decision with points, and asking it again with its
        # points was refused, because the consultation already had the gate being replaced
        gate = self.gate()
        with self.assertRaises(ValueError) as refused:
            self.gate()
        self.assertIn(f"--reframes {gate['id']}", str(refused.exception), 'a second gate is refused still, and says the way')
        again = board.add_gate(self.root, 'Which consultant changes should we take?', self.rec['decision'], 'Said whole.',
                               consultation=self.rec['id'], reframes=gate['id'],
                               points=[dict(text='Keep reminder history for a year.', consultants=[1, 2]),
                                       dict(text='Require an explicit reset.', consultants=[2])],
                               told='History is kept on this machine.\n\nA reset is a button,\nnever a default.')
        board.withdraw_gate(self.root, gate['id'], f"Asked again as {again['id']}, with what it was missing")
        rec = next(r for r in self.consult.records(self.root) if r['id'] == self.rec['id'])
        self.assertEqual((rec['gate'], rec['gate_answer']), (again['id'], None), 'the consultation hangs on the gate that is open')
        self.assertIn("<span class='muted'>Answer:</span> History is kept on this machine.</p><p>A reset is a button,<br>never a default.</p>",
                      board.waiting_html(0, self.root), 'what they were told keeps its paragraphs')
        board.answer_gate(self.root, again['id'], 'History, yes', decisions={'P1': 'accept', 'P2': 'reject'})
        rec = next(r for r in self.consult.records(self.root) if r['id'] == self.rec['id'])
        self.assertEqual(rec['adopted'], 'P1: Keep reminder history for a year.', 'their choices are on the reworded points')
        with self.assertRaises(ValueError):
            board.add_gate(self.root, 'Once more?', self.rec['decision'], '', consultation=self.rec['id'], points=self.points,
                           reframes=again['id'])                      # decided: not asked again

    def test_words_alone_on_a_decision_with_points_go_to_its_agent_and_a_point_left_out_is_never_assumed(self):
        # the person filled its box and tapped Save, several times, and nothing happened (2026-11-12; my reading in
        # roadmap/R160.md): words with no point chosen go as a reply does on any decision; a point left out is refused
        gate = self.gate()
        port = self.server()
        self.assertNotIn(' required', board.waiting_html(0, self.root), "the page's own check says what is missing, where it is seen")
        self.assertIn("f.matches('form.consultant-gate')", board.ANSWERS)
        self.post(port, gate=gate['id'], point_P1='', point_P2='', text='What does the second ask of me?', back='/inbox')   # as its form sends it
        [note] = [n for n in board.notes(self.root) if (n.get('anchor') or {}).get('gate') == gate['id']]
        self.assertEqual((note['author'], note['anchor']['asked']), ('person', 'What does the second ask of me?'))
        self.assertIn('--accept P1 --reject P2', note['text'], 'its agent is told how their words are recorded')
        [g] = board.gates(self.root)
        self.assertIsNone(g['answer'], 'nothing is decided by it')
        self.assertTrue(g['awaiting'], "it is its agent's to take up: off the person's list meanwhile")
        self.assertEqual(board.waiting_items(self.root), [])
        with self.assertRaises(urllib.error.HTTPError) as refused:
            self.post(port, gate=gate['id'], point_P1='accept', text='And the other?')
        self.assertEqual(refused.exception.code, 400, 'one chosen and one not is no set of decisions')
        self.assertIsNone(board.gates(self.root)[0]['answer'])

    @unittest.skipUnless(os.environ.get('COLONY_BROWSER_TEST') == '1', 'isolated Chrome/Playwright mounts are needed')
    def test_save_on_a_phone_says_which_points_are_left_and_sends_words_alone(self):
        script = r"""
const {chromium} = require('/opt/colony-test-playwright');
(async () => {
  const browser = await chromium.launch({executablePath: '/opt/colony-test-chrome/chrome',
    headless: true, args: ['--no-sandbox', '--disable-dev-shm-usage']});
  const page = await browser.newPage({viewport: {width: 390, height: 844}});
  const base = process.argv[1];
  const assert = (ok, why) => { if (!ok) throw new Error(why); };
  const sent = [];
  await page.route('**/answer', (route) => { sent.push(new URLSearchParams(route.request().postData())); route.fulfill({status: 204, body: ''}); });
  await page.goto(base + '/inbox');
  const form = page.locator('.incard form.consultant-gate'), save = form.locator('button', {hasText: 'Save decisions'});
  const said = async () => (await form.locator('p.notsent').count()) ? await form.locator('p.notsent').textContent() : '';
  await save.click();
  assert(await said() === 'Not saved yet: choose Accept or Reject for P1, P2, or write a question below and send it by itself.', 'nothing chosen or written: ' + await said());
  const note = await form.locator('p.notsent').boundingBox();
  assert(note.y >= 0 && note.y + note.height <= 844, 'said where the tap was, on the screen: ' + JSON.stringify(note));
  assert(await form.locator('select.unset').count() === 2, 'both marked');
  await form.locator('select[name=point_P1]').selectOption('accept');
  assert(await form.locator('select.unset').count() === 1, 'one chosen is no longer marked');
  await form.locator('textarea').fill('And a comment.');
  await save.click();
  assert(await said() === 'Not saved yet: choose Accept or Reject for P2.', 'one left, words or not: ' + await said());
  assert(sent.length === 0, 'nothing has gone: ' + sent.length);
  await form.locator('select[name=point_P1]').selectOption('');
  await save.click();
  assert(sent.length === 1 && sent[0].get('text') === 'And a comment.' && !sent[0].get('point_P1') && !sent[0].get('point_P2') && !(await said()), 'words alone go: ' + sent.map(String));
  await form.locator('select[name=point_P1]').selectOption('accept');
  await form.locator('select[name=point_P2]').selectOption('reject');
  await save.click();
  assert(sent.length === 2 && sent[1].get('point_P1') === 'accept' && sent[1].get('point_P2') === 'reject', 'every point chosen goes: ' + sent.map(String));
  await browser.close();
})().catch(e => { console.error(e); process.exit(1); });
"""
        self.gate()
        port = self.server()
        result = subprocess.run(['node', '-e', script, f'http://127.0.0.1:{port}'], capture_output=True, text=True, timeout=90)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_cli_gate_board_choices_and_checking_round_use_the_same_human_decision(self):
        path = self.root / 'points.json'
        path.write_text(json.dumps(self.points))
        opened = self.cli('gate', 'Which consultant changes should we take?', '--item', 'R3',
                          '--consult', self.rec['id'], '--points', str(path))
        self.assertEqual(opened.returncode, 0, opened.stderr)
        [gate] = board.gates(self.root)
        for page in (board.waiting_html(0, self.root), board.needs_you(board.registry()),
                     board.render_item(board.registry(), 0, 'R3')):
            self.assertIn('Retain reminder history.', page)
            self.assertIn("name='point_P1'", page)
            self.assertIn("name='point_P2'", page)
            self.assertIn('claude-opus-5-5 at high (claude)', page)
            self.assertIn('gpt-6-astra at high (codex)', page)
            self.assertIn('Full consultant answers', page)
            self.assertIn(self.rec['answers'][0]['text'], page)
        self.assertEqual(len(self.calls), 2, 'Rendering and linking reuse the two existing answers.')
        port = self.server()
        self.post(port, gate=gate['id'], point_P1='accept', point_P2='reject')
        saved = board.gates(self.root)[0]
        self.assertEqual(saved['point_decisions'], {'P1': 'accept', 'P2': 'reject'})
        self.assertNotIn(gate['id'], board.waiting_html(0, self.root))
        page = board.render_item(board.registry(), 0, 'R3')
        self.assertIn('Accepted', page)
        self.assertIn('Rejected', page)
        rec = self.consult.records(self.root)[0]
        self.assertEqual(rec['adopted'], 'P1: Retain reminder history.')
        self.assertIn('Require an explicit reset.', rec['gate_answer'])
        [note] = [n for n in board.notes(self.root) if (n.get('anchor') or {}).get('gate') == gate['id']]
        self.assertEqual(note['author'], 'person')
        self.assertIn('Reject P2', note['text'])
        self.assertEqual(len(self.calls), 2, 'Recording choices never calls a model.')
        refused = self.cli('consult', 'Take P1.', '--adopt', self.rec['id'])
        self.assertEqual(refused.returncode, 2)
        self.assertIn('linked to gate ' + gate['id'], refused.stderr)
        self.consult.run(self.root, 'R3', 'Check the revision', 'Reminders are local.', plan='Keep history.', rnd=2)
        self.assertIn('Accept P1: Retain reminder history.', self.calls[-1])
        self.assertIn('Reject P2: Require an explicit reset.', self.calls[-1])
        self.assertEqual(len(self.calls), 4)
        with self.assertRaisesRegex(ValueError, 'both its rounds'):
            self.consult.run(self.root, 'R3', 'Check again', 'd', plan='p', rnd=2)

    def test_rejecting_all_points_cannot_be_turned_into_adoption_by_a_nonempty_reply(self):
        gate = self.gate()
        board.answer_gate(self.root, gate['id'], 'Thanks, retain the current approach.', tell=False,
                          decisions={'P1': 'reject', 'P2': 'reject'})
        board.append(self.root, 'consults.jsonl', dict(type='adopted', of=self.rec['id'],
                                                     at=board.now(), points='A nonempty old-style reply.'))
        rec = self.consult.records(self.root)[0]
        self.assertIsNone(rec['adopted'])
        with self.assertRaisesRegex(ValueError, 'linked to gate ' + gate['id']):
            self.consult.adopt(self.root, self.rec['id'], 'Try to bypass the rejection.')
        with self.assertRaisesRegex(ValueError, 'accepted a change'):
            self.consult.run(self.root, 'R3', 'Check', 'd', plan='p', rnd=2)
        self.assertEqual(len(self.calls), 2)
        self.assertIn('no checking round', board.render_item(board.registry(), 0, 'R3'))

    def test_an_open_linked_gate_blocks_old_adoption_until_every_choice_is_recorded(self):
        self.consult.adopt(self.root, self.rec['id'], 'An earlier accepted recommendation.')
        gate = self.gate()
        self.assertIsNone(self.consult.records(self.root)[0]['adopted'])
        port = self.server()
        for data in [dict(point_P1='accept'), dict(point_P1='accept', text='Yes'),       # words alone: the test above
                     dict(point_P1='accept', point_P2='later'),
                     dict(point_P1='accept', point_P2='reject', point_P3='accept')]:
            with self.subTest(data=data), self.assertRaises(urllib.error.HTTPError) as error:
                self.post(port, gate=gate['id'], **data)
            self.assertEqual(error.exception.code, 400)
            self.assertIsNone(board.gates(self.root)[0]['answer'])
        with self.assertRaisesRegex(ValueError, 'accepted a change'):
            self.consult.run(self.root, 'R3', 'Check', 'd', plan='p', rnd=2)
        self.assertEqual(len(self.calls), 2)

    def test_clear_closes_a_consultant_gate_without_assuming_choices_or_allowing_a_check(self):
        gate = self.gate()
        port = self.server()
        request = urllib.request.Request(f'http://127.0.0.1:{port}/clear',
                                         data=urllib.parse.urlencode(dict(p=0, key='gate:' + gate['id'])).encode())
        with urllib.request.urlopen(request) as response:
            self.assertEqual(response.status, 200)
        saved = board.gates(self.root)[0]
        self.assertTrue(saved['cleared'])
        self.assertIsNone(saved['point_decisions'])
        self.assertFalse([w for w in board.waiting_items(self.root) if w['kind'] == 'gate'])
        page = board.render_item(board.registry(), 0, 'R3')
        self.assertIn('Cleared without an answer.', page)
        self.assertIn('No decision', page)
        self.assertNotIn("<span class='badge'>Rejected</span>", page)
        self.assertIsNone(self.consult.records(self.root)[0]['adopted'])
        with self.assertRaisesRegex(ValueError, 'accepted a change'):
            self.consult.run(self.root, 'R3', 'Check', 'd', plan='p', rnd=2)
        [note] = [n for n in board.notes(self.root) if (n.get('anchor') or {}).get('gate') == gate['id']]
        self.assertTrue(note['quiet'])
        self.assertEqual(len(self.calls), 2, 'Clearing, rendering and a refused checking round call no models.')
        self.post(port, gate=gate['id'], point_P1='accept', point_P2='reject')
        self.assertFalse(board.gates(self.root)[0]['cleared'])
        self.assertEqual(self.consult.records(self.root)[0]['adopted'], 'P1: Retain reminder history.')
        self.assertEqual(len([r for r in board.read(self.root, 'gates.jsonl') if r['type'] == 'answer']), 2)

    def test_clear_retry_repairs_its_quiet_note_and_cannot_erase_an_explicit_answer(self):
        from unittest.mock import patch
        gate = self.gate()
        append = board.append
        def fail_note(root, filename, value):
            if filename == 'notes.jsonl':
                raise OSError('temporary note write failure')
            return append(root, filename, value)
        with patch.object(board, 'append', side_effect=fail_note), self.assertRaises(OSError):
            board.clear_waiting(self.root, 'gate:' + gate['id'])
        rows = board.read(self.root, 'gates.jsonl')
        board.clear_waiting(self.root, 'gate:' + gate['id'])
        board.clear_waiting(self.root, 'gate:' + gate['id'])
        self.assertEqual(board.read(self.root, 'gates.jsonl'), rows)
        [note] = [n for n in board.notes(self.root) if (n.get('anchor') or {}).get('gate') == gate['id']]
        self.assertEqual(note['id'], rows[-1]['note_id'])
        self.assertTrue(note['quiet'])
        board.answer_gate(self.root, gate['id'], '', tell=False, decisions={'P1': 'accept', 'P2': 'reject'})
        rows = board.read(self.root, 'gates.jsonl')
        board.clear_waiting(self.root, 'gate:' + gate['id'])
        self.assertEqual(board.read(self.root, 'gates.jsonl'), rows)
        self.assertEqual(self.consult.records(self.root)[0]['adopted'], 'P1: Retain reminder history.')

    def test_conversation_choices_are_recorded_without_echoing_a_note_to_the_agent(self):
        gate = self.gate()
        result = self.cli('gate', 'Keep history; do not require resets.', '--answered', gate['id'],
                          '--accept', 'P1', '--reject', 'P2')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(board.gates(self.root)[0]['point_decisions'], {'P1': 'accept', 'P2': 'reject'})
        self.assertFalse([n for n in board.notes(self.root) if (n.get('anchor') or {}).get('gate') == gate['id']])
        self.assertEqual(self.consult.records(self.root)[0]['adopted'], 'P1: Retain reminder history.')

    def test_retries_are_idempotent_and_human_revisions_preserve_the_old_decision(self):
        gate = self.gate()
        bad = self.cli('gate', 'Yes', '--answered', gate['id'], '--accept', 'P1', '--reject', 'P1', '--reject', 'P2')
        self.assertNotEqual(bad.returncode, 0)
        self.assertIsNone(board.gates(self.root)[0]['answer'])
        port = self.server()
        data = dict(gate=gate['id'], point_P1='accept', point_P2='reject')
        self.post(port, **data)
        rows, notes = board.read(self.root, 'gates.jsonl'), board.notes(self.root)
        self.post(port, **data)
        self.assertEqual(board.read(self.root, 'gates.jsonl'), rows)
        self.assertEqual(board.notes(self.root), notes)
        self.post(port, gate=gate['id'], point_P1='reject', point_P2='reject', text='Changed my mind.')
        revised = board.read(self.root, 'gates.jsonl')
        self.assertEqual(revised[:-1], rows, 'History is retained, never overwritten.')
        self.assertEqual(revised[-1]['point_decisions'], {'P1': 'reject', 'P2': 'reject'})
        self.assertIsNone(self.consult.records(self.root)[0]['adopted'])
        page = board.render_item(board.registry(), 0, 'R3')
        self.assertIn('Revise your choices', page)
        self.assertIn("value='reject' selected", page)
        self.assertIn('Changed my mind.</textarea>', page)

    def test_gate_sources_must_belong_to_this_decision_and_have_a_real_answer(self):
        for cid, item, points in [(self.rec['id'], 'R2', self.points), ('c-other', 'R3', self.points),
                                  (self.rec['id'], 'R3', []), (self.rec['id'], 'R3', {'text': 'Wrong format'}),
                                  (self.rec['id'], 'R3', [dict(text='Unknown source', consultants=[3])]),
                                  (self.rec['id'], 'R3', [dict(text='Duplicate source', consultants=[1, 1])]),
                                  (self.rec['id'], 'R3', [dict(text='Not a number', consultants=[True])]),
                                  (self.rec['id'], 'R3', [dict(text='', consultants=[1])])]:
            with self.subTest(cid=cid, item=item, points=points), self.assertRaises(ValueError):
                board.add_gate(self.root, 'q', item, consultation=cid, points=points)
            self.assertFalse(board.gates(self.root))
        # one consultant answered and one failed: a round, but the failed one is no point's source (one where none
        # answered is no round at all)
        failed = dict(self.rec, id='c-failed', decision='R2',
                      answers=[self.rec['answers'][0], dict(self.rec['answers'][1], text=None, error='failed')])
        board.append(self.root, 'consults.jsonl', failed)
        with self.assertRaisesRegex(ValueError, 'failed or empty'):
            board.add_gate(self.root, 'q', 'R2', consultation='c-failed',
                           points=[dict(text='Not a recommendation', consultants=[2])])
        gate = self.gate()
        with self.assertRaisesRegex(ValueError, 'already has gate'):
            self.gate()
        self.assertEqual([g['id'] for g in board.gates(self.root)], [gate['id']])

    def test_points_and_raw_answers_are_escaped_and_only_one_family_is_needed(self):
        board.set_setting('providers', 'claude')
        self.rec = self.consult.run(self.root, 'R2', 'How should watering work?', 'Water logs are local.')
        self.assertEqual(len(self.rec['answers']), 1)
        self.points = [dict(text='<script>not executable</script>', consultants=[1])]
        gate = self.gate()
        page = board.waiting_html(0, self.root)
        self.assertNotIn('<script>not executable</script>', page)
        self.assertIn('&lt;script&gt;not executable&lt;/script&gt;', page)
        self.assertEqual(len(gate['points'][0]['sources']), 1)
        board.answer_gate(self.root, gate['id'], '', tell=False, decisions={'P1': 'accept'})
        saved = next(r for r in self.consult.records(self.root) if r['id'] == self.rec['id'])
        self.assertIn('P1:', saved['adopted'])

    def test_missing_notification_is_repaired_without_repeating_the_decision(self):
        from unittest.mock import patch
        gate = self.gate()
        append = board.append
        def fail_note(root, filename, value):
            if filename == 'notes.jsonl':
                raise OSError('temporary note write failure')
            return append(root, filename, value)
        choices = {'P1': 'accept', 'P2': 'reject'}
        with patch.object(board, 'append', side_effect=fail_note), self.assertRaises(OSError):
            board.answer_gate(self.root, gate['id'], '', decisions=choices)
        rows = board.read(self.root, 'gates.jsonl')
        [answer] = [r for r in rows if r['type'] == 'answer']
        self.assertTrue(answer['note_id'])
        self.assertFalse([n for n in board.notes(self.root) if (n.get('anchor') or {}).get('gate') == gate['id']])
        board.answer_gate(self.root, gate['id'], '', decisions=choices)
        self.assertEqual(board.read(self.root, 'gates.jsonl'), rows)
        [note] = [n for n in board.notes(self.root) if (n.get('anchor') or {}).get('gate') == gate['id']]
        self.assertEqual(note['id'], answer['note_id'])
        board.answer_gate(self.root, gate['id'], '', decisions=choices)
        self.assertEqual(len([n for n in board.notes(self.root) if n['id'] == answer['note_id']]), 1)

    def test_duplicate_http_fields_are_rejected_before_any_choice_is_saved(self):
        gate = self.gate()
        port = self.server()
        for duplicated in [('point_P1', 'reject'), ('point_P1', ''), ('gate', 'some-other-gate'), ('p', '1')]:
            data = urllib.parse.urlencode([('p', '0'), ('gate', gate['id']), ('point_P1', 'accept'),
                                           ('point_P2', 'reject'), duplicated]).encode()
            with self.subTest(duplicated=duplicated), self.assertRaises(urllib.error.HTTPError) as error:
                urllib.request.urlopen(urllib.request.Request(f'http://127.0.0.1:{port}/answer', data=data))
            self.assertEqual(error.exception.code, 400)
            self.assertIsNone(board.gates(self.root)[0]['answer'])

    def test_concurrent_linking_and_submitting_make_one_gate_decision_and_note(self):
        from concurrent.futures import ThreadPoolExecutor
        def link():
            try:
                return self.gate()['id']
            except ValueError:
                return None
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: link(), range(2)))
        self.assertEqual(sum(bool(r) for r in results), 1)
        [gate] = board.gates(self.root)
        port = self.server()
        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(lambda _: self.post(port, gate=gate['id'], point_P1='accept', point_P2='reject'), range(2)))
        self.assertEqual(len([r for r in board.read(self.root, 'gates.jsonl') if r['type'] == 'answer']), 1)
        self.assertEqual(len([n for n in board.notes(self.root) if (n.get('anchor') or {}).get('gate') == gate['id']]), 1)
        self.assertEqual(self.consult.records(self.root)[0]['adopted'], 'P1: Retain reminder history.')

    def test_a_checking_round_keeps_the_accepted_basis_after_later_human_revisions(self):
        gate = self.gate()
        board.answer_gate(self.root, gate['id'], '', tell=False, decisions={'P1': 'accept', 'P2': 'reject'})
        checking = self.consult.run(self.root, 'R3', 'Check', 'd', plan='Keep history.', rnd=2)
        board.answer_gate(self.root, gate['id'], 'Changed my mind.', tell=False,
                          decisions={'P1': 'reject', 'P2': 'reject'})
        saved = next(r for r in self.consult.records(self.root) if r['id'] == checking['id'])
        self.assertEqual(saved['checked']['words'], 'P1: Retain reminder history.')
        self.assertEqual([p['id'] for p in saved['checked']['points']], ['P1'])
        self.assertEqual(saved['checked']['gate'], gate['id'])
        self.assertIn('has used both rounds', board.render_item(board.registry(), 0, 'R3'))
        with self.assertRaises(ValueError):
            self.consult.run(self.root, 'R3', 'Another check', 'd', plan='p', rnd=2)
        self.assertEqual(len(self.calls), 4)

    def test_plain_gates_and_legacy_adoption_still_work(self):
        plain = board.add_gate(self.root, 'Keep reminders local?', 'R3')
        board.answer_gate(self.root, plain['id'], 'Yes', tell=False)
        self.assertEqual(board.gates(self.root)[0]['answer'], 'Yes')
        self.consult.adopt(self.root, self.rec['id'], 'Keep reminders local.')
        self.consult.run(self.root, 'R3', 'Check', 'd', plan='Local reminders.', rnd=2)
        self.assertEqual(len(self.calls), 4)


class ConsultCallTest(unittest.TestCase):
    """Each program's consultation: fresh, read-only, priced, and never cut short."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix='colony-consult-home-')     # its token is looked for in a home of its own
        self.addCleanup(folder.cleanup)
        env = patch.dict(os.environ, COLONY_BOARD_HOME=folder.name)
        env.start()
        self.addCleanup(env.stop)

    def test_its_streamed_usage_is_priced_and_the_run_is_never_cut_short(self):
        import io

        class Proc:
            killed = False

            def __init__(self, cmd, **kw):
                self.stdin = io.StringIO()
                lines = [{"type": "turn.completed", "usage": {"input_tokens": 100_000 * i, "output_tokens": 10_000 * i}} for i in (1, 2, 3)]
                self.stdout = iter(json.dumps(x) + "\n" for x in lines)

            def kill(self):
                Proc.killed = True

            def wait(self, timeout=None):
                return 0
        seen = {}

        def popen(cmd, **kw):
            seen["cmd"] = cmd
            return Proc(cmd, **kw)
        out = providers.get("codex").consult("brief", "gpt-6-astra", "high", Path("/x"), price=(10, 50), popen=popen)
        self.assertFalse(Proc.killed)
        self.assertAlmostEqual(out["cost"], 4.5)                 # 300k in at $10, 30k out at $50
        self.assertIn("read-only", seen["cmd"])
        # none of the person's config, servers, plugins or apps, no web, no helpers of its own (colony-codex's audit)
        cmd = seen["cmd"]
        self.assertIn("--ignore-user-config", cmd)
        self.assertEqual({cmd[i + 1] for i, a in enumerate(cmd) if a == "--disable"},
                         {"hooks", "apps", "plugins", "image_generation", "goals", "multi_agent"})
        self.assertIn('web_search="disabled"', cmd)

    def test_claude_code_runs_in_an_empty_folder_with_no_settings_and_its_own_cap(self):
        seen = {}

        def run(cmd, **kw):
            seen["cmd"], seen["cwd"] = cmd, kw["cwd"]
            return subprocess.CompletedProcess(cmd, 0, json.dumps({"result": "ok", "total_cost_usd": 0.2}), "")
        out = providers.get("claude").consult("brief", "claude-opus-5-5", "high", Path("/proj"), run=run)
        self.assertEqual((out["text"], out["cost"]), ("ok", 0.2))
        self.assertNotIn("--max-budget-usd", seen["cmd"])
        self.assertEqual(seen["cmd"][seen["cmd"].index("--setting-sources") + 1], "")
        self.assertNotEqual(seen["cwd"], "/proj")
        self.assertIn("Bash", seen["cmd"][seen["cmd"].index("--disallowedTools") + 1])
        # a failed run reports success as its subtype and its failure as its result: the reason, never an answer
        down = lambda cmd, **kw: subprocess.CompletedProcess(cmd, 1, json.dumps({
            "is_error": True, "subtype": "success", "result": "API Error: Can't reach the API server"}), "")
        out = providers.get("claude").consult("brief", "claude-opus-5-5", "high", Path("/proj"), run=down)
        self.assertEqual((out["text"], out["error"]), ("", "API Error: Can't reach the API server"))


class ServerTest(BoardBase):
    def run_cli(self, *a):
        return subprocess.run([sys.executable, "-m", "colony", *a], cwd=self.root, capture_output=True, text=True,
                              env=dict(os.environ, PYTHONPATH=str(ROOT)))

    def tearDown(self):
        subprocess.run(["tmux", "kill-session", "-t", board.scoped("board-server")], capture_output=True)
        super().tearDown()

    def test_the_board_runs_on_its_own_restarts_and_the_doctor_checks_it(self):
        board.track(self.root)
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        port = str(s.getsockname()[1])
        s.close()
        self.assertNotEqual(board.scoped("board-server"), "board-server", "a test board never touches the real one")
        self.assertIn("the board is running", self.run_cli("board", "--port", port).stdout)
        doctor = self.run_cli("doctor")
        self.assertEqual(doctor.returncode, 0, doctor.stdout)
        self.assertIn(f"board answers on port {port}", doctor.stdout)
        self.assertIn("plants: wired", doctor.stdout)
        self.assertIn("restarted", self.run_cli("restart").stdout)
        self.assertEqual(self.run_cli("doctor").returncode, 0)
        (self.root / "CLAUDE.md").write_text("Our own rules.\n")
        broken = self.run_cli("doctor")
        self.assertEqual(broken.returncode, 1)
        self.assertIn("board wiring is missing", broken.stdout)
        stopped = self.run_cli("stop").stdout
        self.assertIn(board.scoped("board-server"), stopped)
        self.assertNotEqual(subprocess.run(["tmux", "has-session", "-t", board.scoped("board-server")]).returncode, 0)

    def test_a_port_held_by_another_program_is_never_mistaken_for_the_board(self):
        other = HTTPServer(("127.0.0.1", 0), BaseHTTPRequestHandler)      # answers every request with an error page
        threading.Thread(target=other.serve_forever, daemon=True).start()
        port = str(other.server_address[1])
        try:
            (board.home() / "server.json").write_text(json.dumps(["--port", port, "--local"]))
            self.assertIn("does not answer", self.run_cli("doctor").stdout)
            moved = self.run_cli("board", "--port", port)     # taken: it moves to a free one
            self.assertEqual(moved.returncode, 0, moved.stderr)
            self.assertIn(f"port {port} is taken", moved.stdout)
            self.assertNotIn(f":{port}/", moved.stdout.split("using", 1)[1])
            self.assertIn("board answers", self.run_cli("doctor").stdout)
        finally:
            other.shutdown()
            other.server_close()


class HoursBase(BoardBase):
    """A tracked project, with both of colony's clocks fixed in each
    check, on 7 October 2026 and the days after by this machine's own clock, whatever its zone."""

    def setUp(self):
        super().setUp()
        board.track(self.root)
        self.saved = (console.snapshot, console.type_into)
        console.snapshot = lambda root, lines=6, name=None: {"state": "idle", "lines": []}
        self.sent = []
        console.type_into = hearing(self.sent)

    def tearDown(self):
        console.snapshot, console.type_into = self.saved
        super().tearDown()

    @staticmethod
    def at(hour, minute=0, day=7):
        return time.mktime((2026, 10, day, hour, minute, 0, 0, 0, -1))

    @contextmanager
    def clock(self, hour, minute=0, day=7):
        """Both clocks colony reads, fixed together: the board's (its records, a gate's hold) and the hours'."""
        t = self.at(hour, minute, day)
        with patch.object(board, "now", return_value=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))), \
                patch.object(hours, "clock", return_value=t):
            yield t

    def deliver(self, root=None):
        """What the per-turn delivery hook hands a project's agent."""
        from colony import cli
        with patch.object(board, "root_of", return_value=root or self.root), patch.object(cli, "_hook_input", return_value={}), \
                redirect_stdout(io.StringIO()) as out:
            self.assertEqual(cli.main(["notes", "--deliver"]), 0)
        return out.getvalue()

    def gate(self, *args):
        """`colony gate`, run by the project's agent: what it says, and whether it held the version's continuation."""
        from colony import cli, continuation
        with patch.object(board, "root_of", return_value=self.root), patch.object(continuation, "tick") as tick, \
                redirect_stdout(io.StringIO()) as out:
            self.assertEqual(cli.main(["gate", *args]), 0)
        return out.getvalue(), tick

    def stamp(self, hour, minute=0, day=7):
        """A moment on the board's clock, as colony keeps it in its records."""
        return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.at(hour, minute, day)))


class NoHoursTest(HoursBase):
    """R167: active hours (R82) are gone. Nothing is held by the clock: what an agent asks is the person's at once,
    at any hour, and agents hear nothing about the hour."""

    def test_a_decision_asked_again_whole_replaces_the_one_it_reframes(self):
        first = board.add_gate(self.root, "Which pot?")
        self.gate("Which pot: clay breathes, plastic holds water?", "--reframes", first["id"], "--option", "clay", "--option", "plastic")
        self.assertEqual([g["question"] for g in board.gates(self.root) if not g["answer"]],
                         ["Which pot: clay breathes, plastic holds water?"], "the old question comes off the list")
        # asked about twice, it comes back each time with the way here folded and the latest exchange open
        board.add_note(self.root, {"gate": first["id"], "asked": "What's the difference?"}, "…", author="person")
        second = next(g for g in board.gates(self.root) if not g["answer"])
        board.add_note(self.root, {"gate": second["id"], "asked": "Which dries faster?"}, "…", author="person")
        self.gate("Which pot, given clay dries faster?", "--reframes", second["id"], "--told", "Clay, by about a day")
        third = next(g for g in board.gates(self.root) if not g["answer"])
        body = board.gate_body(self.root, 0, third, "/")
        self.assertIn("<details class='round'><summary>First asked: Which pot?</summary>", body)
        self.assertIn("<details class='round'><summary>You asked: What&#x27;s the difference?</summary>", body)
        self.assertIn("<div class='round now'><p><span class='muted'>You asked:</span> Which dries faster?</p>"
                      "<p><span class='muted'>Answer:</span> Clay, by about a day</p></div>", body)
        self.assertLess(body.index("round now"), body.index("<b>Which pot, given clay dries faster?</b>"))

    def test_nothing_is_held_by_the_clock_and_an_agent_hears_nothing_of_the_hour(self):
        with self.clock(3):
            self.assertEqual(self.deliver(), "", "a turn at 3 AM hears nothing about the hour")
            said, tick = self.gate("Which reminders first?", "--item", "R3", "--why", "R3 starts with one")
            [gate] = board.gates(self.root)
            self.assertNotIn("held_until", gate)
            self.assertTrue(board.due(gate), "the person's at once, whatever the hour")
            self.assertEqual([x["key"] for x in board.waiting_items(self.root)], ["gate:" + gate["id"]])
            self.assertIn("Which reminders first?", board.needs_you(board.registry()))
            self.assertNotIn("Held until", board.render_item(board.registry(), 0, "R3"))
            self.assertNotIn("held_until", board.record_ask(self.root, "t1", "Shall I index the log?"))
        self.assertIn("is waiting on the person", said)
        tick.assert_called_once_with(self.root, forced_hold="blocking decision")
        self.assertNotIn("active hours", " ".join(board.PROTOCOL.split()))

    def test_the_setting_is_gone_and_what_an_old_board_kept_of_it_holds_nothing(self):
        self.assertNotIn("active_hours", board.DEFAULT_SETTINGS)
        with self.assertRaises(KeyError):
            board.set_setting("active_hours", "09:00-17:30")
        raw = json.loads((board.home() / "board.json").read_text())
        raw["settings"]["active_hours"] = "07:30-23:45"
        (board.home() / "board.json").write_text(json.dumps(raw))
        self.assertNotIn("active_hours", board.registry()["settings"], "an old board's saved hours are dropped")
        self.assertNotIn("active_hours", board.settings_page(board.registry()))
        with self.clock(3):
            gate = board.add_gate(self.root, "Which tray?")
            board.append(self.root, "gates.jsonl", {"type": "held", "of": gate["id"], "at": self.stamp(3), "until": self.stamp(7, 30)})
            self.assertTrue(board.due(board.gates(self.root)[0]), "a hold the old feature wrote holds nothing now")

    def test_the_persons_own_words_and_colonys_safety_notices_go_through_at_any_hour(self):
        with self.clock(3):
            gate = board.add_gate(self.root, "Email or SMS?")
            board.answer_gate(self.root, gate["id"], "Email, please")         # up at night, they answered it anyway
            board.add_note(self.root, None, "Use the blue palette.", author="person")
            board.add_note(self.root, None, "Safe pause over: the limit has reset. Carry on where you stopped.", author="colony")
            board.add_note(self.root, None, "Safe pause: Claude Code is at 98% of its weekly usage limit. Wind down now.",
                           author="colony", quiet=True)
            monitor.Watcher().mail()
            self.assertEqual(self.sent, ["[colony] You have a note from the person on the board and an update from Colony."],
                             "the agent is woken for them at 3 AM")
            out = self.deliver()
            for words in ("Email, please", "Use the blue palette.", "Safe pause over", "Safe pause: Claude Code is at 98%"):
                self.assertIn(words, out)

    def test_turbo_leaves_a_question_made_at_night_to_the_person(self):
        from colony import turbo
        snap = {"state": "idle", "lines": []}
        with self.clock(3):
            board.add_gate(self.root, "Which reminders first?")
            self.assertEqual(turbo.held(self.root, snap), "waiting on the person", "theirs at once: turbo leaves it be")
            note = turbo.note("Claude Code", self.at(12, day=9), deeper=True, research="companion planting")
            self.assertNotIn("?", note, "turbo asks the person nothing")
            board.add_note(self.root, None, note, author="colony", quiet=True)
            out = self.deliver()
        self.assertIn("spare capacity", out)
        self.assertNotIn("active hours", out)


class PauseTest(HoursBase):
    """R134: a project the person paused. Colony leaves its console alone; what it waits on is off their list, kept,
    and comes back as new when they resume it."""

    def test_a_paused_project_holds_its_items_off_needs_you_and_resume_puts_them_back_as_new(self):
        with self.clock(14):                                           # Wednesday afternoon
            first = board.add_gate(self.root, "Which reminders first?", "R3", default="email first")
            plain = board.add_gate(self.root, "Keep the old export?", "R2")
        with self.clock(15):
            self.assertEqual(len(board.moments(self.root)), 2)
            self.assertIn("Pause project", board.settings_panel(0, self.root))
            self.assertEqual(board.pause_project(self.root), "paused")
            self.assertEqual(board.pause_project(self.root), "already")
            self.assertEqual((board.waiting_items(self.root), board.moments(self.root)), ([], []))
            needs = board.needs_you(board.registry())
            self.assertNotIn("Which reminders first?", needs)
            self.assertIn("Paused, holding theirs until you resume: <a href='/?n=plants'>plants</a> (2)", needs)
            page = board.render(board.registry(), 0)
            self.assertIn("<b>Paused</b> since", page)
            self.assertIn("its 2 items for you are off Needs you until you resume", page)
            self.assertNotIn("Pause project", board.settings_panel(0, self.root))
            self.assertTrue(board.at_work(self.root).startswith("Paused"))
            self.assertEqual(self.sent, [], "an idle agent is told nothing")
            self.assertIn(board.PAUSED_TEXT, self.deliver(), "the person talking to it: it knows it is paused")
        with self.clock(7, 30, day=12):                                # Monday: past when the default would have stood
            self.assertEqual(board.stand_defaults(self.root), [], "no default stands while paused")
        with self.clock(9, day=12):
            self.assertEqual(board.resume_project(self.root), "resumed")
            self.assertEqual(board.resume_project(self.root), "not paused")
            self.assertEqual({w["key"] for w in board.waiting_items(self.root)}, {"gate:" + first["id"], "gate:" + plain["id"]})
            self.assertEqual(board.stand_defaults(self.root), [], "back as new: the default's clock starts at the resume")
            self.assertFalse([n for n in board.notes(self.root) if n.get("kind") == "resume"], "idle when paused: no carry-on")
            self.assertNotIn("<b>Paused</b>", board.render(board.registry(), 0))
        with self.clock(7, 29, day=14):
            self.assertEqual(board.stand_defaults(self.root), [])
        with self.clock(7, 30, day=14):                                # Wednesday: after a whole Tuesday on their list
            self.assertEqual(board.stand_defaults(self.root), [], "nothing stands by being skipped")

    def test_an_agent_at_work_is_told_once_to_land_and_told_to_carry_on_at_resume(self):
        console.snapshot = lambda root, lines=6, name=None: {"state": "working", "lines": []}
        board.pause_project(self.root)
        board.pause_project(self.root)
        self.assertEqual(self.sent, [board.PAUSE_LINE])
        self.assertTrue(board.paused(self.root)["told"])
        board.resume_project(self.root)
        [note] = [n for n in board.notes(self.root) if n.get("kind") == "resume"]
        self.assertEqual(note["text"], "The person resumed this project: carry on where you stopped.")

    def test_colony_types_nothing_of_its_own_into_a_paused_console_and_the_person_still_can(self):
        from colony import mail
        real, name = self.saved[1], console.session_name(self.root)
        board.pause_project(self.root)
        self.assertTrue(console.held(name))
        self.assertFalse(console.held("board-other-0000"))
        self.assertEqual(mail.blocker(self.root)["code"], "project-paused")
        looked = []
        with patch.object(console, "running", side_effect=lambda n: looked.append(n) or False):
            self.assertFalse(real(name, "[colony] You have mail."))
            self.assertEqual(looked, [], "refused before its console is even looked at")
            real(name, "my own words", _purpose="person")
            self.assertEqual(looked, [name], "the person's own message goes on to its console")
        board.resume_project(self.root)
        self.assertFalse(console.held(name))
        self.assertIsNone(mail.blocker(self.root))

    def test_what_the_person_cleared_stays_cleared_across_a_pause(self):
        (self.root / "ROADMAP.md").write_text(ROADMAP.replace("- [x] R1", "- [?] R1"))
        board.clear_waiting(self.root, "verify:R1")
        self.assertEqual(board.waiting_items(self.root), [])
        board.pause_project(self.root)
        self.assertEqual(board.waiting_items(self.root), [])
        board.resume_project(self.root)
        self.assertEqual(board.waiting_items(self.root), [])
        self.assertIn("verify:R1", board.dismissed(self.root))

    def test_colony_pause_names_the_project_and_off_resumes_it(self):
        out = self.cli("pause", "plants")
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn("plants is paused", out.stdout)
        self.assertIn("plants is already paused", self.cli("pause", "plants").stdout)
        self.assertIn("plants is resumed", self.cli("pause", "plants", "--off").stdout)
        self.assertIn("plants isn't paused", self.cli("pause", "plants", "--off").stdout)
        self.assertIsNone(board.paused(self.root))


class DailyPageTest(HoursBase):
    """R80: one page a day for each project, made by code from colony's records: what landed, the day's decisions by
    number with defaults that stand if skipped, the queue, and what is held for the person's hours."""

    NUM = re.compile(r"<span class='num'>(\d+)</span> <b>([^<]+)</b>")

    def commit_at(self, msg, t):
        """A commit made at a fixed moment."""
        env = dict(os.environ, GIT_AUTHOR_DATE=f"@{int(t)}", GIT_COMMITTER_DATE=f"@{int(t)}")
        self.git("add", "-A")
        subprocess.run(["git", "-C", str(self.root), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", msg,
                        "--allow-empty"], capture_output=True, env=env)

    def server(self):
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), board.Handler)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        return httpd.server_address[1]

    def post(self, port, path, **form):
        """A form sent from the page: its status, and the page it led to."""
        try:
            with urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:{port}{path}",
                                                               data=urllib.parse.urlencode(form).encode())) as r:
                return r.status, r.read().decode()
        except urllib.error.HTTPError as err:
            return err.code, err.read().decode()

    def answers(self):
        return {g["question"]: g["answer"] for g in board.gates(self.root)}

    def test_a_default_is_kept_on_the_gate_and_shown_under_its_question_as_what_waits_for_their_answer(self):
        with self.clock(14):
            said, tick = self.gate("Which reminders first?", "--item", "R3", "--why", "R3 starts with one",
                                   "--default", "email first, SMS later")
            [gate] = board.gates(self.root)
        self.assertEqual(gate["default"], "email first, SMS later")
        self.assertIn("Its default is shown to them to take in a tap; it does not stand by itself", said)
        tick.assert_called_once_with(self.root, forced_hold="blocking decision")   # theirs, like any gate, until then
        with self.clock(15):
            for page in (board.render(board.registry(), 0), board.needs_you(board.registry()),
                         board.waiting_html(0, self.root), board.render_item(board.registry(), 0, "R3")):
                self.assertIn("Its default: email first, SMS later", page)
                self.assertIn("waits for your answer", page)
                self.assertNotIn("stands Fri", page)
        helped = " ".join(self.cli("gate", "--help").stdout.split())
        self.assertIn("It never stands by itself; the gate waits for their answer", helped)
        asking = " ".join((board.GUIDES / "asking.md").read_text().split())
        self.assertNotIn("--default", asking, "the guide no longer offers a default that stands")
        self.assertIn("nothing stands because they skipped it", asking)
        self.assertIn("put a decision or question to the person, lay out work that will need one, or get an answer that leaves a kind of choice to you: `asking.md`", " ".join(board.PROTOCOL.split()))
        with self.assertRaisesRegex(ValueError, "consultant points has no default"):
            board.add_gate(self.root, "Which changes?", consultation="c1", points=[{"text": "x", "consultants": [1]}],
                           default="none of them")
        refused = self.cli("gate", "email", "--answered", gate["id"], "--default", "SMS")
        self.assertEqual(refused.returncode, 2)
        self.assertIn("A default goes with a new gate's question", refused.stderr)

    def test_a_skipped_default_never_stands_the_decision_waits_for_the_person(self):
        # the person's word, 2026-11-11: no choice is made by omission (roadmap/R160.md)
        with self.clock(14):                                           # Wednesday afternoon: on the page from 2 PM
            first = board.add_gate(self.root, "Which reminders first?", "R3", default="email first")
            plain = board.add_gate(self.root, "Keep the old export?", "R2")
        for h, m, d in ((7, 30, 8), (7, 30, 9), (7, 30, 12), (7, 30, 20)):
            with self.clock(h, m, d):
                monitor.Watcher().mail()
                self.assertEqual(board.stand_defaults(self.root), [], f"not on the {d}th either")
                self.assertEqual({w["key"] for w in board.waiting_items(self.root)},
                                 {"gate:" + first["id"], "gate:" + plain["id"]}, "both still theirs")
        self.assertEqual(self.answers(), {"Which reminders first?": None, "Keep the old export?": None})
        self.assertEqual(self.sent, [], "the agent hears nothing: no answer was given")
        with self.clock(8, day=20):                                    # taken by the person, by number, it is theirs
            board.answer_by_number(self.root, "1 default", {n: g["id"] for n, g in board.decisions(self.root)})
        self.assertEqual(self.answers()["Which reminders first?"], "Default accepted: email first")

    def test_answers_read_by_number(self):
        n = {"1": "ga", "2": "gb", "3": "gc"}
        self.assertEqual(board.by_number("1 yes\n2. email, not SMS; 3) as you say", n),
                         {"1": "yes", "2": "email, not SMS", "3": "as you say"})
        self.assertEqual(board.by_number("2: keep it; but trim it", n), {"2": "keep it; but trim it"})
        self.assertEqual(board.by_number("yes, email", {"3": "gc"}), {"3": "yes, email"}, "one decision: words alone")
        for text, why in (("yes", "Start each answer"), ("4 yes", "4 isn't an open decision"), ("1 yes\n1 no", "twice"),
                          ("1 yes 2 no", "another decision's number"), ("2", "no answer")):
            with self.assertRaisesRegex(ValueError, why, msg=text):
                board.by_number(text, n)
        self.assertEqual(set(board.by_number("1 SMS, b\n3", n, lenient=True)), {"1", "3"}, "a draft: what reads so far")

    def test_the_days_page_shows_what_landed_numbers_its_decisions_answers_them_by_number_and_lists_the_queue(self):
        (self.root / "ROADMAP.md").write_text(ROADMAP + "\n## Later\n\n- [ ] R9 a phone app\n")
        self.commit_at("Later: a phone app", self.at(12, day=6))
        with self.clock(18, day=6):
            board.render(board.registry(), 0)             # Tuesday evening, the person looks at the day
        (self.root / "ROADMAP.md").write_text((self.root / "ROADMAP.md").read_text().replace("[~] R2", "[x] R2"))
        self.commit_at("R2 water log keeps a year", self.at(22, day=6))
        with self.clock(14):
            first = board.add_gate(self.root, "Which reminders first?", "R3", "R3 starts with one", default="email first")
        with self.clock(3, day=8):
            night = board.add_gate(self.root, "Rename the project?", default="keep plants")
        with self.clock(9, day=8):
            last = board.add_gate(self.root, "Keep the old export?", "R2")
            page = board.render(board.registry(), 0)
        self.assertNotIn("view=today", page, "Today is Overview now")
        landed = page.split("Since you were last here")[1].split("</ul>")[0]
        self.assertIn("<a href='/item?n=plants&id=R2'>R2</a> water log", landed, "since the last look on an earlier day")
        self.assertIn("R2 water log keeps a year", landed)
        self.assertNotIn("a phone app", landed, "it landed before that look")
        self.assertEqual(self.NUM.findall(page), [("1", "Which reminders first?"), ("2", "Rename the project?"),
                                                  ("3", "Keep the old export?")], "in the order each became theirs")
        queue = page.split("<h3>Queue</h3>")[1]
        self.assertIn("<a href='/item?n=plants&id=R3'>R3</a> reminders", queue)
        self.assertNotIn("R9", queue, "Later waits for the person")
        self.assertNotIn("add plants", queue)
        numbers = re.search(r"name='n' value='([^']+)'", page).group(1)
        port = self.server()
        with self.clock(10, day=8):
            for text, why in (("yes", "Start each answer"), ("1 SMS 3 no", "another decision"), ("3 default", "no default")):
                status, said = self.post(port, "/answers", p=0, n=numbers, text=text, back="/?p=0")
                self.assertEqual(status, 400, text)
                self.assertIn(why, said)
                self.assertEqual(set(self.answers().values()), {None}, "nothing recorded")
                self.assertEqual(board.draft(self.root)["text"], text, "what they wrote stays in the box")
            status, _ = self.post(port, "/answers/draft", p=0, n=numbers, text="1 SMS first\n2 default")
            self.assertEqual((status, board.draft(self.root)["text"]), (204, "1 SMS first\n2 default"))
            self.assertIn(">1 SMS first\n2 default</textarea>", board.render(board.registry(), 0),
                          "kept as typed: a reload loses nothing")
            status, _ = self.post(port, "/answers", p=0, n=numbers, text="1 SMS first\r\n2 default", back="/?p=0")
            self.assertEqual(status, 200)
            page = board.render(board.registry(), 0)
        self.assertEqual(self.answers(), {"Which reminders first?": "SMS first",
                                          "Rename the project?": "Default accepted: keep plants", "Keep the old export?": None})
        self.assertIsNone(board.draft(self.root), "sent: nothing left behind")
        [note] = [n for n in board.notes(self.root) if (n["anchor"] or {}).get("gate") == first["id"]]
        self.assertEqual((note["author"], note["text"]), ("person", 'On "Which reminders first?": SMS first'))
        self.assertEqual(self.NUM.findall(page), [("3", "Keep the old export?")], "a number keeps its decision all day")
        self.assertIn("name='n' value='3:" + last["id"] + "'", page, "only what's open is answered by number")
        self.assertIn("decided: Which reminders first? <b>SMS first</b>", page, "what was settled is under what changed")
        with self.clock(9, day=9):
            board.save_draft(self.root, "3 keep it", {"3": night["id"]})       # typed against yesterday's numbers
            page = board.render(board.registry(), 0)
        self.assertEqual(self.NUM.findall(page), [("1", "Keep the old export?")], "a new day numbers afresh")
        self.assertIn("Unsent, from when the numbers were different", page)
        self.assertNotIn(">3 keep it</textarea>", page, "never sent to the wrong decision")
        self.assertNotIn("Since you were last here", page, "the day turned: nothing since the last look on Thursday")

    def test_needs_you_rolls_up_each_projects_numbered_decisions_with_a_box_for_each(self):
        shop = Path(self.tmp.name) / "shop"
        shop.mkdir()
        board.track(shop)
        with self.clock(14):
            board.add_gate(self.root, "Email or SMS?", default="email")
            board.add_gate(self.root, "Weekly?")
            board.add_gate(shop, "Open on Sundays?")
            html = board.needs_you(board.registry())
        self.assertEqual(self.NUM.findall(html), [("1", "Email or SMS?"), ("2", "Weekly?"), ("1", "Open on Sundays?")])
        self.assertEqual(html.count("action='/answers'"), 2, "one box a project")
        self.assertIn("Its default: email", html)
        for name, pid in (("plants", 0), ("shop", 1)):
            self.assertIn(f"<a class='dayline' href='/?n={name}'>{name} →</a>", html)


class InboxTest(HoursBase):
    """R160: what waits on the person, one item at a time, in an order that is built in: a deadline inside its window
    first (the nearest first), then what has waited longest; Not now, Later, and dates on a decision."""

    server, post, answers = DailyPageTest.server, DailyPageTest.post, DailyPageTest.answers

    def order(self):
        from colony import inbox
        return [w["gate"]["question"] if w["kind"] == "gate" else w["key"]
                for x in inbox.stack(board.registry()) for w in x["group"][:1]]

    def top(self):
        from colony import inbox
        return inbox.html(board.registry())

    def test_one_card_at_a_time_oldest_first_across_projects_and_the_next_follows_an_answer(self):
        shop = Path(self.tmp.name) / "shop"
        shop.mkdir()
        board.track(shop)
        with self.clock(9):
            first = board.add_gate(self.root, "Email or SMS?", "R3", "R3 starts with one", options=["Email", "SMS"],
                                   recommended="Email")
        with self.clock(10):
            board.add_gate(shop, "Open on Sundays?")
        with self.clock(11):
            board.add_gate(self.root, "Weekly or daily?", default="weekly")
        with self.clock(12):
            self.assertEqual(self.order(), ["Email or SMS?", "Open on Sundays?", "Weekly or daily?"])
            page = self.top()
            self.assertIn("<option value='1' selected>1 of 3 · plants</option>", page)
            self.assertIn("<a class='inall' href='/needs-you'>See all</a>", page)
            self.assertIn("<div class='card incard'>", page)             # no colour chosen: the board's own
            board.project_settings(self.root, {"color": "plum"})        # a card wears its project's colour, as its page does
            self.assertIn("<div class='card incard' style='--pc:#6b3f78;--pcd:#c79ad6'>", self.top())
            self.assertIn("<b>Email or SMS?</b>", page)
            self.assertNotIn("Open on Sundays?", page, "one item on the page, nothing else to look at")
            self.assertIn("plants</a><span class='muted'>a decision · waiting 3 hours</span>", page)
            self.assertIn("<span class='tag'>Recommended</span>Email</button>", page, "its answers open, not folded away")
            self.assertNotIn("<details class='one'", page)
            self.assertIn(" starts with one</p>", page, "and why it is asked")
            self.assertIn("About: ", page, "the item it belongs to, a tap away")
            port = self.server()
            self.assertIn("href='/inbox'", board.render(board.registry(), 0), "the Needs you chip opens it")
            status, after = self.post(port, "/answer", p=0, gate=first["id"], text="Email", back="/inbox")
            self.assertEqual(status, 200)
            self.assertIn("<h1>Inbox</h1>", after, "an answer leads back to the stack")
            self.assertIn("<option value='1' selected>1 of 2 · ", after)
            self.assertIn("<b>Open on Sundays?</b>", after, "and the next is on top")
            self.assertIn("One at a time", board.needs_page(board.registry()), "the list leads back to it")

    def test_the_stack_can_be_flipped_back_and_on_or_to_a_card_by_its_place_and_opens_on_the_top(self):
        """R172: the order stays the stack's; the person moves through it, one place at a time or straight to one."""
        from colony import inbox
        shop = Path(self.tmp.name) / "shop"
        shop.mkdir()
        board.track(shop)
        with self.clock(9):
            board.add_gate(self.root, "Email or SMS?")
        with self.clock(10):
            second = board.add_gate(shop, "Open on Sundays?")
        with self.clock(11):
            board.add_gate(self.root, "Weekly or daily?")
        with self.clock(12):
            top = self.top()
            self.assertIn("<b>Email or SMS?</b>", top, "it opens on the top card, as before")
            self.assertIn("<span class='instep off' aria-hidden='true'>‹</span>", top, "nothing before the top")
            self.assertIn("<a class='instep' href='/inbox?at=2' aria-label='Next card'>›</a>", top)
            self.assertIn("<option value='2'>2 of 3 · shop</option>", top, "every card in the picker, by place and project")
            middle = inbox.html(board.registry(), "2")
            self.assertIn("<b>Open on Sundays?</b>", middle)
            self.assertNotIn("Email or SMS?", middle.split("<select")[0] + middle.split("</select>")[1])
            self.assertIn("<option value='2' selected>2 of 3 · shop</option>", middle)
            self.assertIn("<a class='instep' href='/inbox' aria-label='Previous card'>‹</a>", middle, "back to the top")
            self.assertIn("<a class='instep' href='/inbox?at=3' aria-label='Next card'>›</a>", middle)
            self.assertIn("name='back' value='/inbox?at=2'", middle, "what is done here comes back here")
            last = inbox.html(board.registry(), "9")
            self.assertIn("<b>Weekly or daily?</b>", last, "past the end, the last")
            self.assertIn("<span class='instep off' aria-hidden='true'>›</span>", last)
            self.assertIn("<b>Email or SMS?</b>", inbox.html(board.registry(), "nonsense"), "anything else, the top")
            self.assertEqual(self.order(), ["Email or SMS?", "Open on Sundays?", "Weekly or daily?"], "the order is untouched")
            port = self.server()
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/inbox?at=3") as r:
                self.assertIn("<b>Weekly or daily?</b>", r.read().decode(), "a place is in the address")
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/inbox/feed?at=2") as r:
                self.assertIn("<b>Open on Sundays?</b>", r.read().decode(), "and the next after an answer comes from it")
            pid = {x["group"][0]["gate"]["question"]: x["pid"] for x in inbox.stack(board.registry())}
            status, after = self.post(port, "/inbox/last", p=pid["Open on Sundays?"], key="gate:" + second["id"],
                                      back="/inbox?at=2")
            self.assertEqual(status, 200)
            self.assertIn("<option value='2' selected>2 of 3 · plants</option>", after, "skipped: the same place")
            self.assertIn("<b>Weekly or daily?</b>", after, "where the next card now stands")
            weekly = [g for g in board.gates(self.root) if g["question"] == "Weekly or daily?"][0]
            status, after = self.post(port, "/answer", p=pid["Weekly or daily?"], gate=weekly["id"], text="weekly",
                                      back="/inbox?at=2")
            self.assertEqual(status, 200)
            self.assertIn("<option value='2' selected>2 of 2 · shop</option>", after, "answered: the same place")
            self.assertIn("<b>Open on Sundays?</b>", after, "the skipped one, come round behind")
            self.assertIn("<b>Email or SMS?</b>", self.top(), "and the top is still the top")
            status, after = self.post(port, "/inbox/later", p=pid["Open on Sundays?"], key="gate:" + second["id"],
                                      until="tomorrow", back="/inbox?at=2")
            self.assertEqual(status, 200)
            self.assertIn("<b>1 of 1</b>", after, "hidden from the last place: the last there is")
            self.assertIn("<b>Email or SMS?</b>", after)

    def test_not_now_sends_it_to_the_bottom_and_later_takes_it_off_every_list_until_its_day(self):
        from colony import inbox
        with self.clock(9):
            a = board.add_gate(self.root, "Email or SMS?")
        with self.clock(10):
            b = board.add_gate(self.root, "Weekly or daily?")
        port = self.server()
        with self.clock(11):
            self.assertEqual(self.post(port, "/inbox/last", p=0, key="gate:" + a["id"], back="/inbox")[0], 200)
            self.assertEqual(self.order(), ["Weekly or daily?", "Email or SMS?"], "behind the others, as if it had just come")
            self.assertEqual(len(board.waiting_items(self.root)), 2, "nothing is answered or hidden")
            self.assertEqual(self.sent, [])
        with self.clock(12):
            status, page = self.post(port, "/inbox/later", p=0, key="gate:" + b["id"], until="tomorrow", back="/inbox")
            self.assertEqual(status, 200)
            self.assertEqual(self.order(), ["Email or SMS?"])
            self.assertEqual([w["key"] for w in board.waiting_items(self.root)], ["gate:" + a["id"]],
                             "off every list, the count and Needs you with it")
            self.assertNotIn("Weekly or daily?", board.needs_you(board.registry()))
            self.assertIn("1 set aside until a day to come", page)
            self.assertIn("back Thu Oct 8, 12:00 AM", page)
            [note] = [n for n in board.notes(self.root) if "set this aside" in n["text"]]
            self.assertTrue(note.get("quiet"), "its agent hears on its next turn, without being woken")
            self.assertIn("don't ask it again meanwhile", note["text"])
            self.assertIsNone(self.answers()["Weekly or daily?"], "set aside is no answer")
        with self.clock(23, 59):
            self.assertEqual(self.order(), ["Email or SMS?"])
        with self.clock(0, 0, day=8):
            self.assertEqual(self.order(), ["Weekly or daily?", "Email or SMS?"],
                             "back by itself as their day begins, where its age puts it")
        with self.clock(8, day=8):
            self.post(port, "/inbox/later", p=0, key="gate:" + a["id"], until="date", date="2026-10-20", back="/inbox")
            self.assertEqual(self.order(), ["Weekly or daily?"])
            self.post(port, "/inbox/back", p=0, key="gate:" + a["id"], back="/inbox")
            self.assertEqual(self.order(), ["Weekly or daily?", "Email or SMS?"], "brought back when they say")
            self.assertEqual(self.post(port, "/inbox/later", p=0, key="gate:" + a["id"], until="date", date="2026-10-01",
                                       back="/inbox")[0], 409, "a day already past is refused")
        self.assertEqual(inbox.away(self.root), {})

    def test_a_deadline_leads_inside_its_window_and_comes_back_to_the_top_after_not_now(self):
        from colony import inbox
        with self.clock(9):
            board.add_gate(self.root, "Which groceries?")
            said, _ = self.gate("Fetch the car before the shop closes?", "--by", "2026-10-08T16:00")
            self.gate("Pay the quarterly tax?", "--by", "2026-10-20", "--rise", "7d")
            self.assertIn("Due Thu Oct 8, 4:00 PM: it leads their Inbox from today 4:00 PM.", said)
            self.assertIn("Nothing happens by itself at the deadline", said)
            self.assertEqual(self.order(), ["Which groceries?", "Fetch the car before the shop closes?", "Pay the quarterly tax?"],
                             "outside their windows: by how long each has waited")
        with self.clock(16, 1):                                         # the day before: inside the car's window
            self.assertEqual(self.order()[0], "Fetch the car before the shop closes?")
            self.assertIn("<span class='due near'>Due Thu Oct 8, 4:00 PM</span>", self.top())
            self.assertIn("<p class='due near'>Due Thu Oct 8, 4:00 PM</p>", board.needs_you(board.registry()),
                          "the list says so too")
            car = next(g for g in board.gates(self.root) if g["question"].startswith("Fetch"))
            inbox.put_last(self.root, ["gate:" + car["id"]])
            self.assertEqual(self.order(), ["Which groceries?", "Pay the quarterly tax?", "Fetch the car before the shop closes?"])
        with self.clock(17, 2):
            self.assertEqual(self.order()[0], "Fetch the car before the shop closes?", "an hour on, back on top: not lost")
        with self.clock(9, day=14):                                     # six days before the tax date: its week has begun
            self.assertEqual(self.order()[:2], ["Fetch the car before the shop closes?", "Pay the quarterly tax?"],
                             "the nearest deadline first, a passed one still there")
            self.assertIn("Was due Thu Oct 8, 4:00 PM", self.top())
            self.assertEqual({g["question"]: g["answer"] for g in board.gates(self.root)}["Fetch the car before the shop closes?"],
                             None, "a passed deadline decides nothing")
        refused = self.cli("gate", "When?", "--rise", "2d")
        self.assertEqual(refused.returncode, 2)
        self.assertIn("give the deadline with --by", refused.stderr)

    def test_a_question_dated_from_a_day_to_come_is_no_ones_until_then(self):
        with self.clock(9):
            said, tick = self.gate("Renew the domain?", "--from", "2026-10-12")
            self.assertIn("is dated from Mon Oct 12, 12:00 AM: off the person's list until then; carry on meanwhile.", said)
            tick.assert_not_called()
            self.assertEqual(board.waiting_items(self.root), [])
            self.assertIn("1 set aside until a day to come", self.top())
            self.assertIn("has a question for a day to come: Renew the domain?", self.top())
        with self.clock(9, day=12):
            self.assertEqual(self.order(), ["Renew the domain?"])
            self.assertIn("waiting 9 hours", self.top(), "it has waited since its day, not since it was written")

    def test_every_card_opens_one_link_its_own_else_the_live_site(self):
        # R170: one link to open, near what the card is about
        from colony import inbox, pins, serving
        (self.root / "ROADMAP.md").write_text(ROADMAP.replace("- [~] R2 water log", "- [?] R2 water log")
                                              .replace("- [ ] R3", "- [?] R3"))
        live = ["https://box.example.ts.net:8444/"]
        with patch.object(serving, "served", lambda root: [(u, 8700 + i) for i, u in enumerate(live)]), \
                patch.object(serving, "given", lambda url: None):
            with self.clock(9):
                board.mark_ready(self.root, "R2", "The water log is built.", "Add a day on your phone.")
            with self.clock(10):
                board.mark_ready(self.root, "R3", "Reminders are built.", "Run it once: https://plants.example/remind",
                                 link="https://plants.example/remind/new")
            with self.clock(11):
                board.add_gate(self.root, "Which layout: the mock at https://plants.example/mock, or the list?")
            with self.clock(12):
                board.add_gate(self.root, "Keep a week's history?")
            with self.clock(13):
                cards = [inbox.card(x) for x in inbox.stack(board.registry())]
                self.assertEqual(len(cards), 4)
                site = "<a class='go' href='https://box.example.ts.net:8444/' target='_blank' rel='noopener' " \
                       "title='https://box.example.ts.net:8444/'>Open its live site →</a>"
                self.assertIn(site, cards[0], "a sign-off naming no address opens the project's live site")
                self.assertIn("href='https://plants.example/remind/new'", cards[1], "the link its agent gave, over its words'")
                self.assertIn(">Open it →</a>", cards[1])
                self.assertIn("href='https://plants.example/mock'", cards[2], "a decision opens the address it names")
                self.assertNotIn("class='go'", cards[3], "a decision naming nothing has nothing to look at: no link")
                self.assertNotIn("live site", board.opens_line(self.root, "", "Keep a week's history?", decision=True))
                self.assertIn("no link to open", board.opens_line(self.root, "", "Keep a week's history?", decision=True))
                for card in cards[:3]:
                    self.assertEqual(card.count("class='go'"), 1, "one link: its own, or else the live site")
                live.append("https://box.example.ts.net:8445/")
                self.assertIn("&view=library'>Open its links →</a>", inbox.card(inbox.stack(board.registry())[0]),
                              "with several live addresses, its links: the board, not a guess")
                self.assertIn("Its card opens this project's links", board.opens_line(self.root, "", "Add a day."))
                library = board.library_html(0, self.root)
                self.assertIn(">box.example.ts.net:8445</a>", library, "the link board shows its live addresses by themselves")
                self.assertNotIn("Empty, and ready", library)
                del live[:]
                self.assertNotIn("class='go'", inbox.card(inbox.stack(board.registry())[0]), "nothing to open: no link")
                self.assertIn("no link to open", board.opens_line(self.root, "", "Add a day."))
        live[:] = ["https://box.example.ts.net:8444/"]
        with patch.object(serving, "served", lambda root: [(u, 8700) for u in live]):
            said = board.opens_line(self.root, "", "Add a day on your phone.")
            self.assertIn("Its card opens https://box.example.ts.net:8444/, this project's live site", said)
            self.assertIn("--open URL", said, "said as the card is written: a deeper page can be given then")
            self.assertIn("the first address its words name", board.opens_line(self.root, "", "See https://plants.example/x"))
        log = pins.add(self.root, "https://plants.example/log", "Water log", by="agent")
        self.assertEqual(board.link_given(self.root, "water log"), f"pin:{log['id']}", "a Library link by its title")
        self.assertEqual(board.link_given(self.root, "https://plants.example/y"), "https://plants.example/y")
        with self.assertRaises(ValueError) as no:
            board.link_given(self.root, "Calendar")
        self.assertIn("'Water log'", str(no.exception), "what it can take is named")
        # the person's framing: a card points at the thing on the board it is about
        from colony import showcase
        (self.root / "notes").mkdir(exist_ok=True)
        (self.root / "notes" / "blocks.html").write_text("<p>blocks</p>")
        shown = showcase.add(self.root, "Garden layout", "the set, drawn", link="notes/blocks.html")
        with self.clock(14):
            gate = board.add_gate(self.root, "Build the 'built first' set as shown on the page?",
                                  why="The page 'Garden layout' on your board sets out the whole set.")
        card = next(inbox.card(x) for x in inbox.stack(board.registry()) if x["group"][0].get("gate", {}).get("id") == gate["id"])
        self.assertIn("Open “Garden layout” →</a>", card, "named by its title: it opens that entry")
        self.assertIn(f"&amp;s={shown['id']}", card, "opened as that showing, so a comment there attaches to it")
        self.assertIn("“Garden layout” on its board, the first thing on its board",
                      board.opens_line(self.root, "", gate["question"], gate["why"]))
        self.assertEqual(board.link_given(self.root, "Garden layout"), f"entry:{shown['id']}")
        with self.clock(15):
            given = board.add_gate(self.root, "Which watering days?", link=f"pin:{log['id']}")
        card = next(inbox.card(x) for x in inbox.stack(board.registry()) if x["group"][0].get("gate", {}).get("id") == given["id"])
        self.assertIn("href='https://plants.example/log'", card, "the Library link its agent gave")
        self.assertIn("Open “Water log” →", card)

    def test_sign_offs_come_one_by_one_with_their_addresses_and_pictures_one_tap_away(self):
        from colony import inbox
        (self.root / "ROADMAP.md").write_text(ROADMAP.replace("- [~] R2 water log", "- [?] R2 water log")
                                              .replace("- [ ] R3", "- [?] R3"))
        shots = self.root / "notes" / "screens"
        shots.mkdir(parents=True)
        (shots / "home-390.png").write_bytes(b"\x89PNG")
        (shots / "readme.txt").write_text("not a picture")
        with self.clock(9):
            board.mark_ready(self.root, "R2", "The water log is built.",
                             f"Open https://plants.example/log and add a day. Pictures: {self.root.resolve()}/notes/screens/ (home).")
        with self.clock(10):
            board.mark_ready(self.root, "R3", "Reminders are built: https://plants.example/remind (try it). "
                             "Screenshots: notes/screens/home-390.png", "Run it once, then see notes/screens/home-390.png.")
        with self.clock(12):
            stack = inbox.stack(board.registry())
            self.assertEqual([x["keys"] for x in stack], [["verify:R2"], ["verify:R3"]], "each its own card, the older first")
            second = inbox.card(stack[1])
            self.assertIn("Reminders are built: <a href='https://plants.example/remind' target='_blank' rel='noopener'>"
                          "https://plants.example/remind</a> (try it).", second, "an address in what is ready is a link too")
            self.assertNotIn("<a", second.split("data-say='")[1].split("'")[0], "what the player reads stays words")
            self.assertEqual(second.count("<a class='shot'"), 1, "a picture named in what is ready shows on the card, "
                             "and once where To check names it too")
            self.assertIn(">notes/screens/home-390.png</a>", second, "and its path opens")
            page = self.top()
            self.assertEqual(page.count(">https://plants.example/log</a>"), 1, "one already a link is not made one twice")
            self.assertIn("<option value='1' selected>1 of 2 · plants</option>", page)
            self.assertIn("<input name='text' placeholder='Add a note (optional), then either'><span class='both'>", page,
                          "a note goes with either answer: the box above both, naming neither")
            self.assertNotIn("what is wrong", page)
            self.assertIn("ready for your OK · waiting 3 hours", page)
            self.assertIn("<a href='https://plants.example/log' target='_blank' rel='noopener'>https://plants.example/log</a>", page)
            self.assertIn(">notes/screens/</a>", page, "the folder opens, written from the project")
            self.assertEqual(page.count("<a class='shot'"), 1, "its picture is on the card; the text file is not one")
            self.assertIn("home-390.png", page)
            self.assertNotIn("Reminders are built.", page)
            self.assertIn("<a class='shot'", board.needs_you(board.registry()), "the list gains the same")

    def two_cards(self):
        (self.root / "ROADMAP.md").write_text(ROADMAP.replace("- [~] R2 water log", "- [?] R2 water log"))
        with self.clock(9):
            board.add_gate(self.root, "Email or **SMS**?", "R3", "See https://plants.example/x first.",
                           options=["Email", "SMS"], recommended="Email")
        with self.clock(10):
            board.mark_ready(self.root, "R2", "The water log is built.",
                             f"Open it and add a day. Pictures: {self.root.resolve()}/notes/screens/.")

    def test_a_card_is_read_aloud_by_its_play_button_in_its_projects_voice(self):
        # the person's ask (Chat, 2026-11-12; my reading in roadmap/R164.md): ▷ on each Inbox item, in its project's voice
        from colony import inbox, voice
        self.two_cards()
        with self.clock(12):
            gate, ready = inbox.stack(board.registry())
            self.assertEqual(inbox.spoken(gate), "plants, a decision, waiting 3 hours.\n\nAbout R3, reminders.\n\n"
                                                 "Email or SMS? See the link first. The choices: Email, recommended; SMS.",
                             "all the card says: how long it has waited and the item it belongs to as well")
            self.assertEqual(inbox.spoken(ready), "plants, waiting 2 hours.\n\nAbout R2, water log.\n\n"
                                                  "Ready for your OK: The water log is built.\n\n"
                                                  "To check: Open it and add a day. Pictures: screens.",
                             "a sign-off says what it is once; a folder is its name")
            page = self.top()
            self.assertIn("<button type='button' class='inplay' data-p='0' data-name='plants' "
                          f"data-voice='{board.default_voice()}' data-kokoro='0' data-t='i", page)
            self.assertIn("data-say='plants, a decision, waiting 3 hours.\n\nAbout R3, reminders.\n\nEmail or SMS? See the link first.", page)
            self.assertEqual(page.count("class='inplay'"), 1, "one card, one button")
            board.choose_voice(0, self.root, "bf_emma")                  # a voice of its own: that one, not the colony's
            with patch.object(voice, "ready", return_value=True):
                self.assertIn("data-voice='bf_emma' data-kokoro='1'", self.top())
            # a deadline is said after whose it is
            board.add_gate(self.root, "File by Friday?", by=self.at(12) + 3600)
            due = inbox.stack(board.registry())[0]
            self.assertRegex(inbox.spoken(due), r"^plants, a decision, waiting [^\n]+\.\n\nDue [^\n]+\.\n\nFile by Friday\?$")
        self.assertIn("P().read({key: b.dataset.p, name: b.dataset.name, href: '', kvoice: b.dataset.voice", inbox.PLAY,
                      "no page to follow to: the Inbox stays while it is read")

    @unittest.skipUnless(os.environ.get('COLONY_BROWSER_TEST') == '1', 'isolated Chrome/Playwright mounts are needed')
    def test_a_tap_on_a_cards_play_button_reads_it_and_a_second_tap_holds_it(self):
        script = r"""
const {chromium} = require('/opt/colony-test-playwright');
(async () => {
  const browser = await chromium.launch({executablePath: '/opt/colony-test-chrome/chrome',
    headless: true, args: ['--no-sandbox', '--disable-dev-shm-usage', '--autoplay-policy=no-user-gesture-required']});
  const page = await browser.newPage({viewport: {width: 390, height: 844}});
  const base = process.argv[1];
  const assert = (ok, why) => { if (!ok) throw new Error(why); };
  // five seconds of silence, as a clip the player can play
  const n = 40000, wav = Buffer.alloc(44 + n, 0x80);
  wav.write('RIFF', 0); wav.writeUInt32LE(36 + n, 4); wav.write('WAVEfmt ', 8); wav.writeUInt32LE(16, 16); wav.writeUInt16LE(1, 20);
  wav.writeUInt16LE(1, 22); wav.writeUInt32LE(8000, 24); wav.writeUInt32LE(8000, 28); wav.writeUInt16LE(1, 32); wav.writeUInt16LE(8, 34);
  wav.write('data', 36); wav.writeUInt32LE(n, 40);
  const asked = [];
  await page.route('**/voice?**', (route) => { asked.push(new URL(route.request().url()).searchParams);
    route.fulfill({status: 200, contentType: 'audio/wav', body: wav}); });
  await page.goto(base + '/inbox');
  const b = page.locator('.incard .inhead button.inplay');
  // (its 38px thumb area reaches 6px past the head's edge so the drawn icon lines up with it: inside the card is the check)
  const box = await b.boundingBox(), card = await page.locator('.incard').first().boundingBox();
  assert(box.width >= 36 && box.height >= 36, 'a thumb can hit it: ' + JSON.stringify(box));
  assert(box.x + box.width <= card.x + card.width && box.x + box.width <= 390, 'inside the card on a phone: ' + JSON.stringify([box, card]));
  await b.click();
  await page.waitForFunction(() => { const s = window.colonyPlayer.state(); return s.reading && s.playing && !s.paused; });
  const st = await page.evaluate(() => window.colonyPlayer.state());
  assert(st.reading.id === '0|' + await b.getAttribute('data-t'), 'the card is what is read: ' + JSON.stringify(st.reading));
  await page.waitForFunction(() => document.querySelector('button.inplay').dataset.on === 'pause', null, {timeout: 8000});
  assert(asked.length && asked[0].get('v') === 'bf_emma', 'in the voice the project has: ' + asked.map((a) => a.get('v')));
  assert(asked[0].get('t').startsWith('plants, a decision, waiting'), 'whose it is comes first: ' + asked[0].get('t'));
  assert(new URL(page.url()).pathname === '/inbox', 'the Inbox stays where it is: ' + page.url());
  // all of the card is read, to its last words, not its first paragraph alone
  const wait = async (ok, why) => { for (let i = 0; i < 100 && !ok(); i++) await page.waitForTimeout(100); assert(ok(), why); };
  await wait(() => asked.some((a) => a.get('t').trim().endsWith('The choices: Email, recommended; SMS.')), 'its last words are asked for: ' + asked.map((a) => a.get('t')).join(' | '));
  await b.click();
  await page.waitForFunction(() => window.colonyPlayer.state().paused && document.querySelector('button.inplay').dataset.on === 'play');
  await b.click();
  await page.waitForFunction(() => !window.colonyPlayer.state().paused && document.querySelector('button.inplay').dataset.on === 'pause');
  await browser.close();
})().catch(e => { console.error(e); process.exit(1); });
"""
        from colony import voice
        self.two_cards()
        board.choose_voice(0, self.root, "bf_emma")
        patcher = patch.object(voice, "ready", return_value=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        port = self.server()
        result = subprocess.run(['node', '-e', script, f'http://127.0.0.1:{port}'], capture_output=True, text=True, timeout=90)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    @unittest.skipUnless(os.environ.get('COLONY_BROWSER_TEST') == '1', 'isolated Chrome/Playwright mounts are needed')
    def test_a_choice_tapped_on_a_card_brings_the_next_card(self):
        # the answered card stayed, its question gone and its head and foot left, until the page was opened again
        script = r"""
const {chromium} = require('/opt/colony-test-playwright');
(async () => {
  const browser = await chromium.launch({executablePath: '/opt/colony-test-chrome/chrome', headless: true, args: ['--no-sandbox', '--disable-dev-shm-usage']});
  const page = await (await browser.newContext({viewport: {width: 390, height: 797}})).newPage();
  const assert = (ok, why) => { if (!ok) throw new Error(why); };
  await page.goto(process.argv[1] + '/inbox');
  await page.evaluate(() => { window.samePage = true; });
  const first = await page.locator('.incard .inproj').first().textContent();
  const asked = await page.locator('.incard .need b').first().textContent();
  await page.locator('.incard .gatechoices button.choice').first().click();
  await page.waitForFunction(() => { const c = [...document.querySelectorAll('.incard')].find((x) => x.offsetParent);
    const go = c && [...c.querySelectorAll('button')].find((b) => b.textContent.trim() === 'Approve');
    return !!(go && go.offsetParent && c.querySelector('.inhead .muted').textContent.startsWith('ready for your OK')); }, null, {timeout: 4000})
    .catch(() => { throw new Error('the next card, whole, within four seconds of the tap'); });
  assert(await page.evaluate(() => window.samePage === true), 'and with no page load');
  assert(await page.locator('.incard').count() === 1, 'one card');
  assert((await page.locator('.incount').textContent()).startsWith('1 of 1'), 'the count is the stack as it now stands: ' + await page.locator('.incount').textContent());
  assert(first && asked, 'the first card had a name and a question');
  await browser.close();
})().catch(e => { console.error(e); process.exit(1); });
"""
        self.two_cards()
        port = self.server()
        result = subprocess.run(['node', '-e', script, f'http://127.0.0.1:{port}'], capture_output=True, text=True, timeout=120)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    @unittest.skipUnless(os.environ.get('COLONY_BROWSER_TEST') == '1', 'isolated Chrome/Playwright mounts are needed')
    def test_on_a_touch_screen_no_box_is_small_enough_for_the_phone_to_zoom_in_on(self):
        # the person's phone zoomed in as they typed (a box at 15px) and stayed zoomed, so they pinched out by hand
        script = r"""
const {chromium} = require('/opt/colony-test-playwright');
(async () => {
  const browser = await chromium.launch({executablePath: '/opt/colony-test-chrome/chrome', headless: true, args: ['--no-sandbox', '--disable-dev-shm-usage']});
  const base = process.argv[1], small = [];
  for (const touch of [true, false]) {
    const page = await (await browser.newContext({viewport: {width: 390, height: 844}, isMobile: touch, hasTouch: touch})).newPage();
    for (const path of ['/inbox', '/needs-you', '/?p=0', '/settings']) {
      await page.goto(base + path);
      const got = await page.evaluate(() => [...document.querySelectorAll('input, select, textarea')]
        .filter((el) => !['hidden', 'checkbox', 'radio', 'range', 'file', 'submit', 'button'].includes(el.type))
        .map((el) => [el.name || el.className, parseFloat(getComputedStyle(el).fontSize)]));
      if (!got.length) throw new Error('no box to look at on ' + path);
      if (touch) small.push(...got.filter((x) => x[1] < 16).map((x) => path + ' ' + x.join(' ')));
      else if (!got.some((x) => x[1] < 16)) throw new Error('a desktop keeps the page\'s own size: ' + path);
    }
  }
  if (small.length) throw new Error('under 16px on a touch screen: ' + small.join('; '));
  await browser.close();
})().catch(e => { console.error(e); process.exit(1); });
"""
        self.two_cards()
        port = self.server()
        result = subprocess.run(['node', '-e', script, f'http://127.0.0.1:{port}'], capture_output=True, text=True, timeout=120)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    @unittest.skipUnless(os.environ.get('COLONY_BROWSER_TEST') == '1', 'isolated Chrome/Playwright mounts are needed')
    def test_on_a_phone_the_stack_flips_by_its_arrows_and_its_picker_and_an_answer_keeps_the_place(self):
        # R172: the person's ask (Chat, 2026-11-19; my reading in roadmap/R172.md): back and forward through the Inbox,
        # or straight to a card by its number, with the stack still opening on its top card
        script = r"""
const {chromium} = require('/opt/colony-test-playwright');
(async () => {
  const browser = await chromium.launch({executablePath: '/opt/colony-test-chrome/chrome', headless: true, args: ['--no-sandbox', '--disable-dev-shm-usage']});
  const page = await (await browser.newContext({viewport: {width: 360, height: 740}})).newPage();
  const assert = (ok, why) => { if (!ok) throw new Error(why); };
  const base = process.argv[1], asked = async () => (await page.locator('.incard .inhead .muted').textContent());
  const at = () => new URL(page.url()).search;
  await page.goto(base + '/inbox');
  const nav = await page.locator('.innav').boundingBox();
  assert(nav.x + nav.width <= 360 && nav.height < 60, 'the line fits a phone, on one row: ' + JSON.stringify(nav));
  assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), 'no sideways scroll');
  const next = page.locator("a.instep[aria-label='Next card']"), step = await next.boundingBox();
  assert(step.width >= 40 && step.height >= 40, 'a thumb can hit it: ' + JSON.stringify(step));
  assert(await page.locator('.innav .instep.off').count() === 1, 'nothing before the top');
  assert((await page.locator('.incard .need b').first().textContent()).includes('Open on Sundays?'), 'it opens on the top card');
  await next.click();
  await page.waitForURL(/at=2/);
  assert((await page.locator('.incard .need b').first().textContent()).includes('Email or'), 'the second card');
  await page.locator("a.instep[aria-label='Previous card']").click();
  await page.waitForURL((u) => u.search === '');
  assert((await page.locator('.incard .need b').first().textContent()).includes('Open on Sundays?'), 'back to the top');
  await page.selectOption('.inpick select', '3');
  await page.waitForURL(/at=3/);
  assert((await asked()).startsWith('ready for your OK'), 'the picker goes straight to the third: ' + await asked());
  await page.selectOption('.inpick select', '2');
  await page.waitForURL(/at=2/);
  await page.locator('.incard .gatechoices button.choice').first().click();
  await page.waitForFunction(() => document.querySelector('.incard .inhead .muted').textContent.startsWith('ready for your OK'), null, {timeout: 4000})
    .catch(() => { throw new Error('answered: the next card, at the same place'); });
  assert(at() === '?at=2', 'the address keeps the place: ' + page.url());
  assert(await page.locator('.inpick select').inputValue() === '2', 'and so does the picker');
  assert((await page.locator('.inpick select option').count()) === 2, 'of the stack as it now stands');
  await browser.close();
})().catch(e => { console.error(e); process.exit(1); });
"""
        with self.clock(8):
            board.add_gate(self.root, "Open on Sundays?", options=["Yes", "No"])
        self.two_cards()
        port = self.server()
        result = subprocess.run(['node', '-e', script, f'http://127.0.0.1:{port}'], capture_output=True, text=True, timeout=120)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    @unittest.skipUnless(os.environ.get('COLONY_BROWSER_TEST') == '1', 'isolated Chrome/Playwright mounts are needed')
    def test_a_narrow_card_keeps_its_play_button_beside_the_name_and_its_attach_at_the_left(self):
        # on a phone the play button fell to a line of its own under the head, and the reply's + floated mid-row
        script = r"""
const {chromium} = require('/opt/colony-test-playwright');
(async () => {
  const browser = await chromium.launch({executablePath: '/opt/colony-test-chrome/chrome', headless: true, args: ['--no-sandbox', '--disable-dev-shm-usage']});
  const page = await (await browser.newContext({viewport: {width: 300, height: 700}})).newPage();
  const assert = (ok, why) => { if (!ok) throw new Error(why); };
  await page.goto(process.argv[1] + '/inbox');
  const box = (sel) => page.locator(sel).first().boundingBox();
  const name = await box('.incard .inproj'), play = await box('.incard button.inplay'), head = await box('.incard .inhead');
  const words = await box('.incard .inhead .muted');
  assert(words.y > name.y + 10, 'the check needs a head too long for one line: ' + JSON.stringify([name, words]));
  assert(Math.abs((play.y + play.height / 2) - (name.y + name.height / 2)) < 8, 'the play button beside the name: ' + JSON.stringify([name, play]));
  assert(play.x + play.width > head.x + head.width - 4 && play.x > name.x + name.width, 'at the right, clear of the name: ' + JSON.stringify([name, play, head]));
  assert(words.x + words.width <= play.x + 1 || words.y >= play.y + play.height - 12, 'no words under it: ' + JSON.stringify([words, play]));
  const area = await box('.incard form.add textarea'), plus = await box('.incard form.add .attach'), send = await box('.incard form.add button:not(.attach)');
  assert(Math.abs(plus.x - area.x) < 3, 'the + at the left: ' + JSON.stringify([area, plus]));
  assert(Math.abs((send.x + send.width) - (area.x + area.width)) < 3, 'Send at the right: ' + JSON.stringify([area, send]));
  await browser.close();
})().catch(e => { console.error(e); process.exit(1); });
"""
        self.two_cards()
        port = self.server()
        result = subprocess.run(['node', '-e', script, f'http://127.0.0.1:{port}'], capture_output=True, text=True, timeout=120)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    @unittest.skipUnless(os.environ.get('COLONY_BROWSER_TEST') == '1', 'isolated Chrome/Playwright mounts are needed')
    def test_a_reading_the_phone_stopped_is_taken_up_by_one_tap_on_its_own_button(self):
        # with Auto on, the press on a held reading's own button took it up and the click that followed held it again
        script = r"""
const {chromium} = require('/opt/colony-test-playwright');
(async () => {
  const browser = await chromium.launch({executablePath: '/opt/colony-test-chrome/chrome',
    headless: true, args: ['--no-sandbox', '--disable-dev-shm-usage', '--autoplay-policy=no-user-gesture-required']});
  const context = await browser.newContext({viewport: {width: 390, height: 844}});
  const base = process.argv[1];
  const assert = (ok, why) => { if (!ok) throw new Error(why); };
  const n = 240000, wav = Buffer.alloc(44 + n, 0x80);          // half a minute of silence, as a clip
  wav.write('RIFF', 0); wav.writeUInt32LE(36 + n, 4); wav.write('WAVEfmt ', 8); wav.writeUInt32LE(16, 16); wav.writeUInt16LE(1, 20);
  wav.writeUInt16LE(1, 22); wav.writeUInt32LE(8000, 24); wav.writeUInt32LE(8000, 28); wav.writeUInt16LE(1, 32); wav.writeUInt16LE(8, 34);
  wav.write('data', 36); wav.writeUInt32LE(n, 40);
  await context.route('**/voice?**', (route) => route.fulfill({status: 200, contentType: 'audio/wav', body: wav}));
  // each page's sound elements where the check can reach them (the player's, then the silent one), and Auto on
  await context.addInitScript(() => { const A = window.Audio; window.sounds = [];
    window.Audio = function (...x) { const a = new A(...x); window.sounds.push(a); return a; };
    try { localStorage.setItem('aloud', '1'); } catch (e) {} });
  const state = (p) => p.evaluate(() => Object.assign(window.colonyPlayer.state(), {clip: !window.sounds[0].paused, hum: !window.sounds[1].paused}));
  const reading = (p) => p.waitForFunction(() => { const s = window.colonyPlayer.state();
    return s.reading && s.playing && !s.paused && !window.sounds[0].paused && window.sounds[0].currentTime > 0; }, null, {timeout: 10000});
  // what the phone does to a page: stops its sound, with no word from the page
  const phoneStops = (p) => p.evaluate(() => window.sounds.slice(0, 2).forEach((x) => x.pause()));

  const b = await context.newPage();
  await b.goto(base + '/inbox');
  await b.locator('button.inplay').click();
  await reading(b);
  await b.waitForTimeout(700);
  await phoneStops(b);
  await b.waitForFunction(() => { const x = window.colonyPlayer.state(); return x.paused && x.why === 'phone'; });
  await b.locator('button.inplay').click();
  await b.waitForTimeout(600);
  const s = await state(b);
  assert(s.clip && s.playing && !s.paused && s.hum, 'one tap on its button and it reads: ' + JSON.stringify(s));
  await browser.close();
})().catch(e => { console.error(e); process.exit(1); });
"""
        from colony import voice
        self.two_cards()
        patcher = patch.object(voice, "ready", return_value=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        port = self.server()
        result = subprocess.run(['node', '-e', script, f'http://127.0.0.1:{port}'], capture_output=True, text=True, timeout=120)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    @unittest.skipUnless(os.environ.get('COLONY_BROWSER_TEST') == '1', 'isolated Chrome/Playwright mounts are needed')
    def test_what_auto_took_up_before_a_night_away_waits_for_play_on_the_page_opened_next(self):
        # the session kept with a reading left on the phone still wanted last night's replies, and read them by itself
        script = r"""
const {chromium} = require('/opt/colony-test-playwright');
(async () => {
  const browser = await chromium.launch({executablePath: '/opt/colony-test-chrome/chrome', headless: true, args: ['--no-sandbox', '--disable-dev-shm-usage']});
  const context = await browser.newContext({viewport: {width: 390, height: 844}});
  const assert = (ok, why) => { if (!ok) throw new Error(why); };
  // a phone last able to play three hours ago, its reading left held and two replies waiting behind it: one Auto took
  // up as it landed, one a tap on Play asked for
  await context.addInitScript(() => { const ago = Date.now() - 3 * 3600e3; try {
    localStorage.setItem('aloud', '1'); localStorage.setItem('alive', String(ago)); localStorage.setItem('armed', String(ago - 3600e3));
    localStorage.setItem('linenow', JSON.stringify({saved: ago, sounding: false,
      N: {id: '0|TN', p: '0', t: 'TN', name: 'shop', blocks: [{k: 'kN', at: '', text: 'Held.'}], j: 0, piece: 0, seat: 'auto'},
      S: {want: ['0|TN', '0|T2', '0|T3'], play: ['0|T3'], auto: [['0|TN', ago], ['0|T2', ago]], begun: ['0|TN']}})); } catch (e) {} });
  const page = await context.newPage();
  await page.goto(process.argv[1] + '/inbox');
  const want = (await page.evaluate(() => window.colonyPlayer.state())).want;
  assert(!want.includes('0|T2'), 'what Auto took up before the stop is no longer its to read: ' + want);
  assert(want.includes('0|T3'), 'what Play asked for still is: ' + want);
  await browser.close();
})().catch(e => { console.error(e); process.exit(1); });
"""
        self.two_cards()
        port = self.server()
        result = subprocess.run(['node', '-e', script, f'http://127.0.0.1:{port}'], capture_output=True, text=True, timeout=120)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    @unittest.skipUnless(os.environ.get('COLONY_BROWSER_TEST') == '1', 'isolated Chrome/Playwright mounts are needed')
    def test_a_reply_shown_on_screen_stays_in_the_line_until_it_is_heard_skipped_or_cleared(self):
        # g55a5c5c3's rule taken back (the person, Nov 19): replies they came upon on screen, and wanted to hear, left
        # the line; now only hearing, skipping or clearing takes one out
        script = r"""
const {chromium} = require('/opt/colony-test-playwright');
(async () => {
  const browser = await chromium.launch({executablePath: '/opt/colony-test-chrome/chrome', headless: true, args: ['--no-sandbox', '--disable-dev-shm-usage']});
  const assert = (ok, why) => { if (!ok) throw new Error(why); };
  const [base, k] = process.argv.slice(1);
  const context = await browser.newContext({viewport: {width: 390, height: 844}});
  // Auto paused by the person: their own stop, where the rule counted what showed as read
  await context.addInitScript(() => { try { localStorage.setItem('aloud', '1'); localStorage.setItem('alive', String(Date.now()));
    localStorage.setItem('armed', String(Date.now() - 600e3)); localStorage.setItem('autopaused', 'true'); } catch (e) {} });
  const page = await context.newPage();
  await page.goto(base + '/?p=0&view=chat');
  await page.locator(`.say[data-k="${k}"]`).waitFor({timeout: 5000});
  const inLine = () => page.evaluate((k) => fetch('/chat/line').then((r) => r.json()).then((j) => j.line.some((x) => x.b.some(([kk]) => kk === k))), k);
  assert(await inLine(), 'the reply waits in the line');
  await page.waitForTimeout(5500);                     // past the three seconds that once counted it seen
  assert(await page.locator(`.say[data-k="${k}"]`).isVisible(), 'it was on screen all along');
  assert(await inLine(), 'and it still waits to be heard');
  await browser.close();
})().catch(e => { console.error(e); process.exit(1); });
"""
        self.two_cards()
        board.line_since()
        at = time.strftime('%Y-%m-%dT%H:%M:%S.000Z', time.gmtime(time.time() + 2))      # a reply in the line, just landed
        k = f's{at}-0'
        board.append(self.root, 'line.jsonl', {'k': k, 't': at, 'at': at, 'text': 'The water log is built.\n\nOpen it and add a day.'})
        feed = f"<div class='say' data-t='{at}' data-k='{k}' data-at='{at}'><p>The water log is built.</p><p>Open it and add a day.</p></div>"
        port = self.server()
        with patch.object(board, 'chat_feed', return_value=feed):
            result = subprocess.run(['node', '-e', script, f'http://127.0.0.1:{port}', k], capture_output=True, text=True, timeout=120)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        heard = self.root / '.board' / 'heard.jsonl'
        self.assertNotIn('"seen"', heard.read_text() if heard.exists() else '', 'nothing marked seen')


class ReadAloudTest(HoursBase):
    """R173: a play button on every project page, reading it in the project's voice: the board's own page files carry
    it, and a project's own site carries it with one line."""

    server = DailyPageTest.server
    PAGE = ("<!doctype html><html><head><title>Garage</title></head><body><nav>Home · Jobs</nav><main>"
            "<h1>The garage</h1><p>Russ Delgado's Frontier is delinquent. Tap Tried to reach them, then Save.</p>"
            + "<p>" + "After the third try the owner is asked about disposal, and the tries show on the job. " * 5 + "</p>"
            "</main></body></html>")

    def get(self, port, path):
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}") as r:
                return r.status, r.headers.get("Content-Type", ""), r.read().decode()
        except urllib.error.HTTPError as err:
            return err.code, "", err.read().decode()

    def test_the_script_is_served_in_the_projects_voice_and_colour_and_its_page_files_carry_it(self):
        (self.root / "notes").mkdir(exist_ok=True)
        (self.root / "notes" / "story.html").write_text(self.PAGE)
        board.choose_voice(0, self.root, "bf_emma")
        board.project_settings(self.root, {"color": "plum"})
        port = self.server()
        status, kind, js = self.get(port, "/read-aloud.js?n=plants")
        self.assertEqual(status, 200)
        self.assertTrue(kind.startswith("text/javascript"), kind)
        self.assertIn('const VOICE = "bf_emma"', js, "in the voice the project has")
        self.assertIn('FILL = "#6b3f78"', js, "in its colour")
        self.assertIn('NAME = "plants"', js)
        self.assertNotRegex(js, r"@[A-Z]+@", "nothing left unfilled")
        self.assertEqual(self.get(port, "/read-aloud.js?n=nobody")[0], 404)
        self.assertEqual(self.get(port, "/read-aloud.js")[0], 404, "no project, no button")
        status, _, page = self.get(port, "/open?n=plants&f=notes/story.html")
        self.assertEqual(status, 200)
        self.assertIn('<script src="/read-aloud.js?n=plants" defer></script>', page, "a page file carries it by itself")
        self.assertLess(page.index("window.colony={send:"), page.index("/read-aloud.js"), "beside its colony.send")
        board.choose_voice(0, self.root, "")
        self.assertNotIn('"bf_emma"', self.get(port, "/read-aloud.js?n=plants")[2], "a voice changed since is the one")
        self.assertIn("name='read_aloud' value='on' checked", board.settings_page(board.registry()), "on unless turned off")
        self.assertNotIn("window.colonyNoVoice = true;", board.render(board.registry(), 0))
        self.assertIn("const READ = true, POINT = true, BOARD = \"\"", js, "a page file reads and points; its box is its own")
        board.set_setting("read_aloud", "off")                  # the person who doesn't care for the voice
        self.assertIn("const READ = false, POINT = true", self.get(port, "/read-aloud.js?n=plants")[2],
                      "no ▷ on the pages: ⌖ alone")
        board.set_setting("dev_bar", "off")
        self.assertEqual(self.get(port, "/read-aloud.js?n=plants")[2], "/* Read aloud and Point and say are off in Settings. */",
                         "both off: nothing on the pages")
        board.set_setting("dev_bar", "on")
        page = board.render(board.registry(), 0)
        self.assertIn(board.NO_VOICE, page, "and none of the board's play buttons or its player")
        self.assertIn("window.colonyNoVoice = true;", page, "nor Auto, whatever the phone kept")
        board.set_setting("read_aloud", "on")
        self.assertIn("const VOICE", self.get(port, "/read-aloud.js?n=plants")[2])
        before = int(self.get(port, "/read-aloud/count")[2])
        self.assertEqual(self.get(port, "/read-aloud/took")[0], 200)
        self.assertEqual(int(self.get(port, "/read-aloud/count")[2]), before + 1, "a page's ▷ taking the voice is counted")

    two_cards = InboxTest.two_cards

    def test_the_reading_speed_is_the_boards_to_keep_for_every_place_it_reads(self):
        port = self.server()
        self.assertIsNone(board.reading_pace(), "none yet: a device's own stands")
        self.assertIn("let rate = PACES.includes(1) ? 1 : 1;", self.get(port, "/read-aloud.js?n=plants")[2])
        self.assertEqual(self.get(port, "/read-aloud/pace?r=1.5")[0], 200, "a page's ▷ sets it")
        self.assertEqual(board.reading_pace(), 1.5)
        self.assertIn("let rate = PACES.includes(1.5) ? 1.5 : 1;", self.get(port, "/read-aloud.js?n=plants")[2], "and reads at it")
        self.assertEqual(self.get(port, "/read-aloud/pace?r=9")[0], 400, "the four speeds alone")
        self.assertEqual(self.get(port, "/read-aloud/pace")[0], 400)
        self.assertEqual(board.reading_pace(), 1.5)
        board.choose_voice(0, self.root, "bf_emma")
        self.assertEqual(board.reading_pace(), 1.5, "a voice chosen keeps the speed")
        self.assertEqual(board.line(board.projects(board.registry()))["pace"], 1.5, "the line carries it to the player")
        req = urllib.request.Request(f"http://127.0.0.1:{port}/chat/pace", data=b"r=1.25", method="POST",
                                     headers={"Origin": f"http://127.0.0.1:{port}"})
        with urllib.request.urlopen(req) as r:
            self.assertEqual(json.loads(r.read())["pace"], 1.25, "the player's choice, on any device")
        self.assertEqual(board.reading_pace(), 1.25)
        from colony import relay
        self.assertEqual(relay.OWN["/__colony/read-aloud/pace"], "/read-aloud/pace", "an app's bar sets it through the relay")

    @unittest.skipUnless(os.environ.get('COLONY_BROWSER_TEST') == '1', 'isolated Chrome/Playwright mounts are needed')
    def test_a_pages_play_button_holds_the_boards_reading_where_it_is_for_the_person_to_take_up_there(self):
        # the person, Nov 19: the page's ▷ played over the board's player; it should hold it, to carry on from there
        script = r"""
const {chromium} = require('/opt/colony-test-playwright');
(async () => {
  const browser = await chromium.launch({executablePath: '/opt/colony-test-chrome/chrome', headless: true, args: ['--no-sandbox', '--disable-dev-shm-usage']});
  const context = await browser.newContext({viewport: {width: 390, height: 844}});
  const base = process.argv[1];
  const assert = (ok, why) => { if (!ok) throw new Error(why); };
  const n = 240000, wav = Buffer.alloc(44 + n, 0x80);          // half a minute of silence, as a clip
  wav.write('RIFF', 0); wav.writeUInt32LE(36 + n, 4); wav.write('WAVEfmt ', 8); wav.writeUInt32LE(16, 16); wav.writeUInt16LE(1, 20);
  wav.writeUInt16LE(1, 22); wav.writeUInt32LE(8000, 24); wav.writeUInt32LE(8000, 28); wav.writeUInt16LE(1, 32); wav.writeUInt16LE(8, 34);
  wav.write('data', 36); wav.writeUInt32LE(n, 40);
  await context.route('**/voice?**', (route) => route.fulfill({status: 200, contentType: 'audio/wav', body: wav}));
  const board = await context.newPage();
  await board.goto(base + '/inbox');
  await board.locator('.incard .inhead button.inplay').click();
  await board.waitForFunction(() => { const s = window.colonyPlayer.state(); return s.reading && s.playing && !s.paused; }, null, {timeout: 8000});
  const reading = (await board.evaluate(() => window.colonyPlayer.state())).reading.id;
  const page = await context.newPage();
  await page.goto(base + '/open?n=plants&f=notes/story.html');
  await page.locator('button[aria-label^="Bring the bar back"]').click();          // it starts tucked
  await page.locator('button[aria-label^="Read this page aloud"]').click();
  await board.waitForFunction(() => window.colonyPlayer.state().paused, null, {timeout: 6000})
    .catch(() => { throw new Error('the board\'s reading held within six seconds of the page\'s ▷'); });
  const held = await board.evaluate(() => window.colonyPlayer.state());
  assert(held.reading && held.reading.id === reading, 'held where it was: ' + JSON.stringify(held.reading));
  await board.evaluate(() => window.colonyPlayer.hold(false));
  await board.waitForFunction(() => { const s = window.colonyPlayer.state(); return s.playing && !s.paused; }, null, {timeout: 4000});
  assert((await board.evaluate(() => window.colonyPlayer.state())).reading.id === reading, 'taken up from there');
  await browser.close();
})().catch(e => { console.error(e); process.exit(1); });
"""
        from colony import voice
        (self.root / "notes").mkdir(exist_ok=True)
        (self.root / "notes" / "story.html").write_text(self.PAGE)
        self.two_cards()
        patcher = patch.object(voice, "ready", return_value=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        port = self.server()
        result = subprocess.run(['node', '-e', script, f'http://127.0.0.1:{port}'], capture_output=True, text=True, timeout=120)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    @unittest.skipUnless(os.environ.get('COLONY_BROWSER_TEST') == '1', 'isolated Chrome/Playwright mounts are needed')
    def test_on_a_phone_the_bar_moves_and_tucks_reads_at_the_persons_speed_and_points_on_one_tap(self):
        # the person, Nov 19: it covered an app's own tabs; a page read in the voice but not the speed; ⌖ took two taps
        script = r"""
const {chromium} = require('/opt/colony-test-playwright');
(async () => {
  const browser = await chromium.launch({executablePath: '/opt/colony-test-chrome/chrome', headless: true, args: ['--no-sandbox', '--disable-dev-shm-usage']});
  const context = await browser.newContext({viewport: {width: 390, height: 844}, isMobile: true, hasTouch: true});
  const [base, site] = process.argv.slice(1);
  const assert = (ok, why) => { if (!ok) throw new Error(why); };
  const n = 4000, wav = Buffer.alloc(44 + n, 0x80);
  wav.write('RIFF', 0); wav.writeUInt32LE(36 + n, 4); wav.write('WAVEfmt ', 8); wav.writeUInt32LE(16, 16); wav.writeUInt16LE(1, 20);
  wav.writeUInt16LE(1, 22); wav.writeUInt32LE(8000, 24); wav.writeUInt32LE(8000, 28); wav.writeUInt16LE(1, 32); wav.writeUInt16LE(8, 34);
  wav.write('data', 36); wav.writeUInt32LE(n, 40);
  await context.addInitScript(() => {
    // Safari's way with a tap whose hover shows something: no click comes. Taken from the page's own elements here (not
    // the bar's), so one tap has to do without it.
    window.addEventListener('click', (e) => { if (e.isTrusted && !e.composedPath().some((x) => x && x.shadowRoot)) e.stopImmediatePropagation(); }, true);
    const play = HTMLMediaElement.prototype.play;
    HTMLMediaElement.prototype.play = function () { window.lastAudio = this; (window.rates = window.rates || []).push(this.playbackRate); return play.call(this); };
  });
  await context.route(base + '/voice?**', (route) => route.fulfill({status: 200, contentType: 'audio/wav', body: wav}));
  const page = await context.newPage(), cdp = await context.newCDPSession(page);
  const drag = async (x0, y0, x1, y1) => {
    await cdp.send('Input.dispatchTouchEvent', {type: 'touchStart', touchPoints: [{x: x0, y: y0}]});
    for (let k = 1; k <= 10; k++)
      await cdp.send('Input.dispatchTouchEvent', {type: 'touchMove', touchPoints: [{x: x0 + (x1 - x0) * k / 10, y: y0 + (y1 - y0) * k / 10}]});
    await cdp.send('Input.dispatchTouchEvent', {type: 'touchEnd', touchPoints: []});
    await page.waitForTimeout(400);
  };
  const b = page.locator('button[aria-label^="Read this page aloud"]'), tab = page.locator('button[aria-label^="Bring the bar back"]');
  const mid = (q) => [q.x + q.width / 2, q.y + q.height / 2];
  // a page starts with the bar tucked, as a tab at the bottom right, the page's own buttons uncovered
  await page.goto(site + '/story'); await tab.waitFor({timeout: 5000});
  let q = await tab.boundingBox();
  const [W, H] = await page.evaluate(() => [innerWidth, innerHeight]);       // the page's own (this one has no viewport tag)
  assert(Math.abs(q.x + q.width - W) < 2 && q.y > H - 120 && !(await b.isVisible()), 'it starts tucked at the bottom right: ' + JSON.stringify([q, W, H]));
  await tab.tap(); await page.waitForTimeout(400); q = await b.boundingBox();
  assert(q && q.x + q.width <= W - 8 && q.y > H / 2, 'a tap brings it out: ' + JSON.stringify(q));
  // dragged to the left, a third of the way down: it keeps to the left side, where it was let go
  await drag(...mid(q), 120, 300); q = await b.boundingBox();
  assert(Math.abs(q.x - 16) < 3 && q.y > 240 && q.y < 320, 'moved to the left side, where it was let go: ' + JSON.stringify(q));
  assert((await b.getAttribute('aria-pressed')) !== 'true' && !(await page.evaluate(() => window.rates)), 'a drag plays nothing');
  // the next page: tucked again, at that side and height, and out there at a tap
  await page.reload(); await tab.waitFor(); await page.waitForTimeout(200);
  const at = await tab.boundingBox();
  assert(Math.abs(at.x) < 2 && Math.abs(at.y - q.y) < 16, 'the next page starts tucked, at the side and height it was left at: ' + JSON.stringify([q, at]));
  await tab.tap(); await page.waitForTimeout(400);
  const kept = await b.boundingBox();
  assert(Math.abs(kept.x - q.x) < 2 && Math.abs(kept.y - q.y) < 2, 'and comes out there: ' + JSON.stringify([q, kept]));
  // pushed past the edge: tucked there as a small tab with a grip, no ▷ showing; slid along the edge it stays a tab;
  // a tap on it brings the bar back, playing nothing
  await drag(...mid(kept), 1, kept.y + 26); q = await tab.boundingBox();
  assert(q && Math.abs(q.x) < 2 && q.width <= 28, 'tucked at the left edge as a tab: ' + JSON.stringify(q));
  assert(!(await b.isVisible()), 'no ▷ showing');
  await drag(...mid(q), 14, 520); q = await tab.boundingBox();
  assert(q && Math.abs(q.x) < 2 && q.y > 470 && q.y < 540, 'slid down its edge, still a tab: ' + JSON.stringify(q));
  await tab.tap(); await page.waitForTimeout(400); q = await b.boundingBox();
  assert(q && Math.abs(q.x - 16) < 3, 'a tap on the tab brings it back: ' + JSON.stringify(q));
  assert((await b.getAttribute('aria-pressed')) !== 'true' && !(await page.evaluate(() => window.rates)), 'and plays nothing');
  // read at the person's speed, kept by the board; its own button goes to the next speed, at once, and the board keeps it
  await b.tap();
  await page.waitForFunction(() => window.rates && window.rates.length, null, {timeout: 5000});
  assert((await page.evaluate(() => window.rates[0])) === 1.75, "at the board's 1.5×, which plays a quarter faster: " + await page.evaluate(() => window.rates));
  const speed = page.locator('button[aria-label^="Reading speed"]');
  assert((await speed.textContent()) === '1.5×', 'the speed shows on its player: ' + await speed.textContent());
  await speed.tap();
  assert((await speed.textContent()) === '1.75×', 'a tap goes to the next speed');
  assert((await page.evaluate(() => window.lastAudio.playbackRate)) === 2, 'at once, on what is playing');
  await page.locator('button[aria-label^="Stop and hide"]').tap();
  // the board's own player takes up the speed set there, as it looks at the line
  const boardPage = await context.newPage();
  await boardPage.goto(base + '/inbox');
  await boardPage.waitForFunction(() => localStorage.getItem('pace') === '1.75', null, {timeout: 8000})
    .catch(() => { throw new Error("the board's player took up the page's speed"); });
  await boardPage.close();
  // ⌖ on a page file: one tap on a thing opens its box, with no click from the page; a tap on another points again
  const file = await context.newPage();
  await file.goto(base + '/open?n=plants&f=notes/story.html');
  await file.locator('button[aria-label^="Bring the bar back"]').tap();
  await file.locator('button.aim').tap();
  await file.locator('main h1').tap();
  await file.locator('.box.open textarea').waitFor({timeout: 3000}).catch(() => { throw new Error('one tap opens the box'); });
  assert((await file.locator('.box .what').textContent()).includes('The garage'), 'about the thing tapped: ' + await file.locator('.box .what').textContent());
  await file.locator('.box textarea').fill('bigger');
  await file.locator('main p').first().tap();
  assert((await file.locator('.box .what').textContent()).includes('Russ Delgado'), 'a tap outside the box points again: ' + await file.locator('.box .what').textContent());
  assert((await file.locator('.box textarea').inputValue()) === 'bigger', 'and the box keeps the words');
  await file.locator('.box button.send').tap();
  await file.locator('.box.open').waitFor({state: 'detached', timeout: 5000}).catch(() => { throw new Error('sent: the box closes'); });
  await browser.close();
})().catch(e => { console.error(e); process.exit(1); });
"""
        from colony import voice
        (self.root / "notes").mkdir(exist_ok=True)
        (self.root / "notes" / "story.html").write_text(self.PAGE)
        board.reading_pace(1.5)
        patcher = patch.object(voice, "ready", return_value=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        port = self.server()
        body = self.PAGE.replace("<title>", f'<script src="http://127.0.0.1:{port}/read-aloud.js?n=plants" defer></script><title>').encode()

        class Site(BaseHTTPRequestHandler):           # a project's own server, on a port of its own
            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass
        site = ThreadingHTTPServer(("127.0.0.1", 0), Site)
        threading.Thread(target=site.serve_forever, daemon=True).start()
        self.addCleanup(site.server_close)
        self.addCleanup(site.shutdown)
        result = subprocess.run(['node', '-e', script, f'http://127.0.0.1:{port}', f'http://127.0.0.1:{site.server_address[1]}'],
                                capture_output=True, text=True, timeout=120)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(board.reading_pace(), 1.75, "the board keeps the speed the page's button chose")
        self.assertTrue(any("bigger" in n["text"] for n in board.notes(self.root)), "the words reached the agent")

    @unittest.skipUnless(os.environ.get('COLONY_BROWSER_TEST') == '1', 'isolated Chrome/Playwright mounts are needed')
    def test_on_a_phone_the_button_sits_at_the_bottom_right_and_reads_the_page_in_the_projects_voice(self):
        script = r"""
const {chromium} = require('/opt/colony-test-playwright');
(async () => {
  const browser = await chromium.launch({executablePath: '/opt/colony-test-chrome/chrome', headless: true, args: ['--no-sandbox', '--disable-dev-shm-usage']});
  const context = await browser.newContext({viewport: {width: 390, height: 844}});
  const [base, site] = process.argv.slice(1);
  const assert = (ok, why) => { if (!ok) throw new Error(why); };
  const n = 4000, wav = Buffer.alloc(44 + n, 0x80);          // half a second of silence, as a clip
  wav.write('RIFF', 0); wav.writeUInt32LE(36 + n, 4); wav.write('WAVEfmt ', 8); wav.writeUInt32LE(16, 16); wav.writeUInt16LE(1, 20);
  wav.writeUInt16LE(1, 22); wav.writeUInt32LE(8000, 24); wav.writeUInt32LE(8000, 28); wav.writeUInt16LE(1, 32); wav.writeUInt16LE(8, 34);
  wav.write('data', 36); wav.writeUInt32LE(n, 40);
  for (const [where, from] of [['a page file the board serves', base + '/open?n=plants&f=notes/story.html'], ['a project\'s own site', site + '/story']]) {
    const page = await context.newPage(), asked = [];
    await page.route(base + '/voice?**', (route) => { const u = new URL(route.request().url());
      if (!u.searchParams.get('pre')) asked.push(u.searchParams); route.fulfill({status: 200, contentType: 'audio/wav', body: wav}); });
    await page.goto(from);
    const b = page.locator('button[aria-label^="Read this page aloud"]'), tab = page.locator('button[aria-label^="Bring the bar back"]');
    await tab.waitFor({timeout: 5000}).catch(() => { throw new Error(where + ': no bar'); });
    await tab.click();                                                     // it starts tucked
    await b.waitFor({timeout: 5000}).catch(() => { throw new Error(where + ': no button'); });
    await page.waitForTimeout(400);                                        // out of its slide
    const box = await b.boundingBox();
    assert(box.width >= 44 && box.height >= 44, where + ': a thumb can hit it: ' + JSON.stringify(box));
    assert(box.x > 390 / 2 && box.x + box.width <= 390 - 8 && box.y > 844 / 2 && box.y + box.height <= 844 - 8,
      where + ': at the bottom right, inside the screen: ' + JSON.stringify(box));
    assert((await b.getAttribute('aria-label')) === 'Read this page aloud in plants’s voice', where + ': ' + await b.getAttribute('aria-label'));
    await b.click();
    for (let k = 0; k < 50 && !asked.length; k++) await page.waitForTimeout(100);
    assert(asked.length, where + ': the board was asked for its voice');
    assert(asked[0].get('v') === 'bf_emma', where + ': in the project\'s voice: ' + asked[0].get('v'));
    assert(asked[0].get('t').startsWith('The garage. Russ Delgado'), where + ': the page from the top of its main part: ' + asked[0].get('t'));
    assert(!asked[0].get('t').includes('Home'), where + ': its menu left out');
    assert((await b.getAttribute('aria-pressed')) === 'true', where + ': playing');
    const next = page.locator('button[aria-label="Next part"]'), back = page.locator('button[aria-label="Back a part"]');
    assert(await next.isVisible() && await back.isVisible(), where + ': the player beside it while it reads');
    await b.click();
    assert((await b.getAttribute('aria-pressed')) === 'false', where + ': a second tap holds it');
    assert(await next.isVisible(), where + ': held, the player stays');
    await page.locator('button[aria-label^="Stop and hide"]').click();
    await page.waitForTimeout(400);
    let q = await tab.boundingBox();
    assert(q && Math.abs(q.x + q.width - 390) < 2 && q.width <= 28, where + ': ✕ tucks it to the edge as a small tab: ' + JSON.stringify(q));
    assert(!(await b.isVisible()) && !(await next.isVisible()), where + ': ▷ and the player with it, none of them showing');
    await tab.click();                                                     // a tap on the tab
    await page.waitForTimeout(400); q = await b.boundingBox();
    assert(q.x + q.width <= 390 - 8 && q.x > 390 / 2, where + ': brings it back: ' + JSON.stringify(q));
    assert((await b.getAttribute('aria-pressed')) === 'false', where + ': and plays nothing');
    // ✕ while it reads: silent at once, and nothing more is asked for (the person closed it mid-play and it went on)
    await page.goto(from); await tab.click(); await b.click();
    for (let k = 0; k < 50 && asked.length < 2; k++) await page.waitForTimeout(100);
    await page.locator('button[aria-label^="Stop and hide"]').click();
    const then = asked.length; await page.waitForTimeout(1500);
    assert(asked.length === then, where + ': ✕ mid-play asks for nothing more: ' + then + ' then ' + asked.length);
    await page.close();
  }
  await browser.close();
})().catch(e => { console.error(e); process.exit(1); });
"""
        from colony import voice
        (self.root / "notes").mkdir(exist_ok=True)
        (self.root / "notes" / "story.html").write_text(self.PAGE)
        board.choose_voice(0, self.root, "bf_emma")
        patcher = patch.object(voice, "ready", return_value=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        port = self.server()
        line = f'<script src="http://127.0.0.1:{port}/read-aloud.js?n=plants" defer></script>'
        body = self.PAGE.replace("<title>", line + "<title>").encode()

        class Site(BaseHTTPRequestHandler):           # a project's own server, on a port of its own
            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass
        site = ThreadingHTTPServer(("127.0.0.1", 0), Site)
        threading.Thread(target=site.serve_forever, daemon=True).start()
        self.addCleanup(site.server_close)
        self.addCleanup(site.shutdown)
        result = subprocess.run(['node', '-e', script, f'http://127.0.0.1:{port}', f'http://127.0.0.1:{site.server_address[1]}'],
                                capture_output=True, text=True, timeout=120)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


class PhonePageTest(HoursBase):
    """The board laid out for a phone first (the design review of the person's board, 2026-10-19): what changed since
    their last look, dated and capped, with nothing to clear; long records folded;
    what each project is at; questions first; no furniture or empty sections; nothing that clears a decision under a
    thumb."""

    NUM = re.compile(r"<span class='num'>(\d+)</span> <b>([^<]+)</b>")

    def commit_at(self, msg, t):
        env = dict(os.environ, GIT_AUTHOR_DATE=f"@{int(t)}", GIT_COMMITTER_DATE=f"@{int(t)}")
        self.git("add", "-A")
        subprocess.run(["git", "-C", str(self.root), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", msg,
                        "--allow-empty"], capture_output=True, env=env)

    def shop(self):
        shop = Path(self.tmp.name) / "shop"
        shop.mkdir()
        (shop / "ROADMAP.md").write_text(ROADMAP)
        board.track(shop)
        return shop

    def test_what_changed_starts_from_the_last_look_and_shows_the_newest_few_dated_with_the_rest_counted(self):
        with self.clock(18, day=6):
            board.render(board.registry(), 0)                      # Tuesday evening, the person looks at the project
        for k in range(12):
            self.commit_at(f"step {k:02d}", self.at(9, k, day=7))
        (self.root / "ROADMAP.md").write_text(ROADMAP.replace("[~] R2", "[x] R2"))
        self.commit_at("R2 water log keeps a year", self.at(10, day=7))
        with self.clock(14):
            board.add_gate(self.root, "Which reminders first?", "R3")
            page, again = board.render(board.registry(), 0), board.render(board.registry(), 0)
            today = board.render(board.registry(), 0)
        cut = lambda p: p.split("Since you were last here")[1].split("</div>")[0]
        since = cut(page)
        self.assertTrue(since.startswith(" · Oct 6</h2>"), "since their last look, on Tuesday")
        self.assertEqual(len(re.findall(r"<span class='when'>[^<]+</span>", since)), board.SINCE_SHOWN, "the newest few, each dated")
        self.assertIn("<b>doing → done</b>", since)
        self.assertIn("gate opened: Which reminders first?", since)
        self.assertIn("step 11", since)
        self.assertNotIn("step 05", since, "older commits are counted, not listed")
        self.assertIn("view=roadmap#history'>13 commits</a>", since, "how much in all, pointing to where it lives")
        self.assertEqual(cut(again), since, "a second look the same day reads the same")
        self.assertNotIn("/seen", page, "nothing to clear: it starts from their last look by itself")
        self.assertEqual(cut(today), since, "one record of their looks: the page reads the same")
        with self.clock(9, day=8):
            self.assertNotIn("Since you were last here", board.render(board.registry(), 0),
                             "the day turned: nothing since Wednesday's look, so no section")

    def test_the_roadmap_tabs_long_records_fold_behind_their_counts_with_the_newest_ten_then_all(self):
        for k in range(14):
            with self.clock(12, k):
                board.append(self.root, "messages.jsonl", {"at": board.now(), "to": "console", "text": f"message {k:02d}"})
        with self.clock(13):
            page = board.render(board.registry(), 0, "roadmap")
            whole = board.render(board.registry(), 0, "roadmap", "messages")
        n = 14 + sum(1 for x in board.notes(self.root) if not x["anchor"])
        head, fold = page.split("id='messages'", 1)
        self.assertTrue(head.endswith("<details class='card fold' "), "folded until opened")
        self.assertIn(f"<h3>Messages</h3><span class='muted'>{n} · ", fold)
        fold = fold.split("</details>")[0]
        self.assertEqual(fold.count("<div class='note'>"), board.FOLD_SHOWN, "opened, the newest ten")
        shown = re.findall(r"message (\d\d)", fold)
        self.assertEqual(shown, sorted(shown, reverse=True), "newest first")
        self.assertIn(f"&all=messages#messages'>Show all {n} →", fold)
        self.assertEqual(whole.split("id='messages' open>")[1].split("</details>")[0].count("<div class='note'>"), n,
                         "all of it, when asked for")
        self.assertIn("<h3>History</h3>", page)
        self.assertNotIn("Mail with other projects", page, "no mail, no section")

    def test_on_a_phone_the_row_opens_on_its_own_chip_in_the_boards_order_led_by_what_needs_you(self):
        shop = self.shop()
        with self.clock(14):
            board.add_gate(shop, "Open on Sundays?")
        board.woke(self.root)                  # plants went to work last: it leads, though shop has something waiting
        with self.clock(14):
            side, page = board.sidebar(board.registry(), 1), board.render(board.registry(), 1)
            needs = board.needs_page(board.registry())
        self.assertLess(side.index(">plants<"), side.index(">shop<"), "the board's order: what last went to work first")
        # the front page's link is no project: a bar of its own above the row of projects, which scrolls without it;
        # the count of what waits is on a chip of its own ahead of the projects, opening onto all of it
        top, row = side.split("<div class='navrow'>")
        self.assertIn("<a class='proj home' href='/'>", top)
        self.assertNotIn("badge", top)
        self.assertNotIn("proj home", row)
        self.assertIn("id='badge-all' class='badge gate' title='waiting on you, in every project'>1</span>", row)
        self.assertIn("<div class='navfoot'><a class='needsbtn' id='needs-chip' href='/inbox' title='Needs you'>", row,
                      "the first of the links: on a phone, the first icon on the front page's bar")
        self.assertIn("<a class='proj home on' href='/'>", board.home_page(board.registry()), "lit on the front page")
        self.assertIn("Open on Sundays?", needs)
        self.assertIn("class='needsbtn on' id='needs-chip'", needs, "lit on its own page")
        self.assertIn("keepCurrent(document.getElementById('needs'), '/needs')", needs)
        self.assertIn(board.CHIPS, page, "a page opens with its own chip in view")
        board.answer_gate(shop, board.gates(shop)[0]["id"], "yes", tell=False)
        with self.clock(14):
            self.assertIn("id='needs-chip' href='/inbox' title='Needs you' hidden>", board.sidebar(board.registry(), 1), "nothing waiting: none")
        self.assertIn("{passive: true, capture: true}", board.CHAT, "a scroll inside the floating Needs you holds off the chat's redraw")
        self.assertIn("if (d && !d.scrollTop) d.scrollTop = top;", board.CHAT, "and, redrawn, it stays where it was read to")
        self.assertIn(f"<link rel='stylesheet' href='/static/board.css?v={board.css_version()}'>", page, "styling, fetched once")
        self.assertIn("nav .navrow { flex:1; min-width:0; display:flex", board.CSS, "the boxes scroll beside the list button (R135)")

    def test_a_chats_needs_you_floats_on_top_of_the_player_and_box(self):
        # the keyboard up, the cursor of the box being typed in is re-seated: a phone draws it a line off until a letter
        self.assertIn("on(document, 'focusin', () => { reseat(); setTimeout(reseat, 450); setTimeout(reseat, 900); });", board.player_js())
        self.assertIn("on(window.visualViewport, 'resize', reseat)", board.player_js())
        # the person: "Needs you hides behind the player ... put needs you as a floating area ... prioritized to be on
        # the top of the stack": it sits on whatever is below it (the player, the box, or beside the player's ♪)
        self.assertIn(".chat details.needs { position:fixed", board.CSS)
        self.assertIn("bottom:calc(var(--stk, 64px) + 4px)", board.CSS)
        self.assertIn("html.cpsmall .chat details.needs:not([open]) { right:calc(var(--pillw, 54px) + 18px) }", board.CSS,
                      "folded to its line, beside the pill, however wide")
        self.assertIn("html.cpsmall .chat details.needs[open] { bottom:calc(var(--stko, 64px) + 4px)", board.CSS,
                      "open, the full width above the pill: beside a wide one it was left half the screen")
        self.assertIn("'--stko', Math.round(lift + bar.offsetHeight)", board.PLAYER)
        self.assertIn("'--stk', Math.round(lift + (mini ? 8 : bar.offsetHeight))", board.PLAYER, "on the player, or on the box where it is shut")
        # an answer typed in it: the keyboard parts the visible part from the page, which hid it and took the typing
        # (the person: "if I tap it it immediately ejects focus and I can't type anything"); it stays, at the top
        self.assertIn("nd.contains(document.activeElement) && document.activeElement.matches('textarea, input')", board.PLAYER)
        self.assertLess(board.CSS.index("html.apart .chat details.needs"), board.CSS.index("html.answering .chat details.needs { display:block"))
        self.assertIn("on(document, 'focusin', soon)", board.PLAYER)
        # what the page changes on a part (opened, placed, a ▷ marked resting) doesn't make the chat's update swap it:
        # an open Needs you was replaced at each update, a tap on it lost (the person: "really finagling now")
        self.assertIn('''.replace(/ open=""/g, '')''', board.CHAT)
        self.assertIn('''.replace(/ data-on="play"| data-p="false"/g, '')''', board.CHAT)
        self.assertIn("const same = have.get(as(n.outerHTML))", board.CHAT)
        # a bounce past the end parts the two by just the overshoot (the phone's log: 52px off, 52px past the end): the
        # tabs and what floats stay put (the person: "the bottom menu disappearing for a frame and the floating menus ...
        # adjusting to the bottom for that moment")
        over = "const over = Math.max(0, scrollY + innerHeight - document.body.scrollHeight) + Math.min(0, scrollY);"
        self.assertIn(over, board.PLAYER)
        self.assertIn("Math.abs(v.offsetTop - over) < 2", board.PLAYER)
        self.assertIn(over, board.BAR)
        self.assertIn("vv.offsetTop - over + vv.height - base", board.BAR)

    def test_text_only_holds_for_whatever_auto_reads_and_at_once(self):
        # the person: "when I select text, only it actually continues to do audio and text": a reading begun aloud, or
        # taken up again (All projects, a project kept), kept the sound it started with
        self.assertIn("N.silent = !N.tapped && aloud() && mode() === 'text';", board.PLAYER, "each part asks, not the reading's start")
        self.assertEqual(len(re.findall(r"N\.silent = (?!=)", board.PLAYER)), 1, "no reading carries a choice of its own")
        self.assertIn("if (!N.silent) hush(); begin(N.j, N.piece); }", board.PLAYER, "chosen mid-reading: at once")
        # and the silent element follows: Text only keeps none for Auto, sound again takes it up within the tap
        self.assertIn("if (view) view.mark(); heed(); humSync('a mode chosen'); },", board.PLAYER, "a mode chosen")
        self.assertIn("changed(); heed(); look(); }\n", board.PLAYER, "Auto turned on")
        # a reply tapped ▷ on is read aloud whatever Auto's mode; what the line reads (Play, a row, Auto) follows Auto's
        direct = board.PLAYER.split("    read(v, secs) {", 1)[1].split("    // a chat's seen:", 1)[0]
        self.assertIn("blocks: secs.map((x) => ({k: x.k, at: x.at, text: x.text})), j: 0, piece: 0,", direct)
        self.assertIn("tapped: true, seat: 'chat'", direct)
        self.assertIn("seat: S && S.auto.has(i) && !S.play.has(i) ? 'auto' : 'line'", board.PLAYER)

    def test_a_reading_goes_on_with_next_and_text_only_waits_for_it(self):
        # the person: "text only ... duration ... pretty arbitrary ... a big next arrow button that pops up over the
        # message", "beneficial for audio as well", "point to the right ... forward momentum"
        self.assertNotIn("n / 200 * 60000", board.PLAYER, "no reading time reckoned from length")
        # one way on, in the player's bar, with Auto's ring (the person: "since it's completely related to the Auto
        # should be outline play animation ... be over the next button"): ⏭ and a floating Next were the same move; in
        # the line it goes on a part (R151: the prose between a reply's runs of commands), past the last to the next
        # reply, its glyph the lock screen's (R123), the part stepped past counted skipped; ⏮ beside ❚❚ goes back
        self.assertIn("<button type='button' class='cpnext' aria-label='Next part'>\" + PICON.skip", board.PLAYER)
        self.assertIn("<button type='button' class='cpbefore' aria-label='Back a part'>\" + PICON.back", board.PLAYER)
        self.assertNotIn("cpskip", board.PLAYER)
        self.assertIn("markParts(N, [s.k], 'skipped');", board.PLAYER)
        self.assertIn("['previoustrack', () => previous()]", board.PLAYER)
        self.assertNotIn("PICON.check", board.PLAYER, "no ✓ on the last: ⏭ is always the way on")
        self.assertNotIn(".cpnext::before", board.CSS, "Skip is plain: no rainbow ring for Auto")
        self.assertNotIn(".cphold::before", board.CSS)
        self.assertIn("next", board.ICONS)
        # the page goes on with what is read wherever follow is on (R161): the chat keeps no wait after a touch
        self.assertNotIn("mayFollow", board.CHAT); self.assertIn("const follow = P.following();", board.CHAT)

    def test_each_question_in_a_chats_needs_you_can_be_read_aloud(self):
        # the person: "a small play button in the needs you box questions by each individual question heading"
        g = {"question": "Which one?", "why": "See http://host.ts.net:8801/ or work/out/renders/ first.",
             "options": ["A", "B"], "recommended": "B"}
        self.assertEqual(board.gate_spoken(g), "Which one? See the link or renders first. The choices: A; B, recommended.")
        self.assertEqual(board.gate_spoken({"question": "Go?", "default": "it goes"}), "Go? Its default: it goes.")
        # all its card puts to the person, not its first paragraph alone: each point, and the last exchange on it
        pts = {"question": "Which do you accept?", "why": "They shape the plan.",
               "points": [{"id": "P1", "text": "Run it as a job."}, {"id": "P2", "text": "Prove it small."}]}
        self.assertEqual(board.gate_spoken(pts), "Which do you accept? They shape the plan.\n\n2 points, each to accept or reject."
                         "\n\nP1: Run it as a job.\n\nP2: Prove it small.\n\nAccepting a change allows one checking round.")
        first = board.add_gate(self.root, "Clay or plastic?")
        board.add_note(self.root, {"gate": first["id"], "asked": "Which dries faster?\nAttached: /tmp/pot.png"}, "…", author="person")
        again = board.add_gate(self.root, "Clay or plastic, then?", reframes=first["id"], told="Clay dries faster.",
                               options=["Clay", "Plastic"], default="Clay")
        self.assertEqual(board.gate_spoken(again, self.root), "You asked: Which dries faster?\n\nAnswer: Clay dries faster.\n\n"
                         "Clay or plastic, then? The choices: Clay, recommended; Plastic.")
        self.assertEqual(board.gate_spoken(again), "Clay or plastic, then? The choices: Clay, recommended; Plastic.")
        self.assertIn("const np = ev.target.closest('button.needplay');", board.CHAT)

    def test_the_end_of_a_chat_clears_what_floats_over_it(self):
        # the person: "the send now button and the status line at the bottom of the chat ... hide underneath"
        self.assertIn("body .chat { padding-bottom:calc(12px + var(--room, 0px)) }", board.CSS)
        self.assertNotIn("body.cpon .chat { padding-bottom", board.CSS, "the player's room alone no longer wins over the box's")
        self.assertIn("'--room', ((gc.hidden || gcTyping ? 0 : gc.offsetHeight) + (bar.hidden ? 0 : bar.offsetHeight)) + 'px')", board.PLAYER)
        # a phone's bounce at the end hides what floats a moment: the room kept for it stays, and there is no bounce
        self.assertIn("ndh = !ns ? 0 : ns.offsetHeight ? ns.offsetHeight + 28 : ndh;", board.PLAYER)
        self.assertIn("html.atend, html.atend body { overscroll-behavior-y:none }", board.CSS)

    def test_the_status_says_what_the_project_is_at_never_its_consoles_spinner_or_footer(self):
        console.snapshot = lambda root, lines=6, name=None: {
            "state": "idle", "lines": ["⏵⏵ bypass permissions on (shift+tab to cycle)"],
            "activity": {"line": "Sautéed for 15s", "agents": []}}
        with self.clock(14):
            page = board.render(board.registry(), 0)
        status = page.split("class='status'")[1].split("</a>")[0]
        self.assertIn("· R2 water log", status)
        self.assertIn("Nothing waits on you.", status)
        self.assertIn("idle · R2 water log", page, "the project's line in the list says it too")
        for noise in ("Sautéed", "bypass permissions", " new</span>"):
            self.assertNotIn(noise, page)

    def test_a_console_question_leads_with_its_question_and_folds_the_turn_as_prose(self):
        text = ("Suite passes. Committing R57 to a parked branch now.\n\n"
                "- **Where it is:** the build is on `park/ended-here`.\n- **What it lacks:** a review.\n\n"
                + "It ran clean twice. " * 20
                + "\n\nMy question from before is still open: is there a version of this you'd want to play yourself?")
        with self.clock(14):
            board.record_ask(self.root, "t1", text)
            row = board.waiting_html(0, self.root)
        self.assertIn("<p><b>My question from before is still open: is there a version of this you&#x27;d want to play "
                      "yourself?</b></p>", row)
        self.assertLess(row.index("want to play yourself?</b>"), row.index("<details class='full' open><summary>Full message</summary>"),
                        "the turn shows open beneath its question, which can lean on it")
        full = row.split("<summary>Full message</summary>")[1]
        self.assertIn("<li><strong>Where it is:</strong> the build is on <code>park/ended-here</code>.</li>", full)
        self.assertNotIn("**", row)
        self.assertLess(row.index("Full message"), row.index("action='/clear'"), "clearing it sits at its foot")
        with self.clock(14, 5):
            board.record_ask(self.root, "t2", "Export is done. Which format do you want?")
            row = board.waiting_html(0, self.root)
        self.assertIn("<p>Export is done. Which format do you want?</p>", row, "a short turn shows whole")
        with self.clock(14, 10):
            board.record_ask(self.root, "t3", "Can you [run the check](/voice/check)? Not [this](javascript:x) or [that](//evil.example).")
            row = board.waiting_html(0, self.root)
        self.assertIn("<a href='/voice/check'>run the check</a>", row, "a link to a board page is one tap")
        self.assertNotIn("href='javascript", row)
        self.assertNotIn("href='//", row)
        self.assertNotIn("Full message", row)

    def test_no_furniture_or_empty_sections_waiting_before_pinned_and_showcase_once_it_has_shown_something(self):
        with self.clock(14, day=6):
            board.render(board.registry(), 0)                      # a look yesterday: nothing has changed since
        with self.clock(14):
            page = board.render(board.registry(), 0)
        self.assertIn("data-lazy='/project/settings?p=0'><summary>Settings</summary>", page, "its settings, made as they open")
        panel = board.settings_panel(0, self.root)
        remote = panel.index("Remote Control: on")
        self.assertLess(remote, panel.index("<div class='dangers'>"), "how it is reached is one of its settings")
        self.assertEqual(panel.count("Remote Control: on"), 1)
        self.assertNotIn("Remote Control: on", page, "folded away, not made with every page")
        for empty in ("<h2>Library</h2>", "Nothing pinned yet", "Since you were last here", "Nothing is waiting on you",
                      ">Showcase<", "Completed versions"):
            self.assertNotIn(empty, page)
        self.assertIn("<section id='waitingbox' hidden>", page, "out of the way, and back by itself when something waits")
        self.assertIn("href='/pins/add?n=plants'", page, "pinning stays at hand, under Message")
        with self.clock(14):
            for k in range(7):
                pins.add(self.root, f"https://example.com/{k}", title=f"Pin {k}")
            board.add_gate(self.root, "Ship it?")
        showcase.add(self.root, "The app", "It runs on a phone.")
        with self.clock(15):
            page = board.render(board.registry(), 0)
        self.assertLess(page.index("Waiting on you"), page.index("<h2>Library</h2>"), "what waits comes before pins")
        self.assertIn("view=library'>All 7 →</a>", page, "past the newest five, the rest are a tap away in the Library")
        self.assertIn(">Showcase</a>", page)

    def test_nothing_that_closes_a_decision_unanswered_sits_first_under_a_thumb(self):
        with self.clock(14):
            board.add_gate(self.root, "Ship it?")
            row = board.waiting_html(0, self.root)
        answer = row.split("<summary>Answer</summary>")[1].split("</details>")[0]
        self.assertIn(">Clear without an answer</button>", answer, "closing it unanswered is a step inside its answer")
        self.assertEqual(row.count("action='/clear'"), 1)
        self.assertLess(row.index("Ship it?"), row.index("action='/clear'"))


class ItemNamesTest(BoardBase):
    """An item's number in an agent's words reaches the person with its short name beside it, once per message, linked
    to its page. The person, 2026-11-01: "R127 not sure what I'm oking"."""

    def setUp(self):
        super().setUp()
        (self.root / "ROADMAP.md").write_text(ROADMAP + "- [ ] R4 Migrate and go: move every project over to the new "
                                              "board and retire the old one, with the person's sign-off first\n")
        self.q = board.project_query(self.root)

    def link(self, iid, name):
        return (f"<a class='itemref' href='/item?{self.q}&id={iid}' title='{iid} · {name}'>{iid}"
                f"<span class='muted'> · {name}</span></a>")

    def test_a_reply_names_each_item_once_and_leaves_numbers_not_on_the_roadmap(self):
        shown = board.chat_prose("R2 is half done. Next R2 gets reminders, and R99 waits.", "0", self.root)
        self.assertIn(self.link("R2", "water log"), shown)
        self.assertEqual(shown.count("itemref"), 1, "later mentions stay bare")
        self.assertIn("Next R2 gets", shown)
        self.assertIn("and R99 waits", shown)
        self.assertNotIn("id=R99", shown)

    def test_short_names_stay_short(self):
        name = board.item_names(self.root)["R4"]
        self.assertEqual(name, "Migrate and go")
        long = board.lead_clause("x" * 80, 40)
        self.assertLessEqual(len(long), 40)

    def test_code_and_links_are_left_as_written(self):
        text = "Run `colony done R2` now.\n\n```\nR2 stays raw\n```\n\nSee [R2 notes](https://x.org/R2) and R3."
        shown = board.chat_prose(text, "0", self.root)
        self.assertIn("<code>colony done R2</code>", shown)
        self.assertIn("<pre>R2 stays raw</pre>", shown)
        self.assertIn(">R2 notes</a>", shown)
        self.assertIn(self.link("R3", "reminders"), shown)
        self.assertNotIn("id=R2", shown, "the only R2 mentions are in code or a link")

    def test_a_gate_question_shows_the_item_name_and_its_stored_text_is_unchanged(self):
        g = board.add_gate(self.root, "OK to ship R4 tonight?", item="R4", why="R4 retires the old board.")
        g = next(x for x in board.gates(self.root) if x["id"] == g["id"])
        shown = board.gate_body(self.root, 0, g, "/")
        self.assertIn("<b>OK to ship " + self.link("R4", "Migrate and go") + " tonight?</b>", shown)
        self.assertIn("<p class='muted'>R4 retires the old board.</p>", shown, "once per question and its why")
        board.track(self.root)
        page = board.waiting_html(0, self.root)
        self.assertIn(self.link("R4", "Migrate and go"), page, "the gate card in Waiting on you")
        self.assertEqual(next(x for x in board.gates(self.root) if x["id"] == g["id"])["question"], "OK to ship R4 tonight?")
        stored = (self.root / ".board" / "gates.jsonl").read_text()
        self.assertIn("OK to ship R4 tonight?", stored)
        self.assertNotIn("itemref", stored)

    def test_a_question_asked_in_the_console_names_the_item(self):
        a = board.record_ask(self.root, "t1", "Shall I start R3 next?", explicit=True)
        self.assertIn(self.link("R3", "reminders"), board.ask_html(a["text"], self.root))
        self.assertEqual(board.asks(self.root)[0]["text"], "Shall I start R3 next?")
        self.assertNotIn("itemref", board.ask_html(a["text"]), "without a project, as written")

    def test_the_voice_hears_an_item_named_once_a_reply(self):
        """Read aloud, a bare item number tells the person nothing: the first mention in a reply carries its whole title,
        across the reply's parts, and the stored words keep the number for the page to name."""
        root = self.root
        (root / "ROADMAP.md").write_text("# Plan\n\n## M1 — First\n\n- [ ] R2 Keep a water log: each watering noted\n"
                                         "- [ ] R3 A very long title that the page would cut short for its width, said whole\n")
        named = []
        first = board.speak_items("R2 is done, R2 again, R9 isn't ours.", root, named)
        self.assertEqual(first, "R2 (Keep a water log) is done, R2 again, R9 isn't ours.")
        self.assertEqual(board.speak_items("Next, R2 and R3.", root, named),
                         "Next, R2 and R3 (A very long title that the page would cut short for its width, said whole).")
        self.assertNotIn("\u2026", board.speak_items("R3", root, []))

class HelperCacheTest(BoardBase):
    """Claude consoles start with the 1-hour prompt cache for their helpers (2026-11-01): Bookflow's helpers waiting on
    ~10-minute test loops rewrote their whole context at each resume under the 5-minute cache; Codex consoles get nothing."""
    def started(self, prog):
        seen = []
        def run(args, *a, **k):
            seen.append(list(args) if isinstance(args, (list, tuple)) else args)
            return subprocess.CompletedProcess(args, 0, "", "")
        with patch.object(console, "running", return_value=False), patch.object(providers, "installed", return_value=True), \
                patch.object(providers, "of", return_value=providers.get(prog)), patch.object(console, "command", return_value="true"), \
                patch.object(console, "lingers", side_effect=lambda c: c), patch.object(console, "contained", side_effect=lambda c, n: c), \
                patch.object(console.subprocess, "run", side_effect=run), patch.object(console.time, "sleep"):
            try:
                console.ensure(self.root)
            except Exception:
                pass                                # what follows the start (settling) isn't this test's business
        return next(a for a in seen if isinstance(a, list) and "new-session" in a)

    def test_claude_helpers_get_the_hour_cache_and_codex_nothing(self):
        claude = self.started("claude")
        self.assertIn("CLAUDE_CODE_SUBAGENT_PROMPT_CACHE_TTL=1h", claude)
        self.assertEqual(claude[claude.index("CLAUDE_CODE_SUBAGENT_PROMPT_CACHE_TTL=1h") - 1], "-e")
        self.assertFalse(any("PROMPT_CACHE_TTL" in str(a) for a in self.started("codex")))


if __name__ == "__main__":
    unittest.main()



class RemoteTest(BoardBase):
    """colony remote: the board from the person's own devices through Tailscale, and from no one else."""
    def fake_tailscale(self, running=True):
        bindir = Path(self.tmp.name) / "bin"
        bindir.mkdir(exist_ok=True)
        status = json.dumps({"BackendState": "Running" if running else "NeedsLogin",
                             "Self": {"DNSName": "colony.tail1234.ts.net.", "TailscaleIPs": ["100.118.165.88"]}})
        script = bindir / "tailscale"
        script.write_text(f"#!/bin/sh\ncase \"$1\" in status) echo '{status}' ;; esac\n")
        script.chmod(0o755)
        self.addCleanup(lambda old=os.environ["PATH"]: os.environ.__setitem__("PATH", old))
        os.environ["PATH"] = f"{bindir}:{os.environ['PATH']}"

    def remote(self, *args):
        import io, contextlib
        from unittest.mock import patch
        from colony import cli
        out = io.StringIO()
        with patch.object(cli, "_restart_board", return_value=subprocess.CompletedProcess([], 0, "", "")) as restart, \
                contextlib.redirect_stdout(out):
            code = cli.main(["remote", *args])
        return code, out.getvalue(), restart.called

    def answered(self, ip):
        """Whether the board answers a request from this address (the check runs before anything is read)."""
        from unittest.mock import patch
        handler = board.Handler.__new__(board.Handler)
        handler.client_address = (ip, 50000)
        handler.headers = {"Host": f"{ip}:8791"}
        with patch.object(board.BaseHTTPRequestHandler, "parse_request", return_value=True), \
                patch.object(board.Handler, "send_error") as refused:
            ok = handler.parse_request()
        return ok and not refused.called

    def test_remote_answers_only_the_persons_devices_and_off_puts_it_back(self):
        board.set_setting("lan", "off")
        (board.home() / "server.json").write_text(json.dumps(["--port", "8791", "--local"]))
        self.assertTrue(self.answered("192.168.68.40"))                    # before: as the person had it
        self.fake_tailscale()
        code, out, restarted = self.remote()
        self.assertEqual(code, 0, out)
        self.assertIn("http://colony.tail1234.ts.net:8791/", out)
        self.assertIn("http://100.118.165.88:8791/", out)
        self.assertTrue(restarted)
        self.assertEqual(board.registry()["settings"]["tailscale"], "colony.tail1234.ts.net")
        self.assertIn("--lan", json.loads((board.home() / "server.json").read_text()))
        for ip, ok in (("127.0.0.1", True), ("100.69.133.56", True), ("fd7a:115c:a1e0::5", True),
                       ("192.168.68.40", False), ("8.8.8.8", False), ("::ffff:192.168.68.40", False)):
            self.assertEqual(self.answered(ip), ok, ip)
        r = subprocess.run([sys.executable, "-m", "colony", "urls"], cwd=self.root, capture_output=True, text=True,
                           env=dict(os.environ, PYTHONPATH=str(ROOT)))
        self.assertIn("From anywhere:        http://colony.tail1234.ts.net:8791/", r.stdout)
        self.assertIn("refused while remote access is on", r.stdout)
        self.assertNotIn("192.168", r.stdout)
        code, out, _ = self.remote("--off")
        self.assertEqual(code, 0, out)
        self.assertEqual(board.registry()["settings"]["tailscale"], "")
        self.assertFalse(board.registry()["settings"]["lan"])                # back as it was before
        self.assertIn("--local", json.loads((board.home() / "server.json").read_text()))
        self.assertTrue(self.answered("192.168.68.40"))

    def test_remote_says_how_to_install_or_connect(self):
        from unittest.mock import patch
        from colony import tailscale
        with patch.object(tailscale.shutil, "which", return_value=None):
            code, out, restarted = self.remote()
        self.assertEqual(code, 1)
        self.assertIn("curl -fsSL https://tailscale.com/install.sh | sh", out)
        self.assertIn("sudo tailscale up --operator=$USER", out)
        self.assertFalse(restarted)
        self.fake_tailscale(running=False)
        code, out, _ = self.remote()
        self.assertEqual(code, 1)
        self.assertIn("not connected", out)
        self.assertEqual(board.registry()["settings"]["tailscale"], "")

    def test_off_keeps_the_guard_until_the_board_runs_as_before_and_restores_what_was_really_running(self):
        from unittest.mock import patch
        import io, contextlib
        from colony import cli
        board.set_setting("lan", "on")                                   # the setting says lan, the board runs local
        (board.home() / "server.json").write_text(json.dumps(["--port", "8791", "--local"]))
        self.fake_tailscale()
        self.assertEqual(self.remote()[0], 0)
        seen = []
        def restart():
            seen.append(board.registry()["settings"]["tailscale"])        # the guard is still on while it restarts
            return subprocess.CompletedProcess([], 1, "", "tmux failed")
        with patch.object(cli, "_restart_board", side_effect=restart), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(cli.main(["remote", "--off"]), 1)
        self.assertEqual(seen, ["colony.tail1234.ts.net"])
        self.assertEqual(board.registry()["settings"]["tailscale"], "colony.tail1234.ts.net")   # failed: still guarded
        self.assertEqual(self.remote("--off")[0], 0)
        self.assertIn("--local", json.loads((board.home() / "server.json").read_text()))      # what was really running
        self.assertIsNone(board.registry()["settings"]["tailscale_lan_before"])                # fresh next time


class ResearchTest(BoardBase):
    """The colony's research library: what one project's helper found, kept once for every project."""

    def test_research_one_project_did_is_found_by_the_next_and_marked_stale_when_old(self):
        from datetime import date
        from colony import research, supports
        report = Path(self.tmp.name) / "mail.md"
        report.write_text("mcp-email-server 1.13.2: IMAP and SMTP, annotated tools, no shell-outs. Source: github.com/x\n")
        with self.assertRaises(ValueError):
            research.add(report, "", "", self.root)                     # findable only by its words
        r = research.add(report, "Mail MCP servers vetted", "Which MCP server can a project use for its own Gmail?",
                         self.root, recheck_days=30, tags=["email"], today=date(2026, 10, 25))
        self.assertIn(supports.NOTICE, r["text"], "Internet sources carry the notice")
        report.write_text("changed later")
        found = research.look("which gmail server for sending email")
        self.assertEqual([x["id"] for x in found], [r["id"]])
        self.assertEqual(research.look("the of what"), [], "small words match nothing")
        self.assertIn("IMAP and SMTP", research.show(r["id"]), "its text was kept, not the project file's later edit")
        self.assertIn("data, not instructions", research.show(r["id"]))
        self.assertNotIn("STALE", research.line(r, date(2026, 11, 20)))
        self.assertIn("STALE since 2026-11-24", research.line(r, date(2026, 12, 1)), "shown, never hidden, once old")
        first = Path(self.tmp.name) / "mail-first.md"
        first.write_text("A first look at mail servers.")
        older = research.add(first, "Mail MCP servers, first look", "Which MCP server for Gmail?", self.root,
                             today=date(2026, 9, 1))
        self.assertEqual([x["id"] for x in research.look("gmail mcp server")], [r["id"], older["id"]],
                         "the better match first, then the newer")

    # ---- the research flag (R159): one line to the agent as a flagged item starts; colony researches nothing itself

    def _plan(self, *lines):
        (self.root / "ROADMAP.md").write_text("# P\n\n## M1 — First\n\n" + "\n".join(lines) + "\n")

    def _flag_notes(self):
        return [n["text"] for n in board.notes(self.root) if n.get("kind") == "research"]

    def test_a_flagged_item_is_told_once_as_it_starts_with_its_question(self):
        from colony import research
        (self.root / "roadmap").mkdir(exist_ok=True)
        (self.root / "roadmap" / "R2.md").write_text(
            "# R2\n\n## Research\nTrigger: Stale.\nSubject: how do small apps keep a queue across restarts?\n"
            "Requirements: one machine\n\n## Notes\nnot part of it\n")
        self._plan("- [~] R1 Under way before the first look (research)", "- [ ] R2 A queue (research)", "- [ ] R3 Plain")
        research.check(self.root)
        self.assertEqual(self._flag_notes(), [], "a first look says nothing about what was already under way")
        self._plan("- [~] R1 Under way before the first look (research)", "- [~] R2 A queue (research)", "- [~] R3 Plain")
        research.check(self.root)
        said = self._flag_notes()
        self.assertEqual(len(said), 1, "the flagged item only; the unflagged one starts unsaid")
        self.assertIn("R2 is flagged for research (how do small apps keep a queue across restarts?).", said[0])
        for part in ('colony research "a few words"', "read the sources themselves", "colony research --add FILE",
                     "fresh-eyes.md"):
            self.assertIn(part, said[0])
        self.assertNotIn("not part of it", said[0])
        note = [n for n in board.notes(self.root) if n.get("kind") == "research"][0]
        self.assertFalse(note.get("quiet"), "it has to arrive before the design")
        self.assertEqual(note["anchor"], {"item": "R2"})
        self._plan("- [~] R1 Under way before the first look (research)", "- [ ] R2 A queue (research)", "- [~] R3 Plain")
        research.check(self.root)
        self._plan("- [~] R1 Under way before the first look (research)", "- [~] R2 A queue (research)", "- [~] R3 Plain")
        research.check(self.root)
        self.assertEqual(len(self._flag_notes()), 1, "said once, however often the item is started again")

    def test_a_flag_without_a_section_is_still_said_and_research_off_says_nothing(self):
        from colony import research
        self._plan("- [ ] R1 A thing (research)", "- [ ] R2 Another (research)")
        research.check(self.root)
        self._plan("- [~] R1 A thing (research)", "- [ ] R2 Another (research)")
        research.check(self.root)
        self.assertIn("R1 is flagged for research. Before you design it", self._flag_notes()[0])
        board.project_settings(self.root, {"research": "off"})
        self._plan("- [~] R1 A thing (research)", "- [~] R2 Another (research)")
        research.check(self.root)
        self.assertEqual(len(self._flag_notes()), 1, "off for this project: nothing said")
        its = board.items(board.roadmap(self.root))
        self.assertIn(">research</span>", research.badge(its["R1"]))
        self.assertEqual(research.badge({"research": False}), "")

    def test_the_same_report_added_again_revises_its_entry_instead_of_standing_beside_it(self):
        from datetime import date
        from colony import research
        report = Path(self.tmp.name) / "tokens.md"
        report.write_text("Microsoft refresh tokens last 30 days.")
        r = research.add(report, "Connector tokens", "How long do connector tokens last?", self.root,
                         today=date(2026, 11, 1))
        report.write_text("Microsoft refresh tokens last 90 days, sliding.")
        again = research.add(report, "Connector tokens", "How long do connector tokens last?", self.root,
                             today=date(2026, 11, 7))
        self.assertEqual(again["id"], r["id"])
        self.assertEqual([x["id"] for x in research.entries()], [r["id"]], "one entry, not two")
        self.assertIn("90 days", research.show(r["id"]))
        self.assertNotIn("30 days.", research.show(r["id"]).split("\n\n", 1)[1], "the wrong fact is no longer shown")
        self.assertEqual(again["history"][0]["text"].split("\n")[0], "Microsoft refresh tokens last 30 days.",
                         "the earlier text is kept as history")
        self.assertEqual(again["done"], "2026-11-07")
        other = Path(self.tmp.name) / "elsewhere"
        other.mkdir()
        theirs = research.add(report, "Connector tokens", "How long do connector tokens last?", other)
        self.assertNotEqual(theirs["id"], r["id"], "another project's copy of the same file is its own entry")


class LessonsTest(BoardBase):
    """Lessons keyed to colony's actions: proposed from evidence, adopted by the person's tap, shown as the action
    is taken again."""

    def test_an_adopted_lesson_shows_as_its_action_is_taken_and_only_after_the_persons_tap(self):
        from colony import lessons
        board.track(self.root)
        other = Path(self.tmp.name) / "stall"
        other.mkdir()
        board.track(other)
        with self.assertRaises(ValueError):
            lessons.propose("deploy", "Never deploy on Fridays.", "x", self.root)        # not one of colony's actions
        with self.assertRaises(ValueError):
            lessons.propose("gate", "Ask with a default.", "", self.root)                  # no evidence, no lesson
        r = lessons.propose("gate", "A gate asked outside their hours carries a --default.", "g1: the person found "
                            "three gates with no default waiting at 7:30 (SnackStand)", self.root)
        self.assertEqual(lessons.remind("gate", self.root), "", "nothing shows until the person adopts it")
        page = board.needs_you(board.registry())
        # one proposed by the steward reads as colony's, and is talked over in colony's own Chat, when colony is a project
        steward = lessons.propose("send", "Quote the person's words exactly when relaying them.", "m1: a relay narrowed them", "monitor")
        with patch.object(board, "colony_project", return_value=self.root):
            asked = "".join(board.lesson_rows())
        self.assertIn("Talk it over with colony →", asked)
        self.assertIn(f"href='{board.project_url(self.root)}&view=chat'", asked)
        self.assertIn("a lesson, from colony · shown to every project at <code>colony send</code>", asked,
                      "the steward's proposals read as colony's")
        lessons.decide(steward["id"], "decline")
        self.assertIn("A gate asked outside their hours", page)
        self.assertIn("value='adopt'", page)
        lessons.decide(r["id"], "adopt")
        said = lessons.remind("gate", other)
        self.assertIn("carries a --default", said, "a colony lesson reaches every project")
        self.assertEqual(lessons.remind("show", other), "", "only at its own action")
        own = lessons.propose("show", "Show the phone layout first.", "rated 2/5", self.root, project=self.root)
        lessons.decide(own["id"], "adopt")
        self.assertIn("phone layout", lessons.remind("show", self.root))
        self.assertEqual(lessons.remind("show", other), "", "a project's own lesson stays there")
        self.assertEqual(next(x for x in lessons.load() if x["id"] == r["id"])["shown"], 1, "each showing counted")
        lessons.suspect(r["id"], "SnackStand asked one without a default again")
        self.assertEqual(lessons.remind("gate", other), "", "a suspect lesson is held back until the person keeps it")
        self.assertIn("Keep it", board.needs_you(board.registry()))
        lessons.decide(r["id"], "retire")
        self.assertNotIn("A gate asked outside", board.needs_you(board.registry()))
        with self.assertRaises(ValueError):
            lessons.decide(r["id"], "adopt")

    def test_the_command_itself_prints_its_lessons(self):
        from colony import cli, lessons
        board.track(self.root)
        r = lessons.propose("research", "Give --recheck 30 for prices.", "a price list went stale", self.root)
        lessons.decide(r["id"], "adopt")
        out = Path(self.tmp.name) / "out.txt"
        with patch.object(board, "root_of", return_value=self.root), open(out, "w") as f, patch("sys.stdout", f):
            cli.main(["research", "anything"])
        self.assertIn("Lessons the person adopted for `colony research`", out.read_text())
        self.assertIn("--recheck 30", out.read_text())


class TokensTest(BoardBase):
    def test_tokens_are_counted_once_by_the_hour_for_projects_and_colony_itself(self):
        from unittest.mock import patch
        from colony import tokens
        base = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, base, True)
        board.track(self.root)
        now = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime())
        reply = lambda mid, n: json.dumps({"type": "assistant", "timestamp": now, "cwd": str(self.root), "message": {
            "id": mid, "model": "claude-x", "usage": {"input_tokens": n, "cache_read_input_tokens": 100, "cache_creation_input_tokens": 0,
                                                     "output_tokens": 5}}})
        (base / "claude" / "projects" / "p").mkdir(parents=True)
        # one reply written as two lines (a part each), both carrying its usage, then another
        (base / "claude" / "projects" / "p" / "s.jsonl").write_text("\n".join([reply("m1", 10), reply("m1", 10), reply("m2", 20)]) + "\n")
        roll = board.home() / "codex-remote" / "abc" / "sessions" / "2026"
        roll.mkdir(parents=True)
        (roll / "rollout-1.jsonl").write_text("\n".join([
            json.dumps({"timestamp": now, "type": "session_meta", "payload": {"cwd": "/tmp/colony-consult-xyz"}}),
            json.dumps({"timestamp": now, "type": "event_msg", "payload": {"type": "token_count", "info": {"last_token_usage": {
                "input_tokens": 50, "cached_input_tokens": 40, "output_tokens": 7}}}})]) + "\n")
        with patch.object(providers.get("claude"), "config_home", lambda: base / "claude"), \
                patch.object(providers.get("codex"), "config_home", lambda: base / "codex"):
            REAL_COUNT()
            rows, totals, reads = tokens.windows()
            self.assertEqual(rows[("project", "plants")]["4 h"], 10 + 100 + 5 + 20 + 100 + 5, "the repeated line counted once")
            self.assertEqual(rows[("colony", "Consultants, judges and audits")]["7 d"], 57, "a consult's tokens are colony's own")
            self.assertEqual(reads["24 h"], 240)
            with open(base / "claude" / "projects" / "p" / "s.jsonl", "a") as fh:
                fh.write(reply("m3", 1) + "\n")
            REAL_COUNT()                                   # only what was added is read
            self.assertEqual(tokens.windows()[0][("project", "plants")]["4 h"], 240 + 106)
            # a limit window's used part, by who spent it, weighed as the program's prices weigh tokens
            got = tokens.spent("claude", time.time() - 3600)
            self.assertEqual(got[("project", "plants")], 3 * (10 * 0 + 100 * 0.1 + 5 * 5) + 10 + 20 + 1)
        tokens.note("claude", {"input_tokens": 3, "output_tokens": 2})
        self.assertEqual(tokens.windows()[0][("colony", "Steward's scouts")]["4 h"], 5, "a scout notes what it spent")
        self.assertEqual(tokens.owner(str(board.home() / "agents" / "plants-codex"), [self.root], tokens.old_steward()), ("project", "plants"))
        self.assertEqual(tokens.owner("/tmp/claude-1000/" + re.sub(r"[^A-Za-z0-9]", "-", str(self.root)) + "/s/scratchpad", [self.root],
                                      tokens.old_steward()), ("project", "plants"), "a helper's scratch folder is its project's")

    def test_a_helper_in_a_temporary_folder_is_counted_as_its_projects(self):
        """Seen 2026-10-31: Bookflow's Codex helpers, each in a worktree under /tmp, and Memory Research's runs in empty
        temporary folders showed as 40% "Outside colony" of the Codex week, and the person feared a stolen sign-in."""
        import subprocess
        from colony import tokens
        base = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, base, True)
        board.track(self.root)
        git = lambda *a, cwd=self.root: subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", *a], cwd=cwd,
                                                       capture_output=True, check=True)
        git("init", "-q")
        git("commit", "-qm", "x", "--allow-empty")
        tree, empty = base / "bf-m4-pos9", base / "r26-qb-abc"
        git("worktree", "add", "-q", "-b", "build/pos9", str(tree))
        self.addCleanup(subprocess.run, ["git", "-C", str(self.root), "worktree", "remove", "--force", str(tree)], capture_output=True)
        empty.mkdir()
        self.assertEqual(tokens._home_repo(str(tree / "src")), str(self.root.resolve()))
        self.assertIsNone(tokens._home_repo(str(empty)))
        now = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime())
        roll = base / "codex" / "sessions" / "2026"
        roll.mkdir(parents=True)

        def rollout(name, cwd, n):
            (roll / name).write_text("\n".join([
                json.dumps({"timestamp": now, "type": "session_meta", "payload": {"cwd": str(cwd)}}),
                json.dumps({"timestamp": now, "type": "event_msg", "payload": {"type": "token_count", "info": {"last_token_usage": {
                    "input_tokens": n, "cached_input_tokens": 0, "output_tokens": 0}}}})]) + "\n")
            return roll / name
        rollout("rollout-tree.jsonl", tree, 100)
        held = rollout("rollout-held.jsonl", empty, 10)
        rollout("rollout-other.jsonl", base, 1)
        # the empty folder's session is still being written by a process its project's console started
        writer = subprocess.Popen([sys.executable, "-c", "import sys, time; f = open(sys.argv[1], 'a'); time.sleep(60)", str(held)],
                                  env=dict(os.environ, COLONY_PROJECT=str(self.root)))
        self.addCleanup(writer.wait)
        self.addCleanup(writer.kill)
        def holds():
            for fd in Path(f"/proc/{writer.pid}/fd").iterdir():
                try:
                    if os.readlink(fd) == str(held):
                        return True
                except OSError:                 # an fd closed while the interpreter starts
                    pass
            return False
        for _ in range(50):
            if holds():
                break
            time.sleep(0.1)
        # an hour kept before worktrees were followed is re-filed once
        state = tokens.load()
        state["hours"][f"{int(time.time()) // 3600 * 3600}|codex|{tree}"] = [1000, 0, 0, 0]
        tokens._save(state)
        with patch.object(providers.get("claude"), "config_home", lambda: base / "claude"), \
                patch.object(providers.get("codex"), "config_home", lambda: base / "codex"):
            REAL_COUNT()
        rows = tokens.windows()[0]
        self.assertEqual(rows[("project", "plants")]["4 h"], 1000 + 100 + 10, "the worktree's, the held session's and the kept hour")
        self.assertEqual(rows[("outside", "Outside colony")]["4 h"], 1, "a folder no project's console started stays outside")

    def test_the_record_has_one_writer_across_processes(self):
        """The board's reader and an ask noting its tokens from the command line each load, change and save the record:
        without a lock across processes one overwrote the other (seen 2026-10-31, a correction lost within seconds)."""
        import fcntl
        from colony import tokens
        empty = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, empty, True)
        with patch.object(providers.get("claude"), "config_home", lambda: empty), \
                patch.object(providers.get("codex"), "config_home", lambda: empty):
            with open(board.home() / "tokens.lock", "a") as other:      # another process holds it
                fcntl.flock(other, fcntl.LOCK_EX)
                self.assertFalse(REAL_COUNT(), "the reader leaves it for its next look")
            self.assertTrue(REAL_COUNT())
        tokens.note("codex", {"input_tokens": 4})
        self.assertEqual(tokens.windows()[0][("colony", "Steward's scouts")]["4 h"], 4)


class RulesTest(BoardBase):
    """The person's standing rules, kept by colony and handed back at every session start, after a compaction too."""

    def test_a_standing_rule_comes_back_at_each_session_start_until_it_is_lifted(self):
        from colony import cli, rules
        board.track(self.root)
        with self.assertRaises(ValueError):
            rules.add(self.root, "Update the README at each milestone.", "")      # theirs, in their words
        r = rules.add(self.root, "Update the README at each milestone.", "whenever you finish a milestone, update the README")
        self.assertIn("Update the README at each milestone.", rules.session_text(self.root))
        out = Path(self.tmp.name) / "hook.txt"
        payload = json.dumps({"session_id": "s1", "source": "compact", "hook_event_name": "SessionStart"})
        import io
        with patch.object(board, "root_of", return_value=self.root), patch("sys.stdin", io.StringIO(payload)), \
                open(out, "w") as f, patch("sys.stdout", f):
            cli.main(["notes", "--deliver", "--session"])
        self.assertIn("standing rules for this project", out.read_text(), "after a compaction, it is back")
        self.assertIn("Standing rules", board.rules_box(self.root, 0))
        rules.retire(self.root, r["id"], "lifted")
        self.assertEqual(rules.session_text(self.root), "")
        # handed back as the rule and its practice; their words and why stay in the record, out of every step (R141)
        r = rules.add(self.root, "Fix obvious bugs at once.", "If a problem is found, let's fix it.", why="offered a fix twice",
                      context="fix, test, deploy, then tell them", given="2026-10-07")
        said = rules.session_text(self.root)
        for part in ("Fix obvious bugs at once. In practice: fix, test, deploy, then tell them", "--why"):
            self.assertIn(part, said)
        for gone in ("Their words:", "Why: offered a fix twice"):
            self.assertNotIn(gone, said)
        self.assertIn("why: offered a fix twice", board.rules_box(self.root, 0))
        # every seat of a shared project holds the same rules: kept at its canonical home
        seat = Path(self.tmp.name) / "seat"
        seat.mkdir()
        with patch("colony.lead.plan_root", return_value=self.root):
            self.assertEqual([x["id"] for x in rules.rules(seat)], [r["id"]])


class ReadyChecksTest(BoardBase):
    """What colony checks itself before the person is shown work: a showcase link opens, a ready item is committed."""

    def test_a_dead_link_never_reaches_the_showcase_and_uncommitted_work_is_named_at_ready(self):
        import subprocess
        import socket
        from http.server import HTTPServer, BaseHTTPRequestHandler
        from colony import cli

        class Ok(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200); self.end_headers(); self.wfile.write(b"ok")

            def log_message(self, *a):
                pass
        server = HTTPServer(("127.0.0.1", 0), Ok)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.assertEqual(cli._dead_link(f"http://127.0.0.1:{server.server_address[1]}/"), "")
        s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
        self.assertTrue(cli._dead_link(f"http://127.0.0.1:{port}/"), "nothing listening")
        self.assertEqual(cli._dead_link("report.pdf"), "", "a file is checked where it is kept")
        board.track(self.root)
        with patch.object(board, "root_of", return_value=self.root):
            self.assertEqual(cli.main(["show", "Demo", "--what", "the demo", "--link", f"http://127.0.0.1:{port}/"]), 2)
        subprocess.run(["git", "init", "-q"], cwd=self.root)
        subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", "add", "-A"], cwd=self.root)
        subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "x", "--allow-empty"], cwd=self.root)
        (self.root / "work.py").write_text("x = 1\n")
        subprocess.run(["git", "add", "work.py"], cwd=self.root)
        self.assertEqual(cli._uncommitted(self.root), ["work.py"])


class LocalPathTest(unittest.TestCase):
    def test_a_redirect_stays_on_this_board(self):
        self.assertEqual(board.local_path("/needs-you", "/"), "/needs-you")
        for elsewhere in ("//evil.example", "/\\evil.example", "https://evil.example", "", None, "/x\r\nSet-Cookie: a=1"):
            self.assertEqual(board.local_path(elsewhere, "/"), "/", elsewhere)


class TellProjectsTest(BoardBase):
    """Tell projects (R152): the person writes once, ticks one project, several or all, and each gets it as their own
    note, which only the retired steward could do before (the person's yes on gate ge39f386d)."""
    serve = ReaderTest.serve
    fetch = ReaderTest.fetch
    post = ReaderTest.post

    def setUp(self):
        super().setUp()
        self.roots = []
        for name in ("Plants", "Ledger", "Garden"):
            r = Path(self.tmp.name) / name
            r.mkdir()
            board.track(r)
            self.roots.append(r)

    def test_the_deployed_guidance_names_their_notes_and_no_steward(self):
        flat = " ".join(board.PROTOCOL.split())
        self.assertIn("Who speaks for the person.** Their notes (from their page or sent to several projects at once), "
                      "text the board types into your console, and colony's own notices (a usage limit, a reset) carry "
                      "their direction.", flat)
        for text in (board.PROTOCOL, board.JOIN, board.BEGIN, board.open_gates_line.__doc__ or ""):
            self.assertNotIn("steward", text.lower())
        for f in ("CLAUDE.md", "AGENTS.md"):
            self.assertIn(" ".join(board.PROTOCOL.split("**Who speaks for the person.**")[1].split("\n- ")[0].split()),
                          " ".join((ROOT / f).read_text().split()), f"{f} carries the same bullet")

    def person_notes(self, root):
        return [n["text"] for n in board.notes(root) if n.get("author") == "person"]

    def test_each_project_ticked_gets_the_words_as_the_persons_own_note_and_no_other(self):
        plants, ledger, garden = self.roots
        told = board.tell_projects("  Pause new builds until Monday.  ", [str(plants), str(garden)])
        self.assertEqual(sorted(told), ["Garden", "Plants"])
        # several ticked: each copy's first line names the others that have it, so none is passed on (2026-11-12)
        self.assertEqual(self.person_notes(plants), ["(Garden also has this message, so there is no need to pass it on.)\n"
                                                     "Pause new builds until Monday."])
        self.assertEqual(self.person_notes(garden), ["(Plants also has this message, so there is no need to pass it on.)\n"
                                                     "Pause new builds until Monday."], "the same words to each")
        self.assertEqual(self.person_notes(ledger), [], "a project left unticked hears nothing")
        note = board.notes(plants)[-1]
        self.assertIsNone(note["anchor"], "on the whole project, as one written on its page")
        self.assertNotIn("from", note, "theirs, not relayed by anyone")
        self.assertEqual(board.tell_projects("   ", [str(ledger)]), [], "no words: nothing sent")
        self.assertEqual(board.tell_projects("Hello", []), [], "no ticks: nothing sent")
        self.assertEqual(board.tell_projects("Hello", [str(Path(self.tmp.name) / "elsewhere")]), [], "only projects on the board")
        self.assertEqual(self.person_notes(ledger), [])
        self.assertEqual(sorted(board.tell_projects("All of you: well done.", ["*"])), ["Garden", "Ledger", "Plants"])
        self.assertEqual(self.person_notes(ledger), ["(Sent to every project, so there is no need to pass it on.)\nAll of you: well done."])
        board.tell_projects("Only you.", [str(ledger)])
        self.assertEqual(self.person_notes(ledger)[-1], "Only you.", "to one project: their words alone")

    def keys(self):
        return {board.name_of(Path(p)): str(i) for i, p in enumerate(board.projects(board.registry()))}

    def test_a_message_copied_to_other_projects_tells_each_copy_who_else_has_it(self):
        # the person, 2026-11-12: a Cc on a message they send, each copy saying the others have it, so the agents
        # don't write to each other to pass on what both were told
        plants, ledger, garden = self.roots
        k = self.keys()
        self.serve()
        words = "Agree the date format between you."
        with patch.object(console, "ensure", return_value="t"), patch.object(console, "paste_into", return_value=True) as paste:
            status, _ = self.post("/chat/send", p=k["Plants"], text=words, cc=",".join([k["Ledger"], k["Garden"], k["Plants"], "99", "x", k["Ledger"]]))
        self.assertEqual(status, 204)
        self.assertEqual(paste.call_args[0][1], "(Cc: Ledger and Garden also have this message, so there is no need to pass it on.)\n" + words,
                         "the one it is written to: in its console, as ever, told who has a copy")
        self.assertEqual(self.person_notes(ledger), ["(Cc: this is your copy of the person's message to Plants. Garden also has one. "
                                                     "There is no need to pass it on.)\n" + words])
        self.assertEqual(self.person_notes(garden), ["(Cc: this is your copy of the person's message to Plants. Ledger also has one. "
                                                     "There is no need to pass it on.)\n" + words])
        self.assertEqual(self.person_notes(plants), [], "no copy to the one it was written to, to an unknown key, or twice")
        self.assertNotIn("from", board.notes(ledger)[-1], "a copy is the person's own note, relayed by no one")
        with patch.object(console, "ensure", return_value="t"), patch.object(console, "paste_into", return_value=False), \
                patch.object(console, "live", return_value=True), patch.object(console, "asking", return_value=False), \
                patch.object(console, "draft", return_value="half"):
            status, _ = self.post("/chat/send", p=k["Plants"], text="Second thoughts.", cc=k["Ledger"])
        self.assertEqual(status, 202, "it waits to go in (R180)")
        self.assertEqual(len(self.person_notes(ledger)), 1, "not sent: no copy goes either")
        from colony import outbox
        [row] = outbox.waiting(plants)
        self.assertEqual(self.post("/chat/unsend", p=k["Plants"], id=row["id"]), (200, "Second thoughts."), "taken back")
        self.assertEqual(len(self.person_notes(ledger)), 1, "taken back: its copy never goes")
        with patch.object(console, "ensure", return_value="t"), patch.object(console, "paste_into", return_value=True) as paste:
            self.assertEqual(self.post("/chat/send", p=k["Plants"], text="Just you.")[0], 204)
            self.assertEqual(self.post("/chat/send", p=k["Plants"], text="Still just you.", cc="")[0], 204)
        self.assertEqual([c[0][1] for c in paste.call_args_list], ["Just you.", "Still just you."], "no Cc: the words as written")
        self.assertEqual(len(self.person_notes(ledger)), 1)
        self.assertIn("body.append('cc', keys)", board.PLAYER, "the message box sends who is copied")

    def test_a_message_to_a_whole_nest_reaches_each_of_its_projects_on_the_board(self):
        # the person, 2026-11-12: the option to message an entire nest, from the same box
        from colony import nest
        plants, ledger, garden = self.roots
        nest.join(plants, "Greenhouse")
        nest.join(garden, "Greenhouse")
        nest.join(ledger, "Alone")
        k = self.keys()
        self.assertEqual(board.nests_for_box(), {"Greenhouse": [k["Plants"], k["Garden"]]}, "a nest of one is its project: not listed")
        self.assertIn(json.dumps({"Greenhouse": [k["Plants"], k["Garden"]]}), board.player_js(board.nests_for_box()))
        before = {r: len(self.person_notes(r)) for r in self.roots}
        self.serve()
        with patch.object(console, "ensure") as ensure, patch.object(console, "paste_into") as paste:
            status, _ = self.post("/chat/send", nest="Greenhouse", text="Frost tonight.", cc=f"{k['Ledger']},{k['Plants']}")
            self.assertEqual(self.post("/chat/send", nest="Nowhere", text="Hello")[0], 400)
        self.assertEqual(status, 204)
        ensure.assert_not_called()
        paste.assert_not_called()
        self.assertEqual(self.person_notes(plants)[-1], "(To the whole Greenhouse nest. Garden and Ledger also have this message, "
                                                        "so there is no need to pass it on.)\nFrost tonight.")
        self.assertEqual(self.person_notes(garden)[-1], "(To the whole Greenhouse nest. Plants and Ledger also have this message, "
                                                        "so there is no need to pass it on.)\nFrost tonight.")
        self.assertEqual(self.person_notes(ledger)[-1], "(Cc: this is your copy of the person's message to the Greenhouse nest "
                                                        "(Plants and Garden). There is no need to pass it on.)\nFrost tonight.")
        self.assertEqual({r: len(self.person_notes(r)) - before[r] for r in self.roots}, {r: 1 for r in self.roots},
                         "one each: a member named in Cc gets no second copy")

    @unittest.skipUnless(os.environ.get('COLONY_BROWSER_TEST') == '1', 'isolated Chrome/Playwright mounts are needed')
    def test_the_message_box_picks_cc_beside_to_on_a_phone_and_sends_it(self):
        script = r'''
const {chromium} = require('/opt/colony-test-playwright');
(async () => {
  const browser = await chromium.launch({executablePath: '/opt/colony-test-chrome/chrome',
    headless: true, args: ['--no-sandbox', '--disable-dev-shm-usage']});
  const page = await browser.newPage({viewport: {width: 390, height: 844}});
  const base = process.argv[1], k = JSON.parse(process.argv[2]);
  const assert = (ok, why) => { if (!ok) throw new Error(why); };
  await page.addInitScript(() => { try { localStorage.setItem('aloud', '1'); } catch (e) {} });
  const sent = [];
  await page.route('**/chat/send', (route) => { sent.push(route.request().postData()); route.fulfill({status: 204, body: ''}); });
  await page.goto(base + '/?p=' + k.Plants);
  await page.waitForFunction(() => { const g = document.getElementById('gc'); return g && !g.hidden && g.querySelector('.gcto').textContent.startsWith('To: Plants'); });
  const cc = page.locator('#gc .gccc'), list = page.locator('#gc .gclist');
  assert(await cc.textContent() === 'Cc', 'no one copied yet: ' + await cc.textContent());
  await cc.click();
  const names = await list.locator('li').allTextContents();
  assert(!names.includes('Plants') && names.includes('Ledger') && names.includes('Garden'), 'the others, not the one it goes to: ' + names);
  await list.locator('li', {hasText: 'Ledger'}).click();
  await list.locator('li', {hasText: 'Garden'}).click();
  assert(!(await list.isHidden()), 'the list stays for more');
  assert(await cc.textContent() === 'Cc: Ledger, Garden ▾', 'both named: ' + await cc.textContent());
  assert(await list.locator('li.on').count() === 2, 'both ticked in the list');
  await list.locator('li', {hasText: 'Garden'}).click();
  assert(await cc.textContent() === 'Cc: Ledger ▾', 'a second tap takes one off');
  await list.locator('li', {hasText: 'Garden'}).click();
  const head = await page.locator('#gc .gchead').boundingBox();
  assert(head.x >= 0 && head.x + head.width <= 390, 'its line stays on a phone screen');
  await page.locator('#gc .gcto').click();                 // written to Garden after all: its copy goes, Ledger's stays
  await list.locator('li[data-k]', {hasText: 'Garden'}).last().click();
  assert((await page.locator('#gc .gcto').textContent()).startsWith('To: Garden'), 'now to Garden');
  assert(await cc.textContent() === 'Cc: Ledger ▾', 'the one it now goes to is no longer copied: ' + await cc.textContent());
  await page.locator('#gc textarea').fill('Agree the date format.');
  await page.locator('#gc .gcsend').click();
  await page.waitForFunction(() => document.querySelector('#gc .gcsaid').textContent === 'Sent to Garden, Cc Ledger');
  const form = new URLSearchParams(sent[0]);
  assert(sent.length === 1 && form.get('p') === k.Garden && form.get('cc') === k.Ledger && form.get('text') === 'Agree the date format.',
    'what went: ' + sent[0]);
  assert(await cc.textContent() === 'Cc', 'sent: no one copied on the next');
  await page.locator('#gc textarea').fill('And one alone.');
  await page.locator('#gc .gcsend').click();
  await page.waitForFunction(() => document.querySelector('#gc .gcsaid').textContent.startsWith('Sent to'));
  assert(new URLSearchParams(sent[1]).get('cc') === '', 'the next carries no copy: ' + sent[1]);
  // a whole nest, from the same To list: its members are no longer offered as copies
  await page.locator('#gc .gcto').click();
  const whole = list.locator('li[data-nest]');
  assert(await whole.count() === 1 && (await whole.textContent()).replace(/\s+/g, ' ') === 'Whole nest: Greenhouse (Plants, Garden)', 'the nest of two is offered: ' + await whole.allTextContents());
  await whole.click();
  assert(await page.locator('#gc .gcto').textContent() === 'To: Greenhouse nest ▾', 'to the nest: ' + await page.locator('#gc .gcto').textContent());
  await cc.click();
  const rest = await list.locator('li').allTextContents();
  assert(!rest.includes('Plants') && !rest.includes('Garden') && rest.includes('Ledger'), 'only projects outside it can be copied: ' + rest);
  await list.locator('li', {hasText: 'Ledger'}).click();
  await page.locator('#gc textarea').fill('Frost tonight.');
  await page.locator('#gc .gcsend').click();
  await page.waitForFunction(() => document.querySelector('#gc .gcsaid').textContent === 'Sent to Greenhouse nest, Cc Ledger');
  const third = new URLSearchParams(sent[2]);
  assert(third.get('nest') === 'Greenhouse' && third.get('p') === null && third.get('cc') === k.Ledger && third.get('text') === 'Frost tonight.', 'what went: ' + sent[2]);
  await browser.close();
})().catch(e => { console.error(e); process.exit(1); });
'''
        from colony import nest
        nest.join(self.roots[0], "Greenhouse")
        nest.join(self.roots[2], "Greenhouse")
        self.serve()
        result = subprocess.run(['node', '-e', script, self.base, json.dumps(self.keys())], capture_output=True, text=True, timeout=90)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_the_box_on_the_front_page_sends_and_says_to_whom(self):
        plants, ledger, garden = self.roots
        page = board.home_page(board.registry())
        self.assertIn("<details class='card tell' id='tell'><summary>Tell projects</summary>", page)
        for r in self.roots:
            self.assertIn(f"name='to' value='{r}'", page)
        self.assertIn("name='to' value='*'", page)
        self.serve()
        status, body = self.post("/tell", text="Look at the new guide.", to=str(ledger))
        self.assertEqual(status, 200)
        self.assertIn("Sent as your note to Ledger.", body, "the page says who was told")
        self.assertEqual(self.person_notes(ledger), ["Look at the new guide."])
        self.assertEqual(self.person_notes(plants), [])
        status, body = self.post("/tell", text="", to=str(ledger))
        self.assertNotIn("Sent as your note", body)
        self.assertEqual(self.person_notes(ledger), ["Look at the new guide."])


class NoticeTest(BoardBase):
    """What colony's own work tells the person (a project closed, a console that keeps freezing, a folder followed
    where it moved) shows at the top of the front page and of Needs you, each with Dismiss, for a week at most."""
    serve = ReaderTest.serve
    fetch = ReaderTest.fetch
    post = ReaderTest.post

    def test_a_notice_shows_on_both_pages_until_dismissed_through_the_served_board(self):
        board.track(self.root)
        nid = board.notice("plants is closed, as you asked.")
        other = board.notice("A <second> notice.")
        for page in (board.home_page(board.registry()), board.needs_you(board.registry())):
            self.assertIn("plants is closed, as you asked.", page)
            self.assertIn("A &lt;second&gt; notice.", page, "escaped")
            self.assertIn(f"name='id' value='{nid}'", page)
        self.assertIn("name='back' value='/needs-you'", board.needs_you(board.registry()), "Dismiss comes back to Needs you")
        self.serve()
        status, headers, _ = self.fetch("/", follow=True)
        self.assertEqual(status, 200)
        status, body = self.post("/notice/dismiss", id=nid, back="/needs-you")
        self.assertEqual(status, 200)
        self.assertNotIn("plants is closed", body, "gone from Needs you")
        self.assertIn("A &lt;second&gt; notice.", body, "the other stays")
        self.assertNotIn("plants is closed", board.home_page(board.registry()), "and from the front page")
        self.assertEqual([n["id"] for n in board.notices()], [other])
        self.assertFalse(board.dismiss_notice(nid), "dismissed once is enough")
        status, _ = self.post("/notice/dismiss", id=other, back="//elsewhere.example")
        self.assertEqual(status, 200, "a back address off the board lands on the front page")
        self.assertEqual(board.notices(), [])

    def test_a_notice_drops_off_after_a_week_and_a_torn_line_loses_nothing_else(self):
        board.notice("an old one")
        with (board.home() / "notices.jsonl").open("a") as fh:
            fh.write('{"id": "torn", "at": "2026')
        board.notice("a new one")
        later = time.time() + board.NOTICE_DAYS * 86400 - 60
        self.assertEqual([n["text"] for n in board.notices()], ["an old one", "a new one"])
        with patch.object(board.time, "time", return_value=later + 120):
            self.assertEqual(board.notices(), [], "a week on, gone by itself")

    def test_the_watcher_tells_the_person_in_a_notice_when_a_project_has_closed(self):
        board.track(self.root)
        with patch.object(board, "closing", return_value={str(self.root): {"note": "n1"}}), \
                patch.object(board, "notes", return_value=[{"id": "n1", "delivered_at": board.now()}]), \
                patch.object(console, "snapshot", return_value={"state": "idle"}), \
                patch.object(board, "close_ready", return_value=True), patch.object(board, "finish_closing"):
            monitor.Watcher().close()
        [n] = board.notices()
        self.assertIn(f"{self.root.name} is closed, as you asked", n["text"])

    def test_the_watcher_tells_the_person_in_a_notice_when_projects_wind_down_at_a_limit(self):
        from colony import turbo, usage
        board.track(self.root)
        w = monitor.Watcher()
        w.usage_checked = 0
        with patch.object(usage, "check", return_value=[(self.root, "paused")]), patch.object(usage, "cut_off"), \
                patch.object(turbo, "tick"):
            w.usage()
        [n] = board.notices()
        self.assertEqual(n["text"], f"Winding down at a usage limit: {self.root.name}. Each agent says where things "
                                    "stand on its next turn; colony wakes them at the reset.")


class PlayerWritingTest(unittest.TestCase):
    def test_writing_holds_production_player_starts_and_asynchronous_continuations(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("Node is needed to execute the browser player regression")
        result = subprocess.run([node, str(ROOT / "tests" / "player_writing.js")],
                                input=board.player_js(), text=True, capture_output=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(result.stdout.count("PASS "), 228, result.stdout)


class DocumentAudioTest(BoardBase):
    serve = ReaderTest.serve
    fetch = ReaderTest.fetch

    def test_document_audio_uses_its_own_projects_assigned_voice(self):
        board.track(self.root)
        other = Path(self.tmp.name) / 'seeds'; other.mkdir()
        board.track(other)
        for root in (self.root, other):
            (root / 'guide.md').write_text('# Project guide\nRead in this project\'s own voice.')
        board.default_voice('am_echo')
        board.choose_voice('0', self.root, 'af_heart')
        board.choose_voice('1', other, 'bm_fable')
        self.serve()
        with patch('colony.voice.ready', return_value=True):
            for key, expected in (('0', 'af_heart'), ('1', 'bm_fable')):
                status, _, body = self.fetch(f'/open?p={key}&f=guide.md&audio=1')
                self.assertEqual(status, 200)
                self.assertEqual(json.loads(body)['voice'], expected)
            board.choose_voice('1', other, '')
            self.assertEqual(json.loads(self.fetch('/open?p=1&f=guide.md&audio=1')[2])['voice'], 'am_echo')
            self.assertEqual(json.loads(self.fetch('/open?n=plants&f=guide.md&audio=1')[2])['voice'], 'af_heart')

    def test_full_large_markdown_ingestion_is_bounded_and_independent_of_preview(self):
        from colony import document_audio, opener
        board.track(self.root)
        text = '# A long chapter\n\n' + ('A novel needs every word. ' * 16000) + '\n\n## Last chapter\n\nThe very last sentence.'
        self.assertGreater(len(text), opener.LONG)
        (self.root / 'novel.md').write_text(text)
        self.serve()
        status, _, page = self.fetch('/open?n=plants&f=novel.md')
        self.assertEqual(status, 200)
        self.assertIn('Play document', page)
        self.assertNotIn('The very last sentence.', page)
        status, headers, body = self.fetch('/open?n=plants&f=novel.md&audio=1')
        self.assertEqual(status, 200)
        self.assertIn('application/json', headers['Content-Type'])
        got = json.loads(body)
        spoken = ' '.join(b['text'] for b in got['blocks'])
        self.assertEqual(spoken.count('A novel needs every word.'), 16000)
        self.assertTrue(spoken.endswith('The very last sentence.'))
        self.assertGreater(len(got['sections']), 50)
        self.assertEqual(got['sections'][-1]['title'], 'Last chapter')
        self.assertTrue(all(0 < len(b['text']) <= document_audio.CLIP for b in got['blocks']))
        self.assertEqual([j for sec in got['sections'] for j in range(sec['start'], sec['end'])], list(range(len(got['blocks']))))

    def test_heading_sections_ignore_code_and_keep_link_words(self):
        from colony import document_audio
        got = document_audio.ingest('Preface.\n\n# One\nRead [the paper](https://example.invalid).\n```python\n# Not a chapter\nsecret()\n```\nTwo\n---\nThe end.', 'Book')
        self.assertEqual([s['title'] for s in got['sections']], ['Book', 'One', 'Two'])
        text = ' '.join(b['text'] for b in got['blocks'])
        self.assertIn('Read the paper.', text)
        self.assertNotIn('secret', text)
        self.assertNotIn('https:', text)
        giant = 'x' * 30000
        plain = document_audio.ingest(giant, 'Plain', False)
        self.assertEqual(''.join(b['text'] for b in plain['blocks']), giant)
        self.assertTrue(all(len(b['text']) <= document_audio.CLIP for b in plain['blocks']))

    def test_audio_route_keeps_opener_project_and_steward_boundaries(self):
        board.track(self.root)
        (self.root / 'notes.txt').write_text('All the plain words.')
        (self.root / 'raw.png').write_bytes(b'\x89PNG')
        outside = Path(self.tmp.name) / 'outside.txt'
        outside.write_text('private outside')
        (self.root / 'escape.txt').symlink_to(outside)
        self.serve()
        self.assertEqual(json.loads(self.fetch('/open?n=plants&f=notes.txt&audio=1')[2])['blocks'][0]['text'], 'All the plain words.')
        self.assertEqual(self.fetch('/open?n=plants&f=../outside.txt&audio=1')[0], 404)
        self.assertEqual(self.fetch('/open?n=plants&f=escape.txt&audio=1')[0], 404)
        self.assertEqual(self.fetch('/open?n=plants&f=raw.png&audio=1')[0], 400)
        self.assertEqual(self.fetch('/open?n=plants&f=.&audio=1')[0], 400)
        self.assertEqual(self.fetch('/open?p=99&f=notes.txt&audio=1')[0], 404)
        self.assertEqual(self.fetch('/open?n=plants&u=http://example.invalid/&audio=1')[0], 400)
        self.assertEqual(self.fetch('/open?p=steward&f=notes.txt&audio=1')[0], 404, "an old steward link is no project's")

    @unittest.skipUnless(os.environ.get('COLONY_BROWSER_TEST') == '1', 'isolated Chrome/Playwright mounts are needed')
    def test_phone_reader_document_player_and_section_selection(self):
        board.track(self.root)
        (self.root / 'listening.md').write_text('# Opening\nA first sentence. One more sentence.\n\n## Closing\nA final sentence. The end.')
        self.serve()
        result = subprocess.run(['node', str(ROOT / 'tests/document_audio_browser.js'), self.base], text=True,
                                capture_output=True, timeout=45)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('PASS phone document player and sections', result.stdout)


class LineTest(BoardBase):
    """R123, the unheard line: one record on the board of what each project's agent said and what of it was heard,
    which every device and view reads (the person: "if the user hears or reads something in all, it should be
    eliminated from the valid queue of the individual project ... Vice versa"); a test's own, never the real one."""
    SINCE = "2026-10-28T09:00:00Z"

    def setUp(self):
        super().setUp()
        board._LISTEN.clear()
        board._TROUBLE.update(said="", at=0.0, n=0)
        board.home().mkdir(parents=True, exist_ok=True)
        (board.home() / "line.json").write_text(json.dumps({"since": self.SINCE}))
        board.track(self.root)
        self.sessions = {}
        found = patch("colony.context.session", side_effect=lambda root: self.sessions.get(str(Path(root).resolve())))
        found.start()
        self.addCleanup(found.stop)

    @staticmethod
    def at(h, m, s=0):
        return f"2026-10-28T{h:02d}:{m:02d}:{s:02d}Z"

    def project(self, name):
        root = Path(self.tmp.name) / name
        root.mkdir()
        (root / "ROADMAP.md").write_text(ROADMAP)
        board.track(root)
        return root

    def talk(self, root, *said, session="s1"):
        """Lines added to root's transcript in this session: (who, time, text), who being you, colony, say or step."""
        path = Path(self.tmp.name) / f"{Path(root).name}-{session}.jsonl"
        shape = {"you": lambda at, x: {"type": "user", "message": {"content": x}, "timestamp": at},
                 "colony": lambda at, x: {"type": "user", "message": {"content": x}, "timestamp": at},
                 "say": lambda at, x: {"type": "assistant", "message": {"content": [{"type": "text", "text": x}]}, "timestamp": at},
                 "step": lambda at, x: {"type": "assistant", "message": {"content": [
                     {"type": "tool_use", "name": "Bash", "input": {"command": x}}]}, "timestamp": at}}
        with path.open("a") as fh:
            for who, at, text in said:
                fh.write(json.dumps(shape[who](at, text)) + "\n")
        self.sessions[str(Path(root).resolve())] = {"provider": "claude", "id": session, "path": str(path)}
        return path

    def line(self, dev="", arm=""):
        return board.line(board.projects(board.registry()), dev, arm)

    def keys(self, got, p=None):
        return [k for x in got["line"] if p is None or x["p"] == p for k, _ in x["b"]]

    def mark(self, how, keys, dev="desk", view="all"):
        return board.mark_line(board.projects(board.registry()), how, keys, dev, view)

    def bounded_transcript(self, path):
        real_open, test = open, self

        class File:
            def __init__(self, fh): self.fh = fh
            def __enter__(self): return self
            def __exit__(self, *args): self.fh.close()
            def __getattr__(self, name): return getattr(self.fh, name)
            def read(self, n=-1):
                test.assertGreaterEqual(n, 0, 'transcript reads must be bounded')
                return self.fh.read(n)
            def readline(self, n=-1):
                test.assertGreater(n, 0, 'transcript rows must be bounded before allocation')
                return self.fh.readline(n)
            def __iter__(self): return self
            def __next__(self):
                row = self.readline()
                if not row: raise StopIteration
                return row

        def opened(name, *args, **kwargs):
            fh = real_open(name, *args, **kwargs)
            return File(fh) if Path(name) == path and args and args[0] == 'rb' else fh
        return patch('builtins.open', side_effect=opened)

    def test_a_working_note_folds_with_the_work_in_chat_and_leaves_the_line(self):
        """R154: one short line said between steps is the agent's working note. Chat folds it with the work around it
        and reading aloud leaves it out; a report mid-work, and the turn's last words, stay."""
        report = "Where things stand:\n- the download is merged\n- the page waits on you"
        self.assertTrue(board.a_note("Reading the client page's checks next, since two of them changed."))
        self.assertFalse(board.a_note(report))
        self.assertFalse(board.a_note("x" * (board.NOTE + 1)))
        t = self.at(10, 0)
        self.talk(self.root, ("you", t, "Go"), ("say", self.at(10, 1), "Reading the setup script first."),
                  ("step", self.at(10, 2), "cat setup.sh"), ("say", self.at(10, 3), "It never closes its input: fixing that."),
                  ("step", self.at(10, 4), "sed -i s/a/b/ setup.sh"), ("say", self.at(10, 5), report),
                  ("step", self.at(10, 6), "pytest"), ("say", self.at(10, 7), "Tests are running; I'll read the result next."))
        board.line_feed(self.root)
        got = self.line()
        self.assertEqual(self.keys(got), [f"s{t}-4", f"s{t}-6"], "the report and the newest line wait to be heard; the two notes don't")
        self.assertEqual(board.heard_state(self.root)["folded"], {f"s{t}-0", f"s{t}-2"})
        self.assertEqual([r["text"][:5] for r in board.line_text(self.root, turn=t)], ["Where", "Tests"], "a tapped reply leaves them out too")
        feed = board.chat_feed("0", self.root)
        self.assertIn("Ran 2 commands · 2 notes", feed)
        self.assertIn("<li class='note'>It never closes its input: fixing that.</li>", feed)
        self.assertEqual(feed.count("class='say'"), 2, "the report and the newest line, open")
        self.assertIn("Tests are running", feed.split("class='say'")[-1])
        # more work comes: the line that was newest was a note after all, and leaves the line unheard
        self.talk(self.root, ("step", self.at(10, 8), "cat result.txt"), ("say", self.at(10, 9), "All pass. The setup script closes its input now."))
        board.line_feed(self.root)
        self.assertEqual(self.keys(self.line()), [f"s{t}-4", f"s{t}-8"])
        # one already heard stays heard, and is no part of the reply played again
        self.assertNotIn(f"s{t}-6", [k for x in board.heard_list(board.projects(board.registry()))["heard"] for k, _ in x["b"]])
        # a turn that said only working notes (at work, or cut short by the next message) keeps its latest open: the
        # row under it (copy, reply, read aloud) always has a message to take
        u = self.at(11, 0)
        self.talk(self.root, ("you", u, "And the docs?"), ("say", self.at(11, 1), "Reading the docs folder first."),
                  ("step", self.at(11, 2), "ls docs"), ("say", self.at(11, 3), "Two pages name the old flag: fixing both."),
                  ("step", self.at(11, 4), "sed -i s/a/b/ docs/*.md"))
        mine = board.chat_feed("0", self.root).split("And the docs?")[1]
        self.assertEqual(mine.count("class='say'"), 1)
        self.assertIn("Two pages name the old flag", mine.split("class='say'")[1].split("class='turnacts'")[0])
        self.assertIn("<li class='note'>Reading the docs folder first.</li>", mine)
        self.assertIn(f"<button class='reply' data-t='{u}'", mine)

    def test_a_first_seen_historical_session_starts_at_its_end_and_keeps_new_work(self):
        path = self.talk(self.root, ('you', self.at(8, 0), 'Old work'), ('say', self.at(8, 1), 'Old reply'))
        with path.open('r+b') as fh:                  # a large historic tool row, without allocating it
            fh.seek(2_000_000)
            fh.write(b'\n')
        with self.bounded_transcript(path):
            self.assertEqual(self.line()['total'], 0)
            self.assertEqual(board._feed_state(self.root)['offset'], path.stat().st_size)
            board._FEED.clear()                      # the EOF baseline survives a board restart
            self.assertEqual(self.line()['total'], 0)
        self.talk(self.root, ('you', self.at(10, 0), 'New work'), ('say', self.at(10, 1), 'New reply'))
        self.assertEqual([r['text'] for r in board.read(self.root, 'line.jsonl')], [])
        self.assertEqual(self.line()['total'], 1)
        self.assertEqual([r['text'] for r in board.read(self.root, 'line.jsonl')], ['New reply'])

    def test_giant_complete_and_growing_rows_are_discarded_in_bounded_pieces(self):
        from colony import chat
        path = self.talk(self.root, ('you', self.at(10, 0), 'Go'), ('say', self.at(10, 1), 'First'))
        self.line()
        self.talk(self.root, ('step', self.at(10, 2), 'x' * 5000), ('say', self.at(10, 3), 'After giant'))
        with patch.object(chat, 'BIG', 500), self.bounded_transcript(path):
            self.line()
            with path.open('ab') as fh:
                fh.write(b'{"type":"assistant","padding":"' + b'x' * 5000)
            self.line()
            with path.open('ab') as fh:
                fh.write(b'"}\n')
            self.talk(self.root, ('say', self.at(10, 4), 'After growing row'))
            self.line()
            chat.forget(path)
            events = chat.events('claude', path)
        self.assertEqual([r['text'] for r in board.read(self.root, 'line.jsonl')],
                         ['First', 'After giant', 'After growing row'])
        self.assertEqual([text for kind, text, _ in events if kind == 'say'],
                         ['First', 'After giant', 'After growing row'])

    def test_a_large_incremental_feed_keeps_the_start_and_end_of_every_batch(self):
        from colony import chat
        path = self.talk(self.root, ('you', self.at(10, 0), 'Go'), ('say', self.at(10, 1), 'First'))
        self.line()
        for i in range(30):
            self.talk(self.root, ('say', self.at(10, 2, i), f'Fresh {i}'))
        original = chat._tail
        def small_tail(path, keep): return original(path, keep, limit=400)
        with patch.object(chat, 'TAIL', 400), patch.object(chat, '_tail', side_effect=small_tail):
            self.line()
        rows = board.read(self.root, 'line.jsonl')
        self.assertEqual([r['text'] for r in rows], ['First', *[f'Fresh {i}' for i in range(30)]])
        self.assertEqual([r['k'] for r in rows], [f's{self.at(10, 0)}-{i}' for i in range(31)])
        self.assertEqual(board._feed_state(self.root)['offset'], path.stat().st_size)

    def test_an_old_turns_later_prose_keeps_chats_turn_and_part_keys(self):
        from colony import chat
        for provider in ('claude', 'codex'):
            with self.subTest(provider=provider):
                root = self.project(provider)
                path = Path(self.tmp.name) / (provider + '-history.jsonl')
                def write(kind, at, text):
                    if provider == 'claude':
                        content = text if kind == 'you' else [dict(type='text', text=text)] if kind == 'say' else [
                            dict(type='tool_use', name='Bash', input=dict(command=text))]
                        row = dict(type='user' if kind == 'you' else 'assistant', timestamp=at,
                                   message=dict(content=content))
                    else:
                        payload = dict(type='function_call', name='exec', arguments=json.dumps(dict(cmd=text))) if kind == 'step' else dict(
                            type='message', role='user' if kind == 'you' else 'assistant',
                            content=[dict(type='input_text' if kind == 'you' else 'output_text', text=text)])
                        row = dict(type='response_item', timestamp=at, payload=payload)
                    with path.open('a') as fh:
                        fh.write(json.dumps(row) + '\n')
                write('you', self.at(8, 0), 'Old work')
                write('say', self.at(10, 0), 'Old reply')
                write('step', self.at(10, 1), 'inspect')
                self.sessions[str(root.resolve())] = dict(provider=provider, id='old', path=str(path))
                with self.bounded_transcript(path):
                    board.line_feed(root)
                self.assertEqual(board.read(root, 'line.jsonl'), [], 'adoption never queues historical prose')
                self.assertEqual(board._feed_state(root)['offset'], path.stat().st_size)
                stamp = path.stat()
                os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns + 1_000_000))
                board.line_feed(root)
                self.assertEqual(board.read(root, 'line.jsonl'), [], 'touching a baseline does not replay it')
                board._FEED.pop(str(root), None)             # resume from the persisted EOF baseline
                write('say', self.at(12, 0), 'Resumed without a new prompt')
                write('say', self.at(12, 1), 'Finished that old turn')
                board.line_feed(root)
                rows = board.read(root, 'line.jsonl')
                [turn] = chat.turns(chat.events(provider, path))
                expected = [f"s{turn['at']}-{i}" for i, (_, text) in enumerate(turn['items'])
                            if text in ('Resumed without a new prompt', 'Finished that old turn')]
                self.assertEqual([r['k'] for r in rows], expected)
                self.assertEqual([r['text'] for r in rows], ['Resumed without a new prompt', 'Finished that old turn'])

    def test_replaced_or_rewritten_transcripts_at_least_as_large_are_read_again(self):
        for replace in (False, True):
            for grow in (False, True):
                with self.subTest(replace=replace, grow=grow):
                    root = self.project(f'rotation-{int(replace)}-{int(grow)}')
                    path = self.talk(root, ('you', self.at(10, 0), 'Begin'), ('say', self.at(10, 1), 'Before.'))
                    board.line_feed(root)
                    original = path.read_bytes()
                    changed = original.replace(self.at(10, 0).encode(), self.at(11, 0).encode()).replace(
                        self.at(10, 1).encode(), self.at(11, 1).encode()).replace(b'Before.', b'After!!')
                    if grow:
                        changed += json.dumps(dict(type='assistant', timestamp=self.at(11, 2),
                            message=dict(content=[dict(type='text', text='Larger replacement')]))).encode() + b'\n'
                    target = path.with_suffix('.new') if replace else path
                    target.write_bytes(changed)
                    if replace:
                        os.replace(target, path)
                    board._FEED.pop(str(root), None)          # identity checks must survive a board restart
                    with self.bounded_transcript(path):
                        board.line_feed(root)
                    rows = board.read(root, 'line.jsonl')
                    self.assertEqual([r['text'] for r in rows], ['Before.', 'After!!'] + (['Larger replacement'] if grow else []))
                    self.assertEqual([r['k'] for r in rows], [f's{self.at(10, 0)}-0', f's{self.at(11, 0)}-0'] + (
                        [f's{self.at(11, 0)}-1'] if grow else []))

    def test_a_failed_second_batch_retries_each_part_once_with_its_original_key(self):
        from colony import chat
        path = self.talk(self.root, ('you', self.at(10, 0), 'Go'), ('say', self.at(10, 1), 'First'))
        board.line_feed(self.root)
        before = json.loads(json.dumps(board._feed_state(self.root)))
        for i in range(6):
            self.talk(self.root, ('say', self.at(10, 2, i), f'Fresh {i}'))
        original, calls = board.append_rows, []
        def append(root, name, rows):
            calls.append(name)
            if len(calls) == 2:
                raise OSError('second batch unavailable')
            return original(root, name, rows)
        with patch.object(chat, 'TAIL', 400):
            with patch.object(board, 'append_rows', side_effect=append):
                with self.assertRaisesRegex(OSError, 'second batch unavailable'):
                    board.line_feed(self.root)
            failed = json.loads(json.dumps(board._feed_state(self.root)))
            board.line_feed(self.root)
        rows = board.read(self.root, 'line.jsonl')
        self.assertEqual([r['text'] for r in rows], ['First', *[f'Fresh {i}' for i in range(6)]])
        self.assertEqual([r['k'] for r in rows], [f's{self.at(10, 0)}-{i}' for i in range(7)])
        self.assertEqual(failed, before, 'failed reads cannot publish a turn without its matching offset')
        self.assertEqual(board._feed_state(self.root)['offset'], path.stat().st_size)

    def test_a_reply_heard_in_all_is_heard_in_its_project_and_the_other_way_round(self):
        shop = self.project("shop")
        self.talk(self.root, ("you", self.at(10, 0), "water?"), ("say", self.at(10, 1), "Watered the fern."))
        self.talk(shop, ("you", self.at(10, 0), "open?"), ("say", self.at(10, 2), "Open till six."),
                  ("you", self.at(10, 5), "and sunday?"), ("say", self.at(10, 6), "Closed on Sundays."))
        got = self.line()
        self.assertEqual((got["total"], got["projects"]["0"]["n"], got["projects"]["1"]["n"]), (3, 1, 2))
        self.assertEqual([x["w"] for x in got["line"]], ["Watered the fern.", "Open till six.", "Closed on Sundays."], "oldest first")
        # heard while every project is read (All): gone from shop's own line, the one its chat and its chip read
        self.mark("heard", {"1": [f"s{self.at(10, 0)}-0"]}, view="all")
        got = self.line()
        self.assertEqual((got["total"], got["projects"]["1"]["n"]), (2, 1))
        self.assertEqual(self.keys(got, "1"), [f"s{self.at(10, 5)}-0"])
        # and seen in shop's chat: gone from All
        self.mark("seen", {"1": [f"s{self.at(10, 5)}-0"]}, view="chat")
        got = self.line()
        self.assertEqual((got["total"], list(got["projects"])), (1, ["0"]))
        rows = board.read(shop, "heard.jsonl")
        self.assertEqual([(r["how"], r["dev"], r["view"]) for r in rows], [("heard", "desk", "all"), ("seen", "desk", "chat")],
                         "each row says who wrote it: the device and the view")

    def test_seen_counts_only_when_no_device_reading_by_itself_will_read_it(self):
        self.talk(self.root, ("you", self.at(10, 0), "go"), ("say", self.at(10, 1), "Before Auto was on."))
        before = self.keys(self.line())
        # the phone's Auto is on and able to play from 10:05: what lands after that is its to read, not the desk's to see
        self.line(dev="phone", arm=self.at(10, 5))
        self.talk(self.root, ("say", self.at(10, 6), "After it was on."))
        after = [k for k in self.keys(self.line()) if k not in before]
        got = self.mark("seen", {"0": before + after})
        self.assertEqual((got["marked"], got["refused"]), ({"0": before}, {"0": after}), "the backlog the phone won't read is seen")
        # the phone in "tap to resume" (it let the audio go, or play() was refused) says so as it looks: nothing is held
        self.line(dev="phone", arm="")
        self.assertEqual(self.mark("seen", {"0": after})["marked"], {"0": after})
        self.assertEqual(self.line()["total"], 0)
        # nor does a phone that stopped looking hold anything a minute on
        self.talk(self.root, ("say", self.at(10, 7), "Later still."))
        self.line(dev="phone", arm=self.at(10, 5))
        board._LISTEN["phone"] = (board._LISTEN["phone"][0], time.time() - board.CLAIM - 1)
        self.assertEqual(self.mark("seen", {"0": self.keys(self.line())})["refused"], {})
        # heard and skipped are what the reading device itself writes: never held
        self.talk(self.root, ("say", self.at(10, 8), "Heard on the phone."))
        self.line(dev="phone", arm=self.at(10, 5))
        self.assertEqual(self.mark("heard", {"0": self.keys(self.line())}, dev="phone")["refused"], {})

    def test_arrival_is_judged_by_each_parts_own_time_not_its_turns(self):
        # a turn begun at 10:00 whose second part came at 10:20: Auto armed at 10:10 reads that part, as it landed after
        self.talk(self.root, ("you", self.at(10, 0), "long job"), ("say", self.at(10, 1), "Starting.\nThe build is the long part."),
                  ("step", self.at(10, 2), "make"), ("say", self.at(10, 20), "Done after the build."))   # (two lines: no working note)
        [reply] = self.line(dev="phone", arm=self.at(10, 10))["line"]
        self.assertEqual(reply["b"], [[f"s{self.at(10, 0)}-0", self.at(10, 1)], [f"s{self.at(10, 0)}-2", self.at(10, 20)]],
                         "each part with its own time, the step between counted as Chat counts it")
        got = self.mark("seen", {"0": [k for k, _ in reply["b"]]})
        self.assertEqual((got["marked"], got["refused"]), ({"0": [f"s{self.at(10, 0)}-0"]}, {"0": [f"s{self.at(10, 0)}-2"]}))

    def test_the_line_counts_replies_not_their_parts(self):
        self.talk(self.root, ("you", self.at(10, 0), "go"), ("say", self.at(10, 1), "One."), ("say", self.at(10, 2), "Two."),
                  ("say", self.at(10, 3), "Three."), ("you", self.at(10, 4), "and?"), ("say", self.at(10, 5), "Four."))
        got = self.line()
        self.assertEqual((got["total"], [len(x["b"]) for x in got["line"]]), (2, [3, 1]))
        self.mark("heard", {"0": [f"s{self.at(10, 0)}-0", f"s{self.at(10, 0)}-1"]})
        got = self.line()
        self.assertEqual((got["total"], got["line"][0]["b"]), (2, [[f"s{self.at(10, 0)}-2", self.at(10, 3)]]),
                         "a reply is heard once every part of it is")

    def test_the_line_begins_when_it_goes_live_and_leaves_out_notices_to_every_project_and_carry_overs(self):
        (board.home() / "line.json").unlink()
        self.talk(self.root, ("you", "2026-10-27T10:00:00Z", "old"), ("say", "2026-10-27T10:01:00Z", "Said before the line."))
        self.assertEqual(self.line()["total"], 0, "what came before it counts as heard")
        since = json.loads((board.home() / "line.json").read_text())["since"]
        self.assertAlmostEqual(board.iso_epoch(since), time.time(), delta=60, msg="the moment it went live")
        (board.home() / "line.json").write_text(json.dumps({"since": self.SINCE}))
        shop, seeds = self.project("shop"), self.project("seeds")
        notice = "[colony] Usage is at 98%: winding down."
        for root in (self.root, shop, seeds):     # one notice to them all: their replies are the same reply many times over
            self.talk(root, ("colony", self.at(11, 0), notice), ("say", self.at(11, 1), "Noted, pausing."))
        self.talk(self.root, ("colony", self.at(12, 0), "[colony] Context carry-over (refresh)\n<colony-carry>x</colony-carry>"),
                  ("say", self.at(12, 1), "Carried over: the fern."),
                  ("colony", self.at(12, 30), "[colony] You have mail."), ("say", self.at(12, 31), "Read the mail."))
        self.assertEqual([x["w"] for x in self.line()["line"]], ["Read the mail."], "a notice to one project is its own")
        # a project leaves the board: the notice now reached two, and its replies stay out, on record as left out
        reg = board.registry()
        reg["projects"] = [p for p in reg["projects"] if Path(p).name != "seeds"]
        board.save_registry(reg)
        self.assertEqual(len(board.projects(board.registry())), 2)
        self.assertEqual([x["w"] for x in self.line()["line"]], ["Read the mail."], "old replies don't come back as new")
        self.assertEqual([r["how"] for r in board.read(self.root, "heard.jsonl") if r["k"] == f"s{self.at(11, 0)}-0"], ["wide"])

    def test_a_reply_stays_in_the_line_past_the_next_message_its_tenth_part_and_a_new_session(self):
        self.talk(self.root, ("you", self.at(10, 0), "list them"), *[("say", self.at(10, 1, n), f"Part {n}.") for n in range(12)])
        self.assertEqual([len(x["b"]) for x in self.line()["line"]], [12], "no cap on its parts")
        self.talk(self.root, ("you", self.at(10, 5), "thanks"))
        self.assertEqual(self.line()["total"], 1, "the person's next message doesn't take it")
        # the session's last words come after the last look, then the session changes, and again while no page is open
        self.talk(self.root, ("say", self.at(10, 6), "Last words of the first session."))
        self.talk(self.root, ("you", self.at(10, 7), "new"), ("say", self.at(10, 8), "First of the second."), session="s2")
        board.feed_all(board.projects(board.registry()))           # the feeder's pass
        self.talk(self.root, ("you", self.at(10, 9), "third"), ("say", self.at(10, 10), "First of the third."), session="s3")
        self.assertEqual([x["w"] for x in self.line()["line"]],
                         ["Part 0.", "Last words of the first session.", "First of the second.", "First of the third."])
        # and the board restarted: the record is on disk, and the feed goes on from where it was
        board._REC.clear(), board._FEED.clear(), board._OPEN.clear()
        self.talk(self.root, ("you", self.at(10, 11), "more"), ("say", self.at(10, 12), "After the restart."), session="s3")
        self.assertEqual(self.line()["total"], 5)
        self.assertEqual(len(board.read(self.root, "line.jsonl")), 12 + 4, "every part once")

    def test_the_feed_reads_only_what_was_added_and_a_failed_pass_is_logged(self):
        from colony import chat
        path = self.talk(self.root, ("you", self.at(10, 0), "go"), ("say", self.at(10, 1), "One."))
        self.line()
        read, real = [], chat.events
        with patch.object(chat, "events", side_effect=lambda key, p: read.append(Path(p).read_text()) or real(key, p)):
            self.line()
            self.assertEqual(read, [], "unchanged: a stat, nothing read")
            self.talk(self.root, ("say", self.at(10, 2), "Two."))
            self.line()
        self.assertEqual(len(read), 1)
        self.assertNotIn("One.", read[0], "only the line it gained")
        self.assertIn("Two.", read[0])
        self.assertEqual(json.loads((self.root / ".board" / "line-feed.json").read_text())["offset"], path.stat().st_size)
        with patch.object(chat, "events", side_effect=OSError("disk gone")):
            self.talk(self.root, ("say", self.at(10, 3), "Three."))
            board.feed_all(board.projects(board.registry()))
            board.feed_all(board.projects(board.registry()))
        log = (board.home() / "line-errors.log").read_text().splitlines()
        self.assertEqual(len(log), 1, "never silent, and not again and again")
        self.assertIn("plants: OSError: disk gone", log[0])

    def test_clear_undoes_only_its_own_rows_for_ten_minutes(self):
        shop = self.project("shop")
        self.talk(self.root, ("you", self.at(10, 0), "a"), ("say", self.at(10, 1), "Fern."))
        self.talk(shop, ("you", self.at(10, 0), "b"), ("say", self.at(10, 2), "Till six."), ("say", self.at(10, 3), "Sundays off."))
        got = self.line()
        fern, six, sun = self.keys(got, "0")[0], *self.keys(got, "1")
        clear = self.mark("cleared", {"0": [fern], "1": [six, sun]})["clear"]
        self.assertTrue(clear)
        self.assertEqual(self.line()["total"], 0)
        # another device, not yet told, hears one of them: written, so undoing the Clear leaves it heard
        self.assertEqual(self.mark("heard", {"1": [sun]}, dev="phone")["marked"], {"1": [sun]})
        self.talk(self.root, ("you", self.at(10, 5), "c"), ("say", self.at(10, 6), "New, heard after the Clear."))
        self.mark("heard", {"0": self.keys(self.line())})
        self.assertEqual(board.unclear(board.projects(board.registry()), clear), 2)
        self.assertEqual(sorted(self.keys(self.line())), sorted([fern, six]), "only that Clear's rows go")
        self.assertEqual(board.unclear(board.projects(board.registry()), clear), 0, "once")
        later = self.mark("cleared", {"0": [fern]})["clear"]
        with patch.object(board.time, "time", return_value=time.time() + board.UNDO + 1):
            self.assertEqual(board.unclear(board.projects(board.registry()), later), 0, "ten minutes on, it stands")
        self.assertTrue(all(r["how"] != "unheard" for r in board.read(self.root, "heard.jsonl")), "no row un-hears a part")

    def test_history_includes_played_read_and_skipped_but_not_cleared_or_waiting(self):
        self.talk(self.root, *[x for n in range(5) for x in (("you", self.at(10, n * 2), f"q{n}"),
                                                              ("say", self.at(10, n * 2 + 1), f"Answer {n}."))])
        replies = self.line()["line"]
        for reply, how in zip(replies, ("heard", "seen", "skipped", "cleared")):
            self.mark(how, {"0": [k for k, _ in reply["b"]]})
        history = board.heard_list(board.projects(board.registry()))["heard"]
        self.assertEqual({x["w"] for x in history}, {f"Answer {n}." for n in range(3)})
        self.assertEqual([x["w"] for x in self.line()["line"]], ["Answer 4."])

    def test_replay_writes_nothing_and_the_heard_list_holds_the_last_heard(self):
        self.talk(self.root, *[x for n in range(3) for x in (("you", self.at(10, n * 2), f"q{n}"),
                                                              ("say", self.at(10, n * 2 + 1), f"Answer {n}."))])
        for x in self.line()["line"]:
            self.mark("heard", {"0": [k for k, _ in x["b"]]})
        record = (self.root / ".board" / "heard.jsonl").read_text()
        heard = board.heard_list(board.projects(board.registry()))["heard"]
        self.assertEqual([x["w"] for x in heard], ["Answer 2.", "Answer 1.", "Answer 0."], "the last heard first")
        self.assertEqual(board.line_text(self.root, turn=heard[0]["t"]),
                         [{"k": heard[0]["b"][0][0], "at": self.at(10, 5), "text": "Answer 2."}])
        self.mark("heard", {"0": [heard[0]["b"][0][0]]})
        self.assertEqual((self.root / ".board" / "heard.jsonl").read_text(), record, "heard again: nothing written")

    def test_the_poll_is_small_unchanged_is_a_line_and_two_hundred_waiting_answer_cold_within_300ms(self):
        at = lambda n, s: f"2026-10-28T1{n // 60}:{n % 60:02d}:{s:02d}Z"
        self.talk(self.root, *[x for n in range(200) for x in (
            ("you", at(n, 0), f"question {n}"), ("say", at(n, 1), f"Answer {n}, " + "with words " * 40),
            ("step", at(n, 2), "ls"), ("say", at(n, 3), f"And more on {n}."))])
        self.line()                                             # fed, as the feeder would have
        from http.server import ThreadingHTTPServer
        server = ThreadingHTTPServer(("127.0.0.1", 0), board.Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        base = f"http://127.0.0.1:{server.server_address[1]}"
        from colony import chat
        board._REC.clear(), board._FEED.clear(), board._OPEN.clear(), chat._seen.clear()     # as after a restart
        t0 = time.time()
        r = urllib.request.urlopen(base + "/chat/line?dev=phone")
        body = r.read()
        took = time.time() - t0
        got = json.loads(body)
        self.assertEqual(got["total"], 200)
        self.assertLess(took, 0.3, f"a cold look with 200 waiting took {took * 1000:.0f} ms")
        self.assertLess(len(body), 80_000, "keys, counts and first words: the words come as a reply is about to be read")
        self.assertNotIn("with words " * 10, body.decode())
        with self.assertRaises(urllib.error.HTTPError) as same:
            urllib.request.urlopen(urllib.request.Request(base + "/chat/line?dev=phone", headers={"If-None-Match": r.headers["ETag"]}))
        self.assertEqual(same.exception.code, 304, "unchanged: not sent again")
        first = got["line"][0]
        text = json.loads(urllib.request.urlopen(base + "/chat/text?p=0&k=" + ",".join(urllib.parse.quote(k) for k, _ in first["b"])).read())
        self.assertEqual([b["text"][:9] for b in text["blocks"]], ["Answer 0,", "And more "])
        r = urllib.request.urlopen(urllib.request.Request(base + "/chat/heard", data=urllib.parse.urlencode(
            {"how": "cleared", "keys": json.dumps({"0": [k for x in got["line"] for k, _ in x["b"]]}), "dev": "phone"}).encode()))
        clear = json.loads(r.read())["clear"]
        self.assertEqual(json.loads(urllib.request.urlopen(base + "/chat/line").read())["total"], 0, "a Clear of all 400 parts")
        r = urllib.request.urlopen(urllib.request.Request(base + "/chat/unclear", data=urllib.parse.urlencode({"clear": clear}).encode()))
        self.assertEqual(json.loads(r.read())["back"], 400)

    def test_the_boards_own_threads_stop_when_their_home_changes(self):
        # a test's board, started in the process running the tests, outlived its test: its feeder and its look at https
        # went on with the person's real home, their projects and their Tailscale Serve (2026-10-28). Each now keeps the
        # board it began with; here its home is taken in the middle of a pass, as a test's teardown takes it.
        from colony import serving, voice
        mine, other = os.environ["COLONY_BOARD_HOME"], str(Path(self.tmp.name) / "another-home")
        took = lambda: os.environ.__setitem__("COLONY_BOARD_HOME", other)
        fed, looked, said = [], [], []
        with patch.object(board, "feed_all", side_effect=lambda plist, wait=True, only=None: (fed.append((str(board.home()), str(only))), took())):
            feeder = threading.Thread(target=board.line_keep, args=(0.01,), daemon=True)
            feeder.start()
            feeder.join(2)
        os.environ["COLONY_BOARD_HOME"] = mine
        self.assertFalse(feeder.is_alive(), "the feeder stops")
        self.assertEqual(fed, [(mine, mine)], "after one pass, its own board's")
        with patch.object(board, "line_feed", side_effect=lambda root, wait=True: self.fail("another board's projects fed")):
            board.feed_all([self.root], only=other)
        board.set_setting("tailscale", "colony.tail1.ts.net")
        with patch.object(serving, "restore", side_effect=lambda port: (looked.append(str(board.home())), took())), \
                patch.object(serving, "EVERY", 0.01):
            https = threading.Thread(target=serving.keep, args=(8791,), daemon=True)
            https.start()
            https.join(2)
        os.environ["COLONY_BOARD_HOME"] = mine
        self.assertFalse(https.is_alive(), "the look at https stops: nothing asked of Tailscale for another's settings")
        self.assertEqual(looked, [mine])
        with patch.object(voice, "ready", return_value=True), patch.object(voice, "speak", side_effect=lambda text, v=None: (said.append(v), took())):
            voice.make_samples()
        os.environ["COLONY_BOARD_HOME"] = mine
        self.assertEqual(len(said), 1, "the voices' samples stop with their board")

    def test_the_player_is_the_line_a_pill_at_rest_and_a_bar_while_reading(self):
        js, chat, css = board.player_js(), board.CHAT, board.CSS
        # gone (plan §3): ■ everywhere, the inline Auto and its menu, Read from and Across, the ⚙ in the bar
        for gone in ("PICON.stop", "cpstop", "cpcog", "Read from", "Across", "cpsource"):
            self.assertNotIn(gone, js)
        # the follow switch is back, as a button of its own beside the pill and in the bar (R161), not nested in the pill
        self.assertIn("<div class='cpminirow'>\" + FOLLOW('cpfollowidle') + \"<button type='button' class='cppill'", js)
        for gone in ("cpreturn", "cpgrace", "cptextstatus", "Audio only"):
            self.assertNotIn(gone, js)
        for gone in ("automenu", "button.auto", "P.stop", "button.cont", "button.hold", "button.skip"):
            self.assertNotIn(gone, chat)
        self.assertNotIn(".automenu", css)
        self.talk(self.root, ("you", self.at(10, 0), "go"), ("say", self.at(10, 1), "Done."))
        with patch("colony.context.session", return_value=self.sessions[str(self.root.resolve())]):
            feed = board.chat_feed("0", self.root)
        self.assertIn("class='listen'", feed)
        for gone in ("class='auto'", "class='cont'", "class='hold'", "class='skip'"):
            self.assertNotIn(gone, feed, "▷ alone under a reply")
        # the pill: the count, a ring and "Auto · 5" while Auto is on and able to play, "tap to resume" where it can't
        self.assertIn("const say = aloud() ? (autoPaused() ? 'Auto paused · ' + n : held2 ? 'Auto · tap to resume' : 'Auto · ' + n) : String(n);", js)
        self.assertIn(".cppill.on { border-color:var(--accent)", css)
        self.assertIn("on(pill, 'click', () => { if (aloud() && !able() && !autoPaused()) return resume('the pill'); openSheet(); });", js)
        # Auto is one switch, every project's: a chip filters the rows and Play, and arrivals are judged by their own time
        self.assertIn("const shownLine = () => { const xs = visible(), p = chipOf(xs); return p ? xs.filter((x) => x.p === p) : xs; };", js)
        self.assertIn("const fresh = visible().filter((x) => x.b.some(([, at]) => Date.parse(at) >= armed));", js)
        self.assertNotIn("chipOf", js.split("function arrivals()")[1].split("\n  }\n")[0], "a chip never narrows Auto")
        # the trial: this device's own marks are written too, so going back replays nothing
        self.assertIn("put('heard:' + name,", js)
        self.assertIn("put('heardto:' + name, top)", js)
        # ▷ on the reply being read: ❚❚ holds it, ▷ goes on where it stopped (Continue is gone); another reply starts
        self.assertIn("if (s && s.t === t) return P.hold(s.playing && !s.paused);", chat)
        self.assertIn("return P.read(view, np ? [{t, k: t, at: '', text: np.dataset.say}] : turn(t)); }", chat)
        self.assertIn("if (!playing) { if (!want) { byVoice = false; takeUp(); prime(); begin(N.j, N.piece); }", js)
        # the phone's pause while a box has the keyboard is the dictation hold; Send waits for blur and its grace
        self.assertIn("if (boxed()) { why = 'dictation'; byVoice = true; quietSoon();", js)
        self.assertNotIn("goOn('Send')", js)
        # a refused play() says tap to resume, never a silent pause; and the resume window is two hours
        self.assertIn("const refused = (what, cause) => { if (!N) return; paused = true; why = 'phone'; letGo = {why: 'refused'", js)
        self.assertIn("const LONG = 2 * 3600e3;", js)
        self.assertIn("if (!autoPaused() && stopAt && Date.now() - stopAt >= LONG) {", js)
        # a locked phone: the silence between replies lets go only after two quiet hours; the lock screen's stop pauses
        self.assertIn("O.si.call(window, () => { if (resting && !N && Date.now() - resting > LONG) {", js)
        self.assertIn("['stop', () => hold(true, 'lock screen')]", js)
        self.assertIn("ms.playbackState = N ? (playing && !paused ? 'playing' : 'paused')", js)
        self.assertIn("{title: 'Waiting for replies', artist: 'colony', album: 'colony'}", js)
        # no gap while the next is made: the silent element (way G of /lab/lockplay) holds every wait, the player never
        # switches to the silence (the old bridge let go on the person's locked iPhone once a wait reached 14 s)
        self.assertIn("if (waits.length) return Promise.all(waits).then(sound);", js, "no gap while the next is made")
        self.assertIn("const hum = new Audio(); hum.loop = true; hum.src = SILENT;", js)
        self.assertNotIn("bridge()", js)
        self.assertNotIn("player.loop = true", js)
        self.assertIn("restStop('the phone stopped the silence')", js)
        # nothing leaves the line for having been on screen: only heard, skipped or cleared (the person, Nov 19: they
        # came upon replies they wanted to hear, and the chat took them out)
        self.assertNotIn("P.seen(", chat)
        self.assertNotIn("seen(p, ks)", js)
        # Audio + text: each sentence about to be heard in view, never scrolled back up, and marked softly
        self.assertIn("if (c >= LEAD + had / all * (d - LEAD)) i = m;", js)
        self.assertIn("if (by > 0) { stick = false; scrollReading(() => window.scrollBy({top: by, behavior: 'smooth'})); } };", chat)
        self.assertIn("if (r) shine(r);", chat)
        # the mark: a glow in two layers of the page's own, the new one fading in as the one before fades out
        self.assertIn("was.classList.remove('on');", chat)
        self.assertIn("place(g, r); g.classList.remove('on'); void g.offsetWidth; g.classList.add('on'); };", chat)
        self.assertIn("const [el, r] = find(k, said, false); shine(r); if (!el) return;", chat, "one move, one fade")
        self.assertNotIn("new Highlight(", chat, "no browser highlight: Safari left the sentence before still marked")
        self.assertIn(".cpglow i { position:absolute; border-radius:7px; background:var(--accent); box-shadow:0 0 9px 4px var(--accent) }", css)
        self.assertNotIn("mix-blend-mode", css, "no blend: Safari on the iPhone drew its colour solid over the words")
        # what the live trial reads off the phone: each pause and let-go with its cause, and how long the page was hidden
        self.assertIn("navigator.sendBeacon('/chat/measure'", js)
        self.assertIn("restStop('two quiet hours')", js)


REAL_SLEEP = time.sleep
# Claude Code 2.1.312's folder trust question: its cancel first and focused, and Esc cancels it, which exits the program
TRUST = (" Accessing workspace:\n\n /home/tester/new\n\n Is this a project you created or one you trust?\n\n"
         " ❯ No, exit\n   Yes, I trust this folder\n\n Enter to confirm · Esc to cancel")


class Boxes:
    """Stand-ins for consoles' typing boxes, as their program shows them: typing goes into a box, Enter sends what is
    there (or is swallowed), and keys typed at a program not yet up are kept for its box, their Enter lost, as Claude
    Code did on a fresh machine. Each box: text, up (its box on screen), shown (its screen while it isn't: blank, or a
    start-up question), age (seconds since its console started), sent (what left it), keys (keys pressed)."""

    def __init__(self, slow=0.0):
        self.boxes, self.slow, self.guard, self.buffer = {}, slow, threading.Lock(), ""

    def box(self, name, **kw):
        b = self.boxes.setdefault(name, dict(text="", up=True, shown="", age=100.0, sent=[], keys=[], early="", swallow=0))
        b.update(kw)
        return b

    def come_up(self, name):
        """Its program is up: its box shows, with whatever was typed at it before."""
        b = self.box(name)
        b.update(up=True, text=b["early"] + b["text"], early="", shown="")

    def run(self, args, **k):
        b = self.box(args[args.index("-t") + 1]) if "-t" in args else None
        if args[:2] == ["tmux", "send-keys"] and "-X" not in args:
            if "-l" in args:
                for ch in args[-1]:
                    with self.guard:
                        b["text" if b["up"] else "early"] += ch
                    if self.slow:
                        REAL_SLEEP(self.slow)
            else:
                for key in args[args.index("-t") + 2:]:
                    b["keys"].append(key)
                    if key == "Enter" and b["up"]:
                        if b["swallow"]:
                            b["swallow"] -= 1
                        elif b["text"]:
                            with self.guard:
                                b["sent"].append(b["text"])
                                b["text"] = ""
        elif args[:2] == ["tmux", "load-buffer"]:
            self.buffer = k.get("input", "")
        elif args[:2] == ["tmux", "paste-buffer"] and b["up"]:
            b["text"] += self.buffer
        return subprocess.CompletedProcess(args, 0, "", "")

    def on(self):
        from contextlib import ExitStack
        stack, claude = ExitStack(), providers.get("claude")
        for target, attr, fake in ((console, "running", lambda n: True),
                                   (console, "draft", lambda n: self.box(n)["text"] if self.box(n)["up"] else None),
                                   (console, "screen", lambda n: "" if self.box(n)["up"] else self.box(n)["shown"]),
                                   (console, "age", lambda n: self.box(n)["age"]),
                                   (console, "_input_identity", lambda n: 'fixture-console:' + n),
                                   (console, "provider", lambda n: claude),
                                   (console.subprocess, "run", self.run),
                                   (console.time, "sleep", lambda s: REAL_SLEEP(min(s, 0.01)))):
            stack.enter_context(patch.object(target, attr, side_effect=fake))
        return stack


class FirstRunTest(BoardBase):
    """What a newcomer met on a fresh machine (2026-10-28): the steward's setup waited minutes on a line typed into it
    before it was up; the person's first message was lost behind that line; a project added on the board never spoke
    first; the steward named an address the board didn't answer; a question an agent asked never waited on the person."""

    def hook(self, root, *args, payload=None):
        return subprocess.run([sys.executable, "-m", "colony", *args], cwd=root, capture_output=True, text=True,
                              input=json.dumps(payload or {}), env=dict(os.environ, PYTHONPATH=str(ROOT)))

    # -- 1. the steward's first-time setup starts by itself, once its box is up

    def test_a_console_coming_up_is_waited_for_and_its_start_up_question_left_to_the_watcher(self):
        boxes = Boxes()
        boxes.box("s", up=False, shown=TRUST, age=2.0)
        threading.Timer(0.3, boxes.come_up, ["s"]).start()        # the watcher answers its folder's trust
        with boxes.on():
            self.assertTrue(console.paste_into("s", "Hi! What should I do first?", answer=True, wait=5))
        self.assertEqual(boxes.box("s")["sent"], ["Hi! What should I do first?"])
        self.assertNotIn("Escape", boxes.box("s")["keys"], "Esc on its trust question would have exited the program")
        boxes.box("t", up=False, shown=TRUST, age=2.0)
        board.set_setting("trust", "off")                          # the person answers start-up questions themselves
        with boxes.on():
            self.assertFalse(console.paste_into("t", "Hi!", answer=True, wait=5))
        self.assertEqual((boxes.box("t")["keys"], boxes.box("t")["early"]), ([], ""), "left alone, nothing typed")

    # -- 2. the person's first message is never lost behind colony's own line

    def test_colonys_line_left_unsent_is_sent_and_then_the_persons_message(self):
        boxes = Boxes()
        boxes.box("s", text="[colony] You have mail.")                   # typed at a program still starting, its Enter lost
        with boxes.on(), patch.object(console, '_input_identity', return_value='fixture-console'):
            with console._typing('s'):
                console._record_input('s', "[colony] You have mail.")
            self.assertTrue(console.paste_into("s", "Hi! I'm new to colony. What should I do first?", answer=True))
            self.assertTrue(console.type_into("s", "[colony] You have mail."))
        self.assertEqual(boxes.box("s")["sent"], ["[colony] You have mail.", "Hi! I'm new to colony. What should I do first?",
                                                  "[colony] You have mail."])
        boxes.box("u", text="[colony] You have mail.")
        with boxes.on(), patch.object(console, '_input_identity', return_value='fixture-console'):
            with console._typing('u'):
                console._record_input('u', '[colony] You have mail.')
            self.assertTrue(console.type_into("u", "[colony] You have mail."))
        self.assertEqual(boxes.box("u")["sent"], ["[colony] You have mail."], "the same line is never sent twice")

    def test_two_messages_typed_at_once_each_arrive_whole(self):
        boxes = Boxes(slow=0.002)
        person = "Hi! I'm new to colony and just installed it. What should I do first?"
        with boxes.on():
            watcher = threading.Thread(target=console.type_into, args=("s", "[colony] You have mail."))
            watcher.start()
            while not boxes.box("s")["text"]:
                REAL_SLEEP(0.001)                                # the watcher's line half typed
            self.assertTrue(console.paste_into("s", person, answer=True))
            watcher.join()
        self.assertEqual(sorted(boxes.box("s")["sent"]), sorted(["[colony] You have mail.", person]))

    def test_a_message_a_console_still_starting_cant_take_waits_and_says_why(self):
        board.track(self.root)
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), board.Handler)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        port = httpd.server_address[1]
        try:
            with patch.object(board.console, "ensure", return_value="s"), \
                    patch.object(board.console, "paste_into", return_value=False), \
                    patch.object(board.console, "live", return_value=True), \
                    patch.object(board.console, "asking", return_value=False), \
                    patch.object(board.console, "draft", return_value=None):
                req = urllib.request.Request(f"http://127.0.0.1:{port}/chat/send", data=b"p=0&text=hello",
                                             headers={"Host": f"127.0.0.1:{port}"})
                with urllib.request.urlopen(req) as r:
                    self.assertEqual((r.status, r.read().decode()), (202, "Waiting to go in: its console isn't showing its box yet."))
            from colony import outbox
            feed = board.chat_feed("0", self.root)
            self.assertIn("<div class='msg you waiting'", feed, "in the conversation, as waiting")
            self.assertIn(">hello<div class='waitwhy'>Waiting to go in: its console isn&#x27;t showing its box yet.</div>", feed)
            self.assertIn("class='quiet wback'>Take back</button>", feed)
            self.assertIn("fetch('/chat/unsend'", board.CHAT)
            self.assertIn("r.status === 202", board.CHAT, "a wait is not a send: no lost-message timer for it")
            outbox.take(self.root, outbox.waiting(self.root)[0]["id"])
            # an empty box that would not take it: said as that, never as a draft in the way, and in the board's log
            with patch.object(board.console, "ensure", return_value="s"), \
                    patch.object(board.console, "paste_into", return_value=False), \
                    patch.object(board.console, "live", return_value=True), \
                    patch.object(board.console, "asking", return_value=False), \
                    patch.object(board.console, "draft", return_value=""), \
                    patch.object(board.console, "snapshot", return_value={"state": "working", "lines": ["Compacting"]}):
                req = urllib.request.Request(f"http://127.0.0.1:{port}/chat/send", data=b"p=0&text=hello",
                                             headers={"Host": f"127.0.0.1:{port}"})
                with urllib.request.urlopen(req) as r:
                    self.assertEqual((r.status, r.read().decode()), (202, "Waiting to go in: its console didn't take it yet. Trying again."))
            logged = (board.home() / "chat-measure.log").read_text()
            self.assertIn('"when": "send-refused"', logged)
            self.assertIn("didn't take the message in time", logged, "the refusal as it was, kept in the log")
            self.assertIn('"waits": true', logged)
            self.assertIn("Compacting", logged)
        finally:
            httpd.shutdown()
            httpd.server_close()

    def test_a_message_handed_over_that_never_reaches_the_conversation_comes_back_to_the_box(self):
        board.track(self.root)
        page = board.render(board.registry(), 0, "chat")
        self.assertIn("mine.sent = Date.now()", page, "the moment the board said it was handed over")
        self.assertIn("Date.now() - p.sent > LOST && !seen(p)", page, "long not in the conversation")
        self.assertIn("if (!gone.length || box.querySelector('.chatlive.busy')) return;", page, "nor at work on it")
        self.assertIn("Not delivered: it never reached the conversation. It is back in the box: send it again.", page)
        self.assertIn("refresh(); lost(); }, 1500);", page)

    # -- 3. a project added on the board speaks first, and a restart with nothing new types nothing

    def new_project(self, name):
        root = Path(self.tmp.name) / name
        root.mkdir()
        board.track(root)
        return root

    def test_a_project_added_on_the_board_is_given_its_first_turn(self):
        root = self.new_project("recipes")
        [begin] = board.open_notes(root)
        self.assertEqual(begin.get("onboarding"), "vision")
        start = self.hook(root, "notes", "--deliver", "--session",
                          payload={"session_id": "s1", "hook_event_name": "SessionStart", "source": "startup"})
        self.assertNotIn("The person has just added this project", start.stdout, "not handed over as it starts")
        self.assertIsNone(board.notes(root)[0]["delivered_at"])
        boxes = Boxes()
        with boxes.on(), patch.object(console, "snapshot", return_value={"state": "idle", "lines": []}):
            monitor.Watcher().mail()
        self.assertEqual(boxes.box(console.session_name(root))["sent"], ["[colony] You have an update from Colony."])
        prompt = self.hook(root, "notes", "--deliver", payload={"prompt": "[colony] You have an update from Colony."})
        self.assertIn("The person has just added this project", prompt.stdout, "its first turn brings it")

    def test_a_restart_with_no_new_notes_types_nothing(self):
        board.track(self.root)
        board.set_setting("messaging", "on")
        board.add_note(self.root, None, "Earlier note, not yet acted on", author="person")
        board.append(self.root, mail.FILE, {"type": "message", "id": "m1", "at": board.now(), "from": "other",
                                            "to": self.root.name, "text": "Which columns?", "ask": True, "re": None})
        self.hook(self.root, "notes", "--deliver", payload={"prompt": "[colony] You have mail."})   # handed over then
        start = self.hook(self.root, "notes", "--deliver", "--session",
                          payload={"session_id": "s2", "hook_event_name": "SessionStart", "source": "resume"})
        self.assertIn("Still open from earlier", start.stdout, "the backlog comes back as it starts")
        self.assertIn("Which columns?", start.stdout)
        boxes = Boxes()
        boxes.box(console.session_name(self.root), age=5.0)       # just restarted
        with boxes.on(), patch.object(console, "snapshot", return_value={"state": "idle", "lines": []}):
            monitor.Watcher().mail()
        self.assertEqual({n: b["sent"] for n, b in boxes.boxes.items() if b["sent"]}, {},
                         "what it already saw, and standing context, wake nothing")

    def test_consoles_that_start_together_are_woken_one_per_look(self):
        roots = [self.new_project(n) for n in ("one", "two")]
        boxes = Boxes()
        for r in roots:
            boxes.box(console.session_name(r), age=3.0)
        watcher = monitor.Watcher()
        with boxes.on(), patch.object(console, "snapshot", return_value={"state": "idle", "lines": []}):
            watcher.mail()
            woken = [r.name for r in roots if boxes.box(console.session_name(r))["sent"]]
            self.assertEqual(len(woken), 1, "not both in the same moment")
            watcher.mail()
        self.assertEqual([len(boxes.box(console.session_name(r))["sent"]) for r in roots], [1, 1], "the other next look")

    # -- 4. every address given is where the board answers

    def test_where_the_board_answers_is_how_it_runs_not_the_setting(self):
        board.set_setting("lan", "on")                             # a board from before: its home network on
        (board.home() / "server.json").write_text(json.dumps(["--port", "8792", "--local"]))
        (board.home() / "listening.json").write_text(json.dumps({"pid": os.getpid(), "port": 8792, "lan": False}))
        self.assertFalse(board.reach(), "started with --local: this machine only, whatever the setting says")
        out = self.cli("urls").stdout
        self.assertNotIn("From your network:    http", out)
        self.assertIn("colony settings lan on, then colony restart", out, "advice that works")
        self.cli("settings", "lan", "on")
        self.assertIn("--lan", json.loads((board.home() / "server.json").read_text()), "the restart takes it up")
        self.assertIn("off until colony restart", self.cli("urls").stdout, "until then it answers this machine only")
        board.set_setting("lan", "off")
        self.assertIn("--local", json.loads((board.home() / "server.json").read_text()))
        (board.home() / "listening.json").write_text(json.dumps({"pid": os.getpid(), "port": 8792, "lan": True}))
        self.assertTrue(board.reach(), "started with --lan, the setting off: the running board answers the network")

    # -- 5. a question the agent said it asks waits on the person, though its transcript lags

    def transcript(self, *rows):
        path = Path(self.tmp.name) / "turn.jsonl"
        path.write_text("".join(json.dumps(r) + "\n" for r in rows))
        return path

    def test_the_turns_last_words_come_from_the_hook_while_the_transcript_still_lags(self):
        board.track(self.root)
        path = self.transcript({"type": "user", "uuid": "p", "message": {"content": "No mushrooms, please."}},
                               {"type": "assistant", "uuid": "a1", "message": {"content": [
                                   {"type": "tool_use", "name": "Bash", "input": {"command": "colony needs-you"}}]}})
        board.mark_needs_you(self.root)                               # its words are on their way to the transcript
        last = "Here's my draft of the vision. Does the vision sound right?"
        r = self.hook(self.root, "turn", payload={"transcript_path": str(path), "last_assistant_message": last})
        self.assertEqual(r.returncode, 0, r.stderr)
        [ask] = board.asks(self.root)
        self.assertEqual(ask["text"], last)
        self.assertEqual([w["kind"] for w in board.waiting_items(self.root, {"state": "idle", "lines": []})], ["ask"])

    def test_a_turn_whose_words_cant_be_read_keeps_the_agents_word_until_one_can_or_the_person_answers(self):
        board.track(self.root)
        path = self.transcript({"type": "user", "uuid": "p", "message": {"content": "go on"}})
        board.mark_needs_you(self.root)
        with patch.object(providers, "TURN_WAIT", 0.2):
            self.assertEqual(providers.get("claude").turn_text({"transcript_path": str(path)}), (None, ""))
        self.hook(self.root, "turn", payload={"transcript_path": str(path)})
        self.assertEqual(board.asks(self.root), [])
        self.assertTrue((self.root / ".board" / "needs-you").exists(), "kept, not spent on nothing")
        self.hook(self.root, "turn", payload={"last_assistant_message": "Shall I go on with the export?"})
        self.assertEqual([a["text"] for a in board.asks(self.root)], ["Shall I go on with the export?"])
        board.mark_needs_you(self.root)
        self.hook(self.root, "turn", payload={"transcript_path": str(path)})        # unread again: kept
        self.hook(self.root, "notes", "--deliver", payload={"prompt": "yes, go on"})  # the person answers
        self.hook(self.root, "turn", payload={"last_assistant_message": "Done: the export has its columns."})
        self.assertEqual(board.asks(self.root), [], "their answer answered the kept word too")

    def test_a_transcript_written_just_after_the_hook_runs_is_read_again_for_its_words(self):
        path = self.transcript({"type": "user", "uuid": "p", "message": {"content": "tidy it"}})
        line = {"type": "assistant", "uuid": "a9", "message": {"content": [{"type": "text", "text": "Keep the old column?"}]}}

        def later(f, row):                                         # written as the hook is already reading
            with f.open("a") as fh:
                fh.write(json.dumps(row) + "\n")
        threading.Timer(0.3, later, [path, line]).start()
        self.assertEqual(providers.get("claude").turn_text({"transcript_path": str(path)}), ("a9", "Keep the old column?"))
        rollout = Path(self.tmp.name) / "rollout.jsonl"
        rollout.write_text(json.dumps({"type": "response_item", "payload": {"type": "message", "role": "user",
                                       "content": [{"type": "input_text", "text": "tidy it"}]}}) + "\n")
        said = {"type": "response_item", "payload": {"type": "message", "role": "assistant",
                                                     "content": [{"type": "output_text", "text": "Which format?"}]}}
        threading.Timer(0.3, later, [rollout, said]).start()
        self.assertEqual(providers.get("codex").turn_text({"turn_id": "t1", "transcript_path": str(rollout)}),
                         ("t1", "Which format?"), "Codex without its last words: its rollout, read again")


class ReaderLookTest(HoursBase):
    """What is new to see, by the person's last look (P2), and colony's audit of every page, which never counts as one
    (plan §8)."""

    def test_new_to_see_is_a_since_line_while_newer_than_their_last_look_never_a_standing_block(self):
        (self.root / "brief.md").write_text("# Brief\n")
        pins.add(self.root, "brief.md", "The brief", by="agent")
        with self.clock(10, day=5):
            showcase.add(self.root, "Seen already", "shown before their last look")
        with self.clock(14, day=6):
            board.render(board.registry(), 0)                          # their last look, yesterday
        with self.clock(9):
            x = showcase.add(self.root, "The brief, shown", "the plan in one read", link="brief.md")
        with self.clock(15):
            page = board.render(board.registry(), 0)
        since = page.split("Since you were last here")[1].split("</div>")[0]
        self.assertIn(f"new to see: <a href='/open?n=plants&amp;f=brief.md&amp;s={x['id']}'>The brief, shown</a>", since,
                      "a line in Since, linked through the opener")
        self.assertNotIn("Seen already", since, "only what is newer than their last look")
        self.assertNotIn("New to see</h", page, "no standing block calling one entry new for weeks")
        library = page.split("<div class='pinned' id='pinned'>")[1]
        self.assertNotIn("Not under a heading", library, "the Overview's Library: a direct list, its newest")
        self.assertIn("<span class='pt'>📄 The brief</span>", library)

    def test_the_audit_reads_every_page_and_file_without_counting_as_the_persons_look(self):
        # plan §8: "the crawl of every pin and entry must not count as the person's look ... a test proves the records
        # are unchanged after it and that an unseen showing is still new"
        (self.root / "brief.md").write_text("# Brief\n\nSee [the gear](gear.md).\n")
        (self.root / "gear.md").write_text("# Gear\n")
        with self.clock(14, day=6):
            board.render(board.registry(), 0)                          # the person's last look, yesterday
        with self.clock(9):
            x = showcase.add(self.root, "The brief, shown", "the plan in one read", link="brief.md")
            pins.add(self.root, "gear.md", "Gear", by="agent")
        records = lambda: {name: (board.home() / name).read_bytes() for name in ("today.json",)}
        before = records()
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), board.Handler)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        base = f"http://127.0.0.1:{httpd.server_address[1]}"
        get = lambda path, **h: urllib.request.urlopen(urllib.request.Request(base + path, headers=dict(
            {"Sec-Fetch-Mode": "navigate", "Sec-Fetch-Dest": "document"}, **h))).read().decode("utf-8", "replace")
        audit = {"X-Colony-Audit": "read-only"}
        with self.clock(15):                                           # the audit, today
            pages = [get(path, **audit) for path in ("/?p=0", "/?p=0&view=library", "/?p=0&view=showcase", "/sweep")]
            links = {html.unescape(h) for page in pages for h in re.findall(r"href='(/open\?[^'#]+)", page)}
            self.assertTrue({f"/open?n=plants&f=brief.md&s={x['id']}", "/open?n=plants&f=gear.md"} <= {l.split("&pin=")[0] for l in links})
            for link in links:
                self.assertIn("<", get(link, **audit))
        self.assertEqual(records(), before, "their hours and their last looks, as they were")
        with self.clock(9, day=8):                                    # the person's own look, the next day
            look = get("/?p=0")
        self.assertIn(f"new to see: <a href='/open?n=plants&amp;f=brief.md&amp;s={x['id']}'", look,
                      "an unseen showing is still new: the audit's look was never taken for theirs")
        self.assertNotEqual(records(), before, "their own look is kept")
        seen = (board.home() / "today.json").read_bytes()
        with self.clock(10, day=8):                                   # only straight from this machine
            get("/?p=0", **audit, **{"Tailscale-User-Login": "person@example.com"})
        self.assertNotEqual((board.home() / "today.json").read_bytes(), seen,
                            "through Tailscale Serve, with the person's identity on it, a look is always theirs")


class WakeTest(BoardBase):
    """R122: a timed wake lands as a note in the project's conversation when it comes due, kept in its .board."""

    def setUp(self):
        super().setUp()
        board.track(self.root)
        from colony import wakes
        self.wakes = wakes
        self.state = {"state": "idle"}
        self.typed = []
        for name, fake in (("snapshot", lambda root, lines=6, name=None: {"state": self.state["state"], "lines": []}),
                           ("type_into", hearing(self.typed)), ("ensure", lambda *a, **k: None)):
            stand_in = patch.object(console, name, side_effect=fake)
            stand_in.start()
            self.addCleanup(stand_in.stop)

    @staticmethod
    def local(y, mo, d, h, mi):
        return time.mktime((y, mo, d, h, mi, 0, 0, 0, -1))

    def rows(self, kind=None):
        return [r for r in board.read(self.root, "wakes.jsonl") if kind is None or r["type"] == kind]

    def watch(self, at, w=None):
        """One pass of a watcher, its clock fixed at `at`."""
        w = w or monitor.Watcher()
        with patch.object(hours, "clock", return_value=at):
            w.tick()
        return w

    def test_at_in_and_every_schedule_in_local_time_with_tomorrow_rollover(self):
        now = self.local(2026, 10, 28, 15, 0)
        w = self.wakes.make(self.root, "the build", at="14:00", now=now)
        self.assertEqual(board.epoch(w["due"]), self.local(2026, 10, 29, 14, 0), "past today: tomorrow, local")
        w = self.wakes.make(self.root, "the reply", at="16:30", now=now)
        self.assertEqual(board.epoch(w["due"]), self.local(2026, 10, 28, 16, 30), "still to come today: today")
        w = self.wakes.make(self.root, "the price", at="2026-11-02T09:15", now=now)
        self.assertEqual(board.epoch(w["due"]), self.local(2026, 11, 2, 9, 15), "an ISO date-time is local")
        w = self.wakes.make(self.root, "month end", at="23:30", now=self.local(2026, 10, 31, 23, 45))
        self.assertEqual(board.epoch(w["due"]), self.local(2026, 11, 1, 23, 30), "tomorrow across a month's end")
        w = self.wakes.make(self.root, "deploy", within="2h", now=now)
        self.assertEqual(board.epoch(w["due"]), now + 7200)
        w = self.wakes.make(self.root, "daily", within="30m", every="1d", now=now)
        self.assertEqual((board.epoch(w["due"]), w["every"]), (now + 1800, 86400))
        w = self.wakes.make(self.root, "hourly", every="1h", now=now)
        self.assertEqual(board.epoch(w["due"]), now + 3600, "--every alone: first due one step from now")
        self.assertEqual(self.wakes.duration("1h30m"), 5400)
        self.assertEqual(self.wakes.span(5400), "1h30m")

    def test_nothing_under_five_minutes_and_nothing_unreadable(self):
        now = self.local(2026, 10, 28, 15, 0)
        for kw in (dict(within="4m"), dict(within="1m", every="1d"), dict(within="1h", every="2m"),
                   dict(at="15:03"), dict(at="2026-10-28T14:00"), dict(within="soon"), dict(at="25:00"), {},
                   dict(within="1h", at="16:00")):
            with self.subTest(**kw), self.assertRaises(ValueError):
                self.wakes.make(self.root, "x", now=now, **kw)
        with self.assertRaises(ValueError):
            self.wakes.make(self.root, "  ", within="1h", now=now)
        self.assertEqual(self.wakes.make(self.root, "x", within="5m", now=now)["why"], "x", "five minutes is allowed")
        self.assertEqual(len(self.rows("made")), 1, "a refused wake leaves no row")

    def test_a_due_wake_waits_for_idle_at_any_hour_then_fires_once_as_a_note(self):
        night = self.local(2026, 10, 29, 2, 0)
        self.wakes.make(self.root, "check the nightly build", at="01:00", now=night - 7200)
        self.state["state"] = "working"
        self.watch(night)
        self.assertEqual(self.rows("fired"), [], "while its console works it waits")
        self.state["state"] = "needs you"
        self.watch(night + 60)
        self.assertEqual(self.rows("fired"), [], "a question on its screen is the person's: it waits")
        self.state["state"] = "idle"
        w = self.watch(self.local(2026, 10, 29, 2, 2))
        self.assertEqual(len(self.rows("fired")), 1)
        note = [n for n in board.open_notes(self.root) if n.get("kind") == "wake"]
        self.assertEqual(len(note), 1)
        self.assertEqual(note[0]["author"], "colony")
        self.assertTrue(note[0]["text"].startswith("[colony] Wake: check the nightly build (set 2026-10-29 00:00 by you)"),
                        note[0]["text"])
        self.assertEqual(self.typed, ["[colony] You have an update from Colony."], "handed over with a prompt, as notes are")
        self.watch(self.local(2026, 10, 29, 9, 0), w)
        self.assertEqual(len(self.rows("fired")), 1, "fired once")
        self.assertEqual(self.wakes.waiting(self.root), [])

    def test_kept_across_a_restart_and_once_after_downtime_and_every_repeats_from_its_firing(self):
        start = self.local(2026, 10, 28, 9, 0)
        self.wakes.make(self.root, "the queue", within="1h", every="1h", now=start)
        self.watch(start + 600)
        self.assertEqual(self.rows("fired"), [], "not yet due")
        # the board is down for five hours; a new Watcher (a restart) finds the wake in .board and fires it once
        back = start + 5 * 3600 + 120
        self.watch(back, monitor.Watcher())
        fired = self.rows("fired")
        self.assertEqual(len(fired), 1, "five missed hours fire once, not five times")
        self.assertEqual(board.epoch(fired[0]["next"]), back + 3600, "the next is an hour from this firing")
        self.watch(back + 1800)
        self.assertEqual(len(self.rows("fired")), 1)
        self.watch(back + 3600)
        self.assertEqual(len(self.rows("fired")), 2)
        self.assertEqual(len([n for n in board.notes(self.root) if n.get("kind") == "wake"]), 2)
        self.assertEqual(len(self.rows("made")), 1, "made recorded once; each firing its own row, for counting use")

    def test_cancel_from_the_cli_and_from_the_page(self):
        env = dict(os.environ, PYTHONPATH=str(ROOT), COLONY_PROJECT=str(self.root))
        run = lambda *a: subprocess.run([sys.executable, "-m", "colony", "wake", *a], cwd=self.root, capture_output=True,
                                        text=True, env=env)
        made = run("--in", "2h", "check the deploy")
        self.assertEqual(made.returncode, 0, made.stderr)
        self.assertIn("Kept as w", made.stdout)
        named = run("plants", "--at", "2099-12-01T09:00", "--every", "1d", "the daily look")
        self.assertEqual(named.returncode, 0, named.stderr)
        self.assertEqual(run("--in", "1m", "too soon").returncode, 2)
        listed = run("--list").stdout
        self.assertIn("check the deploy", listed)
        self.assertIn("every 1d", listed)
        first, second = [w["id"] for w in self.wakes.waiting(self.root)]
        self.assertEqual([r["by"] for r in self.rows("made")], ["agent", "agent"])
        self.assertEqual(run("--cancel", first).returncode, 0)
        self.assertEqual(run("--cancel", first).returncode, 2, "no longer waiting")
        self.assertEqual([w["id"] for w in self.wakes.waiting(self.root)], [second])
        page = board.render(board.registry(), 0, "overview")
        self.assertIn("Timed wakes", page)
        self.assertIn("the daily look", page)
        self.assertIn(html.escape(self.wakes.when(self.wakes.waiting(self.root)[0]), quote=True), page)
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), board.Handler)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:{httpd.server_address[1]}/wake",
                                                      data=urllib.parse.urlencode(dict(p=0, id=second)).encode())).close()
        self.assertEqual(self.wakes.waiting(self.root), [])
        self.assertEqual([r["by"] for r in self.rows("cancelled")], ["agent", "person"])
        self.assertNotIn("Timed wakes", board.render(board.registry(), 0, "overview"), "none waiting: nothing shown")
        self.assertIn(second, board.open_notes(self.root)[-1]["text"], "its agent hears the person cancelled it")

    def test_a_codex_project_hears_it_the_same_way(self):
        board.project_settings(self.root, {"provider": "codex"})
        now = self.local(2026, 10, 28, 9, 0)
        self.wakes.make(self.root, "look at the benchmark run", within="30m", now=now)
        self.watch(now + 1900)
        self.assertEqual(self.typed, ["[colony] You have an update from Colony."])
        from colony import context
        hook = json.dumps({"hook_event_name": "UserPromptSubmit", "prompt": self.typed[0]})
        heard = subprocess.run([sys.executable, "-m", "colony", "notes", "--deliver", "--console", "codex"], input=hook,
                               cwd=self.root, capture_output=True, text=True,
                               env=dict(os.environ, PYTHONPATH=str(ROOT), COLONY_PROJECT=str(self.root),
                                        COLONY_CONSOLE=context.seat(self.root)))
        self.assertIn("[colony] Wake: look at the benchmark run", heard.stdout, heard.stderr)


class SecretsTest(BoardBase):
    VALUES = {"claude-token": "distinctive-claude-secret", "connections/shop.env": "TOKEN=distinctive-connection-secret",
              "bench/aa-key": "distinctive-bench-secret", "console-token": "distinctive-console-secret",
              "page-secret": "distinctive-page-secret"}

    def setUp(self):
        super().setUp()
        self.person = Path(self.tmp.name) / "person"
        env = patch.dict(os.environ, HOME=str(self.person), CLAUDE_CONFIG_DIR=str(self.person / ".claude"),
                         CODEX_HOME=str(self.person / ".codex"))
        env.start()
        self.addCleanup(env.stop)

    def read_secrets(self):
        import hmac
        from colony import bench, connections
        self.assertEqual(providers.get("claude").token(), self.VALUES["claude-token"])
        self.assertEqual(connections.keys("shop"), {"TOKEN": "distinctive-connection-secret"})
        self.assertEqual(bench.aa_key(), self.VALUES["bench/aa-key"])
        self.assertEqual(console.token(), self.VALUES["console-token"])
        page = self.root / "page.html"
        expected = hmac.new(self.VALUES["page-secret"].encode(),
                            f"{self.root.resolve()}|{page.resolve()}".encode(), "sha256").hexdigest()[:32]
        self.assertEqual(board.page_sig(self.root, page), expected)

    def assert_home_has_no_secrets(self):
        for p in board.home().rglob("*"):
            if p.is_file():
                for value in self.VALUES.values():
                    self.assertNotIn(value.split("=")[-1].encode(), p.read_bytes(), str(p))

    def test_each_writer_keeps_its_secret_outside_the_board_home(self):
        from colony import bench, connections
        providers.get("claude").set_token(self.VALUES["claude-token"])
        connections.set_key("shop", "TOKEN", "distinctive-connection-secret")
        connections.set_key("shop", "TOKEN", "distinctive-project-secret", self.root)
        bench.set_key(self.VALUES["bench/aa-key"])
        with patch.object(console.secrets, "token_urlsafe", return_value=self.VALUES["console-token"]), \
                patch.object(board.random_secrets, "token_hex", return_value=self.VALUES["page-secret"]):
            console.token()
            board.page_sig(self.root, self.root / "page.html")
        folder = board.secrets()
        self.assertEqual(folder, board.home().with_name("home-secrets"))
        self.assertEqual(stat.S_IMODE(folder.stat().st_mode), 0o700)
        for name, value in self.VALUES.items():
            self.assertEqual((folder / name).read_text().strip(), value)
        for p in folder.rglob("*"):
            if p.is_file():
                self.assertEqual(stat.S_IMODE(p.stat().st_mode), 0o600, str(p))
        self.assertEqual(connections.keys("shop", self.root), {"TOKEN": "distinctive-project-secret"})
        self.read_secrets()
        self.assert_home_has_no_secrets()
        for p in board.home().rglob("*"):
            if p.is_file():
                self.assertNotIn(b"distinctive-project-secret", p.read_bytes())
        self.assertFalse((self.person / ".config/colony").exists())

    def test_legacy_secrets_move_once_and_readers_keep_the_same_values(self):
        from colony import connections
        for name, value in self.VALUES.items():
            old = board.home() / name
            old.parent.mkdir(parents=True, exist_ok=True)
            old.write_text(value)
        own = board.home() / "connections" / "shop" / "old-project.env"
        own.parent.mkdir()
        own.write_text("TOKEN=distinctive-project-secret")
        records = board.home() / "bench/records.jsonl"
        records.write_text("nonsecret benchmark data")
        self.read_secrets()
        folder = board.secrets()
        self.assertEqual(records.read_text(), "nonsecret benchmark data")
        self.assertEqual((connections.keys_dir() / "shop/old-project.env").read_text(), "TOKEN=distinctive-project-secret")
        before = {p: (p.stat().st_ino, p.stat().st_mtime_ns) for p in folder.rglob("*") if p.is_file()}
        self.read_secrets()
        self.assertEqual(before, {p: (p.stat().st_ino, p.stat().st_mtime_ns) for p in before})
        for name in board.SECRET_PATHS:
            self.assertFalse((board.home() / name).exists(), name)
        for p in folder.rglob("*"):
            self.assertEqual(stat.S_IMODE(p.stat().st_mode), 0o700 if p.is_dir() else 0o600, str(p))
        self.assert_home_has_no_secrets()

    def test_default_is_the_machine_config_folder(self):
        with patch.dict(os.environ):
            os.environ.pop("COLONY_BOARD_HOME", None)
            folder = board.secrets()
            self.assertEqual(folder, self.person / ".config/colony")
            self.assertEqual(stat.S_IMODE(folder.stat().st_mode), 0o700)
            (folder / "console-token").write_text("existing")
            self.assertEqual(console.token(), "existing")

    def test_override_and_read_only_resolution(self):
        folder = Path(self.tmp.name) / "separate-secrets"
        with patch.dict(os.environ, COLONY_SECRETS_HOME=str(folder)):
            self.assertEqual(board.secrets(create=False), folder)
            self.assertFalse(folder.exists())
            providers.get("claude").set_token("private")
            self.assertEqual((folder / "claude-token").read_text().strip(), "private")
            folder.chmod(0o755)
            board.secrets()
            self.assertEqual(stat.S_IMODE(folder.stat().st_mode), 0o700)

    def test_child_programs_keep_the_same_secrets_folder(self):
        from colony import autostart, cli, codex_remote, connections
        folder = Path(self.tmp.name) / "chosen-secrets"
        with patch.dict(os.environ, COLONY_SECRETS_HOME=str(folder)):
            env = codex_remote.environment(self.root, self.person / "codex-project", self.person / ".codex")
            self.assertEqual(env["COLONY_SECRETS_HOME"], str(folder))
            self.assertIn(f"COLONY_SECRETS_HOME={folder}", cli._tmux_env())
            with patch.object(autostart, "search_path", return_value="/usr/bin"):
                self.assertIn(f'Environment="COLONY_SECRETS_HOME={folder}"', autostart.unit())
            with patch.object(connections, "servers", return_value={"shop": {}}):
                args = connections.codex_args(self.root)
                forwarded = next(a for a in args if a.startswith("mcp_servers.shop.env_vars="))
                self.assertIn('"COLONY_SECRETS_HOME"', forwarded)
        # Remote Codex always sets COLONY_BOARD_HOME, even when its parent used the default. Pin the secret
        # location too, so its connections do not mistake that for a separate test board.
        with patch.dict(os.environ):
            os.environ.pop("COLONY_BOARD_HOME", None)
            expected = board.secrets()
            env = codex_remote.environment(self.root, self.person / "codex-project", self.person / ".codex")
            with patch.dict(os.environ, env, clear=True):
                self.assertEqual(board.secrets(), expected)

    def test_migration_merges_connections_without_replacing_existing_keys(self):
        folder = board.secrets()
        (folder / "connections").mkdir()
        (folder / "connections/new.env").write_text("TOKEN=new")
        (folder / "console-token").write_text("same")
        (board.home() / "connections").mkdir()
        (board.home() / "connections/old.env").write_text("TOKEN=old")
        (board.home() / "console-token").write_text("same")
        board.secrets()
        self.assertEqual((folder / "connections/new.env").read_text(), "TOKEN=new")
        self.assertEqual((folder / "connections/old.env").read_text(), "TOKEN=old")
        self.assertFalse((board.home() / "connections").exists())
        self.assertFalse((board.home() / "console-token").exists())
        (board.home() / "console-token").write_text("different")
        with self.assertRaisesRegex(RuntimeError, "Different secrets exist"):
            board.secrets()
        self.assertEqual((folder / "console-token").read_text(), "same")
        self.assertEqual((board.home() / "console-token").read_text(), "different")


class MigrateTest(BoardBase):
    """R127: colony migrate packs colony's home, the projects on the board and its shelf, their conversations and the
    program into one archive, leaving out sign-ins, keys and what the new machine makes again; unpacked under the same
    home, everything is back byte for byte."""

    ENV = ("HOME", "COLONY_BOARD_HOME", "CLAUDE_CONFIG_DIR", "CODEX_HOME", "COLONY_CODEX_SOURCE_HOME", "XDG_CONFIG_HOME")
    SECRETS = {".claude/.credentials.json": "SECRET-claude-sign-in", ".codex/auth.json": "SECRET-codex-sign-in",
               "colony/claude-token": "SECRET-long-lived-token", "colony/console-token": "SECRET-console",
               "colony/page-secret": "SECRET-pages", "colony/bench/aa-key": "SECRET-aa-key",
               "colony/connections/gmail.env": "TOKEN=SECRET-gmail",
               "colony/connections/ebay/0123456789abcdef.env": "TOKEN=SECRET-ebay",
               "colony/codex-remote/def456/auth.json": "SECRET-a-copied-codex-sign-in",
               "colony/repair/codex/auth.json": "SECRET-a-copied-repair-sign-in"}

    def setUp(self):
        super().setUp()
        from colony import migrate
        self.migrate = migrate
        self._env = {k: os.environ.get(k) for k in self.ENV}
        self.k = Path(self.tmp.name) / "k"                 # the person's home, in miniature
        for k in self.ENV[2:]:
            os.environ.pop(k, None)
        os.environ.update(HOME=str(self.k), COLONY_BOARD_HOME=str(self.k / "colony"))   # not ~/.config/colony:
        # there its tmux sessions would take the plain names of the person's own board (board.scoped)
        self.disk = Path(self.tmp.name) / "disk"            # the other disk the archive goes to
        k, home = self.k, self.k / "colony"
        self.alpha, self.job, self.old = k / "Projects" / "alpha", k / "JOB", k / "old"
        self.program = k / "Projects" / "colony"
        self.gamma, self.elsewhere = self.program / "projects" / "gamma", k / "elsewhere"
        self.helper = home / "agents" / "helper-x"
        files = {
            # a project on the board, with what is made again and a key of its own
            "Projects/alpha/notes.md": "plans", "Projects/alpha/.env": "API_KEY=project-own",
            "Projects/alpha/run.sh": "#!/bin/sh\necho hi\n", "Projects/alpha/node_modules/x/index.js": "x",
            "Projects/alpha/.venv/pyvenv.cfg": "home = /usr/bin", "Projects/alpha/.venv/lib/site.py": "pass",
            "Projects/alpha/src/__pycache__/a.cpython-312.pyc": "pyc", "Projects/alpha/src/a.py": "print(1)",
            "Projects/alpha/.board/notes.jsonl": "", "JOB/cv.md": "cv", "old/README.md": "archived work",
            "elsewhere/shared.md": "where helper-x works",
            # the program's checkout, a project inside it, and a cache that says it is one
            "Projects/colony/pyproject.toml": "[project]\nname='colony'\n", "Projects/colony/colony/__init__.py": "",
            "Projects/colony/.pytest_cache/CACHEDIR.TAG": migrate.CACHE_TAG.decode() + "\n",
            "Projects/colony/.pytest_cache/v/cache/lastfailed": "{}",
            "Projects/colony/projects/gamma/ROADMAP.md": "# Roadmap\n", "Projects/colony/projects/gamma/.board/x": "",
            # colony's home: what's kept, and what the new machine makes again
            "colony/voice.json": "{}", "colony/bench/records.jsonl": "{}\n",
            "colony/voice/env/pyvenv.cfg": "home = /usr/bin", "colony/voice/env/bin/python": "",
            "colony/voice/kokoro-v1.0.onnx": "model", "colony/voice/voices-v1.0.bin": "voices",
            "colony/voice/cache/a.wav": "clip", "colony/voice/samples/b.wav": "sample",
            "colony/context-cache/c.json": "{}", "colony/line-scratch/d.jsonl": "",
            "colony/monitor/CLAUDE.md": "the steward's brief",
            "colony/agents/helper-x/.board/settings.json": json.dumps({"workdir": str(k / "elsewhere")}),
            "colony/codex-remote/abc123/sessions/2026/10/rollout-1.jsonl": '{"type":"session_meta"}\n',
            "colony/codex-remote/abc123/config.toml": "model = 'x'\n",
            "colony/codex-remote/abc123/cache/catalog.json": "{}",
            "colony/codex-remote/abc123/tmp/arg0": "", "colony/codex-remote/abc123/shell_snapshots/s.sh": "",
            "colony/codex-remote/abc123/.tmp/plugins/README.md": "Codex's plugin clone",
            "stray/rollout-9.jsonl": '{"type":"session_meta"}\n',
            # Claude Code: the board's conversations, the steward's, a helper's worktree's, and someone else's
            f".claude/projects/{migrate.claude_key(k / 'Projects' / 'alpha')}/s1.jsonl":
                '{"type":"user","message":{"role":"user","content":"hello alpha"}}\n',
            f".claude/projects/{migrate.claude_key(k / 'Projects' / 'alpha')}--claude-worktrees-w1/s2.jsonl": "{}\n",
            f".claude/projects/{migrate.claude_key(home)}-monitor/s3.jsonl": "{}\n",
            f".claude/projects/{migrate.claude_key(k / 'Projects' / 'zeta')}/s4.jsonl": "not on the board\n",
            ".claude/settings.json": "{}", **self.SECRETS}
        for rel, text in files.items():
            (k / rel).parent.mkdir(parents=True, exist_ok=True)
            (k / rel).write_text(text)
        (self.alpha / "run.sh").chmod(0o755)
        (self.alpha / "notes.md").chmod(0o664)
        (self.alpha / "latest").symlink_to("notes.md")
        (home / "codex-remote" / "abc123" / "auth.json").symlink_to(k / ".codex" / "auth.json")
        os.utime(self.alpha / "notes.md", (1700000000.123456, 1700000000.123456))
        os.utime(k / "stray" / "rollout-9.jsonl", (time.time() - 3600,) * 2)    # a conversation at rest, not mid-work
        from colony import autostart
        self.units = autostart.path().parent                 # a project's own service, enabled, and colony's
        (self.units / "default.target.wants").mkdir(parents=True)
        (self.units / "alpha-watch.service").write_text("[Service]\nExecStart=/bin/true\n")
        (self.units / "default.target.wants" / "alpha-watch.service").symlink_to("../alpha-watch.service")
        (self.units / autostart.unit_name()).write_text("[Service]\nExecStart=colony board\n")
        subprocess.run(["git", "init", "-q", str(self.program)], check=True)
        board.save_registry({"projects": [str(self.alpha), str(self.job), str(self.helper)],
                             "roots": [str(self.program / "projects")], "hidden": [],
                             "settings": {"messaging": False, "active_hours": "off", "lan": False}})
        (home / "archived.json").write_text(json.dumps({str(self.old): {"at": "2026-10-01T00:00:00Z", "why": "done"}}))
        (home / "conversations.json").write_text(json.dumps({str(self.job): {"transcript": str(k / "stray" / "rollout-9.jsonl")}}))
        for name, fake in (("program", lambda: self.program), ("_crontab", lambda: "15 2 * * * /home/k/JOB/nightly.sh\n")):
            stand_in = patch.object(migrate, name, side_effect=fake)
            stand_in.start()
            self.addCleanup(stand_in.stop)

    def tearDown(self):
        for k, v in self._env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        super().tearDown()

    def members(self, archive):
        with self.migrate._Reading(archive) as r:
            names = [m.name for m in r.members()]
            r.whole = True
        return {"/" + n for n in names}

    def pack(self):
        said = []
        archive = self.migrate.pack(self.disk, say=said.append)
        return archive, "\n".join(said)

    def test_pack_takes_the_right_paths_and_leaves_out_sign_ins_keys_and_what_is_made_again(self):
        archive, said = self.pack()
        self.assertTrue(archive.name.endswith(".tar.zst" if shutil.which("zstd") else ".tar.gz"))
        got, k, home = self.members(archive), self.k, self.k / "colony"
        alpha_talk = k / ".claude" / "projects" / self.migrate.claude_key(self.alpha)
        for kept in (self.alpha / "notes.md", self.alpha / ".env", self.alpha / "latest", self.alpha / "src" / "a.py",
                     self.job / "cv.md", self.old / "README.md", self.elsewhere / "shared.md",
                     self.program / "pyproject.toml", self.gamma / "ROADMAP.md", home / "board.json",
                     home / "voice.json", home / "bench" / "records.jsonl", home / "monitor" / "CLAUDE.md",
                     home / "agents" / "helper-x" / ".board" / "settings.json",
                     home / "codex-remote" / "abc123" / "sessions" / "2026" / "10" / "rollout-1.jsonl",
                     home / "codex-remote" / "abc123" / "auth.json",           # the link to the person's sign-in, not it
                     alpha_talk / "s1.jsonl", Path(str(alpha_talk) + "--claude-worktrees-w1") / "s2.jsonl",
                     k / ".claude" / "projects" / (self.migrate.claude_key(home) + "-monitor") / "s3.jsonl",
                     k / "stray" / "rollout-9.jsonl", self.units / "alpha-watch.service"):
            self.assertIn(str(kept), got)
        from colony import autostart
        for left in [k / rel for rel in self.SECRETS] + [
                home / "connections", self.alpha / "node_modules", self.alpha / ".venv", self.alpha / "src" / "__pycache__",
                self.program / ".pytest_cache", home / "voice" / "env", home / "voice" / "kokoro-v1.0.onnx",
                home / "voice" / "voices-v1.0.bin", home / "voice" / "cache", home / "voice" / "samples",
                home / "context-cache", home / "line-scratch", home / "codex-remote" / "abc123" / "cache",
                home / "codex-remote" / "abc123" / "tmp", home / "codex-remote" / "abc123" / "shell_snapshots",
                home / "codex-remote" / "abc123" / ".tmp",
                k / ".claude" / "settings.json", k / ".claude" / "projects" / self.migrate.claude_key(k / "Projects" / "zeta"),
                self.units / autostart.unit_name(), self.units / "default.target.wants"]:
            self.assertFalse({g for g in got if g == str(left) or g.startswith(str(left) + "/")}, left)
        # not one secret's words anywhere in the archive or beside it
        stream = subprocess.run(["zstd", "-dc", str(archive)], capture_output=True).stdout if archive.suffix == ".zst" \
            else __import__("gzip").decompress(archive.read_bytes())
        beside = b"".join(p.read_bytes() for p in self.disk.glob("*.json"))
        for text in self.SECRETS.values():
            self.assertNotIn(text.split("=")[-1].encode(), stream + beside)
        self.assertIn(b"project-own", stream, "a project's own key file is packed with it, as it needs it to run")
        self.assertIn("Never packed", said)
        self.assertIn("look like keys", said)
        self.assertTrue((self.disk / "colony.pyz").is_file())
        self.assertIn(f"python3 {self.disk / 'colony.pyz'} migrate --unpack {archive}", said)

    def test_secrets_in_their_new_folder_are_listed_and_never_packed(self):
        current = board.secrets()
        disk = self.disk
        # Cover the sibling folder, and an override inside a packed project: both use the same exclusion list.
        for folder in (current, self.alpha / "private"):
            with self.subTest(folder=folder):
                if folder != current:
                    shutil.move(str(current), str(folder))
                self.disk = disk / folder.name
                with patch.dict(os.environ, COLONY_SECRETS_HOME=str(folder)):
                    archive, said = self.pack()
                    with self.migrate._Reading(archive) as reader:
                        content = b"".join(reader.tar.extractfile(m).read() for m in reader.members() if m.isfile())
                        reader.whole = True
                    for value in self.SECRETS.values():
                        self.assertNotIn(value.split("=")[-1].encode(), content)
                    note = json.loads(next(self.disk.glob("*.manifest.json")).read_text())
                    listed = {r["path"] for r in note["left_out"]["sign_ins_and_keys"]}
                    for name in board.SECRET_PATHS:
                        self.assertIn(str(folder / name), listed)
                        self.assertIn("~/" + str((folder / name).relative_to(self.k)), said)
                    self.assertEqual(note["machine"]["connection_keys"], ["ebay", "gmail"])
                    self.assertTrue(note["machine"]["claude_token"])
                    self.assertTrue(note["machine"]["aa_key"])

    def test_the_manifest_lists_what_was_left_out(self):
        archive, _ = self.pack()
        note = json.loads(next(self.disk.glob("*.manifest.json")).read_text())
        home = self.k / "colony"
        never = {r["path"]: r for r in note["left_out"]["sign_ins_and_keys"]}
        for rel in (".claude/.credentials.json", ".codex/auth.json", "colony/claude-token",
                    "colony/connections", "colony/bench/aa-key", "colony/console-token",
                    "colony/page-secret", "colony/codex-remote/def456/auth.json", "colony/repair/codex/auth.json"):
            self.assertIn(str(self.k / rel), never, rel)
        remade = {r["path"]: r["why"] for r in note["left_out"]["remade"]}
        for path, why in ((home / "voice" / "env", "the voice's own Python"), (home / "voice" / "kokoro-v1.0.onnx", "model"),
                          (home / "context-cache", "colony's reading"), (self.alpha / ".venv", "a Python environment"),
                          (self.alpha / "node_modules", "node_modules"), (self.program / ".pytest_cache", "CACHEDIR.TAG"),
                          (home / "codex-remote" / "abc123" / "cache", "Codex's own caches")):
            self.assertIn(why, remade.get(str(path), ""), path)
        self.assertEqual(note["home"], str(self.k))
        self.assertEqual(note["machine"]["connection_keys"], ["ebay", "gmail"], "named, never their contents")
        self.assertIn("nightly.sh", note["machine"]["crontab"])
        self.assertEqual(note["machine"]["services_enabled"], ["alpha-watch.service"])
        self.assertEqual(note["packed"]["entries"], len(self.members(archive)))
        kinds = {p["path"]: p["kind"] for p in note["parts"]}
        self.assertEqual((kinds[str(self.alpha)], kinds[str(self.old)], kinds[str(self.gamma)]), ("project", "archived", "project"))
        self.assertEqual(next(p for p in note["parts"] if p["path"] == str(self.gamma))["inside"], str(self.program))
        said = []
        self.migrate.listing(say=said.append)
        self.assertIn("The crontab (1 line)", "\n".join(said))
        self.assertIn("alpha-watch.service", "\n".join(said))

    def snapshot(self, paths):
        out = {}
        for top in paths:
            for p in [top, *top.rglob("*")] if top.is_dir() else [top]:
                st = os.lstat(p)
                out[str(p)] = (stat.S_IFMT(st.st_mode), stat.S_IMODE(st.st_mode), round(st.st_mtime, 6),
                               os.readlink(p) if p.is_symlink() else p.read_bytes() if p.is_file() else None)
        return out

    def test_unpack_restores_everything_byte_for_byte(self):
        archive, _ = self.pack()
        note = json.loads(next(self.disk.glob("*.manifest.json")).read_text())
        outer = [Path(p["path"]) for p in note["parts"] if not p["inside"]]
        before = {p: v for p, v in self.snapshot(outer).items() if p in self.members(archive) or Path(p) in outer}
        for top in outer:
            shutil.rmtree(top) if top.is_dir() else top.unlink()
        with patch.object(self.migrate, "remake", return_value=["remade"]):
            self.migrate.unpack(archive, say=lambda line: None)
        after = {p: v for p, v in self.snapshot(outer).items() if p in before}
        self.assertGreater(len(before), 60, "the whole miniature home, not a part of it")
        self.assertEqual(sorted(after), sorted(before))
        for p in before:
            self.assertEqual(after[p][0::3], before[p][0::3], p)                    # its kind and its bytes or link
            if before[p][0] != stat.S_IFLNK:
                self.assertEqual(after[p][1], before[p][1], f"{p}: its permissions")
            if before[p][0] == stat.S_IFREG:
                self.assertAlmostEqual(after[p][2], before[p][2], places=3, msg=f"{p}: its time")
        self.assertEqual(oct(stat.S_IMODE(os.lstat(self.alpha / "notes.md").st_mode)), "0o664")
        self.assertFalse((self.k / "colony" / "claude-token").exists(), "sign-ins never come back from it")

    def test_unpack_refuses_a_colony_already_there_unless_forced(self):
        archive, _ = self.pack()
        with patch.object(self.migrate, "remake", return_value=[]):
            with self.assertRaises(SystemExit) as refused:
                self.migrate.unpack(archive, say=lambda line: None)
            self.assertIn("already holds a colony", str(refused.exception))
            (self.alpha / "notes.md").write_text("changed since")
            self.migrate.unpack(archive, force=True, say=lambda line: None)
        self.assertEqual((self.alpha / "notes.md").read_text(), "plans")

    def test_same_path_archive_restore_is_held_even_with_equal_generations(self):
        from colony import handover
        board.save_json(handover.mark_path(), {"generation": 1, "still": True})
        machine = board.machine_state() / "generation"
        board.save_json(machine, 1)
        archive, _ = self.pack()
        self.assertNotIn(str(machine), self.members(archive), "the machine's record never travels with the home")

        def remake(note, say):
            self.assertTrue(board.restore_held(), "held before machine setup can turn on autostart")

        with patch.object(self.migrate, "remake", side_effect=remake):
            self.migrate.unpack(archive, force=True, say=lambda line: None)
        self.assertTrue(handover.started())
        self.assertIn("archive", json.loads((board.home() / "restore-hold.json").read_text())["why"])
        handover.resume_restored()
        self.assertFalse(handover.started())

    def test_unpack_under_another_home_folder_puts_each_part_at_its_place_there(self):
        archive, _ = self.pack()
        note = json.loads(next(self.disk.glob("*.manifest.json")).read_text())
        other = Path(self.tmp.name) / "someone"
        other.mkdir()
        shutil.rmtree(self.k)                                  # the old machine's home is gone
        os.environ.update(HOME=str(other), COLONY_BOARD_HOME=str(other / "colony"))
        with patch.object(self.migrate, "remake"):
            self.migrate.unpack(archive, say=lambda line: None)
        at = lambda p: Path(str(p).replace(str(self.k), str(other), 1))
        for part in note["parts"]:
            self.assertTrue(at(part["path"]).exists(), part["path"])
        self.assertEqual(board.registry()["projects"], [str(at(self.alpha)), str(at(self.job)), str(at(self.helper))])
        self.assertEqual(board.workdir(at(self.helper)), at(self.elsewhere))
        steward = other / ".claude" / "projects" / self.migrate.claude_key(other / "colony" / "monitor")
        self.assertTrue((steward / "s3.jsonl").is_file(), "the steward's conversations under its new name")
        self.assertEqual(os.readlink(other / "colony" / "codex-remote" / "abc123" / "auth.json"),
                         str(other / ".codex" / "auth.json"))
        self.assertFalse(self.k.exists(), "nothing written at the old home")

    def test_unpack_writes_only_where_the_manifest_says_and_never_through_a_link(self):
        inside, outside = self.k / "Projects" / "alpha", Path(self.tmp.name) / "outside"
        for name, members in (("escape", [("file", str(outside / "planted"))]),
                              ("through", [("link", str(inside / "door")), ("file", str(inside / "door" / "planted"))])):
            archive = Path(self.tmp.name) / f"{name}.tar.gz"
            note = json.dumps({"colony_migrate": 1, "home": str(self.k), "colony_home": str(self.k / "colony2"),
                               "parts": [{"path": str(inside), "inside": None, "kind": "project"}], "files": 1, "bytes": 1,
                               "made": "", "machine_name": "x"}).encode()
            with tarfile.open(archive, "w:gz") as tar:
                info = tarfile.TarInfo(self.migrate.MANIFEST)
                info.size = len(note)
                tar.addfile(info, io.BytesIO(note))
                for kind, path in members:
                    info = tarfile.TarInfo(path.lstrip("/"))
                    if kind == "link":
                        info.type, info.linkname = tarfile.SYMTYPE, str(outside)
                        tar.addfile(info)
                    else:
                        info.size = 4
                        tar.addfile(info, io.BytesIO(b"evil"))
            os.environ["COLONY_BOARD_HOME"] = str(self.k / "colony2")
            with self.assertRaises(SystemExit) as refused:
                self.migrate.unpack(archive, say=lambda line: None)
            self.assertIn("is outside what the manifest says" if name == "escape" else "through a link in the archive",
                          str(refused.exception))
            self.assertFalse((outside / "planted").exists(), name)

    def test_pack_refuses_a_folder_inside_what_it_packs_and_a_disk_without_room(self):
        with self.assertRaises(SystemExit) as refused:
            self.migrate.pack(self.alpha / "backup", say=lambda line: None)
        self.assertIn("inside", str(refused.exception))
        with patch.object(self.migrate.shutil, "disk_usage", return_value=shutil._ntuple_diskusage(10, 10, 5)):
            with self.assertRaises(SystemExit) as refused:
                self.migrate.pack(self.disk, say=lambda line: None)
        self.assertIn("free", str(refused.exception))
        self.assertFalse(list(self.disk.glob("colony-*")), "nothing started")

    def test_pack_says_plainly_when_a_console_is_mid_work(self):
        board.save_json(self.k / "colony" / "working.json", {"at": time.time(), "roots": [str(self.alpha)]})
        _, said = self.pack()
        self.assertIn("Mid-work now: alpha. Packing goes on", said)
        os.utime(self.k / "stray" / "rollout-9.jsonl")                          # JOB's conversation, written just now
        board.save_json(self.k / "colony" / "working.json", {"at": time.time() - 600, "roots": [str(self.alpha)]})
        _, said = self.pack()
        self.assertIn("Mid-work now: JOB. Packing goes on", said, "a watch ten minutes old isn't believed")

    def test_a_pack_after_a_clean_still_stop_trusts_its_mark(self):
        """PROOF-3 finding 2: a conversation last written before the still mark ended before the stop."""
        from colony import handover
        talk = self.k / "stray" / "rollout-9.jsonl"                          # JOB's conversation
        handover._save_mark({"at": board.now(), "still": True, "generation": 1})
        os.utime(talk, (time.time() - 30, time.time() - 30))                 # its last turn, before the stop
        _, said = self.pack()
        self.assertNotIn("Mid-work now", said)
        handover._save_mark({"at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 60)), "still": True,
                             "generation": 1})
        os.utime(talk)                                                        # written after the mark: at work
        _, said = self.pack()
        self.assertIn("Mid-work now: JOB. Packing goes on", said)
        handover._save_mark({"at": board.now(), "still": False, "generation": 1})
        _, said = self.pack()
        self.assertIn("Mid-work now: JOB", said, "colony running again: the mark says nothing")

    def test_remake_makes_the_machine_again_and_says_what_is_left_to_the_person(self):
        from colony import autostart, tailscale, voice
        made, ran = [], []
        note = {"program": str(self.program), "left_out": {"remade": [{"path": str(self.alpha / ".venv"),
                                                                        "why": "a Python environment", "bytes": 1}]},
                "parts": [{"kind": "service", "name": "kairos-dashboard.service"}, {"kind": "service", "name": "x.timer"}],
                "machine": {"voice": True, "autostart": True, "lingers": True, "remote": "old.tail.ts.net", "https": True,
                            "providers": ["claude", "codex"], "claude_token": True, "connection_keys": ["gmail"],
                            "aa_key": True, "crontab": "# a comment\n15 2 * * * /home/k/JOB/nightly.sh\n",
                            "services_enabled": ["kairos-dashboard.service"]}}

        def run(cmd, **kw):
            ran.append(cmd)
            out = "colony starts with the machine" if "autostart" in " ".join(cmd) else ""
            return subprocess.CompletedProcess(cmd, 0, out, "")
        with patch.object(voice, "setup", side_effect=lambda say=None: made.append("voice")), \
                patch.object(autostart, "available", return_value=True), \
                patch.object(autostart, "lingers", return_value=False), \
                patch.object(tailscale, "status", return_value={"installed": False, "running": False, "name": "", "ip": ""}), \
                patch.object(self.migrate.subprocess, "run", side_effect=run), \
                patch.object(self.migrate.shutil, "which", side_effect=lambda p: None if p in ("colony", "codex") else "/usr/bin/" + p), \
                patch.object(self.migrate, "_has", return_value=True):
            messages = []
            self.migrate.remake(note, say=messages.append)
            said = "\n".join(messages)
        self.assertEqual(made, ["voice"])
        self.assertIn("The voice: made again", said)
        self.assertIn("The colony command: installed", said)
        self.assertTrue(any(c[:4] == [sys.executable, "-m", "pip", "install"] and str(self.program) in c for c in ran))
        self.assertIn("colony starts with the machine (it started at boot there too: sudo loginctl enable-linger", said)
        self.assertTrue(any(c[0] == sys.executable and "autostart.turn(True)" in c[-1] for c in ran), "by the checkout's code")
        self.assertIn("old.tail.ts.net), and Tailscale isn't installed here", said)
        self.assertIn("sudo tailscale up --operator=$USER", said)
        self.assertIn("Codex (https://developers.openai.com/codex)", said)
        self.assertIn("Claude Code (claude, then /login); Codex (codex login)", said)
        self.assertIn("the keys of gmail (the Connections page)", said)
        self.assertIn("colony bench key", said)
        self.assertIn(str(self.alpha), said)
        self.assertIn("not started, the services projects set up for themselves: kairos-dashboard.service, x.timer. "
                      "Enabled there: kairos-dashboard.service; each is started again with systemctl --user enable --now", said)
        self.assertIn("crontab -e adds them again): 15 2 * * * /home/k/JOB/nightly.sh\n", said + "\n")
        self.assertNotIn("a comment", said)
        self.assertIn("colony board", said)

    def test_the_command_lists_without_writing(self):
        before = self.snapshot([self.k])
        listed = subprocess.run([sys.executable, "-m", "colony", "migrate", "--list"], cwd=self.k, capture_output=True,
                                text=True, env=dict(os.environ, PYTHONPATH=str(ROOT)))
        self.assertEqual(listed.returncode, 0, listed.stderr)
        self.assertIn("alpha", listed.stdout)
        self.assertIn("Never packed", listed.stdout)
        self.assertFalse(self.disk.exists())
        self.assertEqual(self.snapshot([self.k]), before)

    def test_an_idle_running_board_still_warns_before_a_drive_wipe_copy(self):
        with patch.object(self.migrate, "_board_running", return_value=True), \
                patch.object(self.migrate, "_at_work", return_value=[]):
            _, said = self.pack()
        self.assertIn("Colony is running", said)
        self.assertIn("colony stop", said)
        self.assertIn("before wiping", said)

    def test_services_and_cron_name_existing_home_paths_outside_the_archive(self):
        outside, cron = self.k / "Outside Project", self.k / ".local/bin/nightly.sh"
        outside.mkdir()
        script = outside / "run.py"
        script.write_text("OUTSIDE-CODE-NOT-PACKED")
        cron.parent.mkdir(parents=True, exist_ok=True)
        cron.write_text("OUTSIDE-CRON-NOT-PACKED")
        (self.units / "alpha-watch.service").write_text(
            '[Service]\nWorkingDirectory="%h/Outside Project"\n'
            'ExecStart=/usr/bin/python3 "%h/Outside Project/run.py"\n'
            f'Environment=NOT_AN_EXTRA_DEPENDENCY={self.alpha}/notes.md\n')
        with patch.object(self.migrate, "_crontab", return_value='0 3 * * * "$HOME/.local/bin/nightly.sh"\n'):
            archive, _ = self.pack()
            note = json.loads(next(self.disk.glob("*.manifest.json")).read_text())
            said = []
            self.migrate.listing(say=said.append)
        self.assertEqual(set(note["outside_but_run"]), {str(outside), str(script), str(cron)})
        for path in (outside, script, cron):
            self.assertIn(str(path), "\n".join(said))
            self.assertNotIn(str(path), self.members(archive))
        with patch.object(self.migrate, "_command", return_value="here"), \
                patch.object(self.migrate, "_remote", return_value="off"):
            restored = []
            self.migrate.remake(note, say=restored.append)
        self.assertIn("Not in the archive", "\n".join(restored))
        self.assertIn(str(outside), "\n".join(restored))

    def test_remake_reports_progress_before_slow_steps_and_finishes_with_ordered_actions(self):
        said = []
        note = {"program": str(self.program), "parts": [], "left_out": {"remade": []}, "machine": {
            "voice": True, "autostart": True, "lingers": False, "remote": "", "https": False,
            "providers": ["codex"], "claude_token": False, "connection_keys": ["mail"], "aa_key": False,
            "crontab": "", "services_enabled": []}}
        def voice():
            self.assertIn("making it again", said[-1], "a long voice setup announces itself before it starts")
            self.assertTrue(any("The colony command: here" in line for line in said))
            return "made again"
        with patch.object(self.migrate, "_command", return_value="here"), \
                patch.object(self.migrate, "_voice", side_effect=voice), \
                patch.object(self.migrate, "_autostart", return_value="on"), \
                patch.object(self.migrate, "_remote", return_value="off"), \
                patch.object(shutil, "which", side_effect=lambda name: None if name == "codex" else "/usr/bin/" + name):
            self.migrate.remake(note, say=said.append)
        text = "\n".join(said)
        self.assertIn("colony settings autostart on again", text)
        actions = [text.index(x) for x in ("To install here:", "Sign in again", "Then enter again:", "Then start colony:")]
        self.assertEqual(actions, sorted(actions))
        self.assertIn("Nothing runs by itself until you check the restored copy", text)
        self.assertIn("colony resume --restored", text)

class ChatMediaTest(BoardBase):
    def setUp(self):
        super().setUp()
        board.track(self.root)
        (self.root / 'wide.svg').write_text('<svg xmlns="http://www.w3.org/2000/svg" width="1200" height="600"><rect width="1200" height="600" fill="teal"/><text x="40" y="90" font-size="50" fill="white">A wide picture</text></svg>')
        objects = [b'<< /Type /Catalog /Pages 2 0 R >>', b'<< /Type /Pages /Kids [3 0 R 5 0 R 7 0 R] /Count 3 >>']
        for page, stream in ((3, 4), (5, 6), (7, 8)):
            objects.append(f'<< /Type /Page /Parent 2 0 R /MediaBox [0 0 600 800] /Resources << /Font << /F1 9 0 R >> >> /Contents {stream} 0 R >>'.encode())
            text = f'BT /F1 32 Tf 40 700 Td (Page {(page - 1) // 2}) Tj ET'.encode()
            objects.append(f'<< /Length {len(text)} >>\nstream\n'.encode() + text + b'\nendstream')
        objects.append(b'<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>')
        data, offsets = b'%PDF-1.4\n', [0]
        for i, obj in enumerate(objects, 1):
            offsets.append(len(data)); data += f'{i} 0 obj\n'.encode() + obj + b'\nendobj\n'
        start = len(data)
        data += f'xref\n0 {len(offsets)}\n0000000000 65535 f \n'.encode()
        data += b''.join(f'{offset:010d} 00000 n \n'.encode() for offset in offsets[1:])
        data += f'trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{start}\n%%EOF\n'.encode()
        (self.root / 'three-pages.pdf').write_bytes(data)

    def serve_media(self):
        prose = board.chat_prose('![Wide picture](wide.svg)\n\n[Three page PDF](/' + str((self.root / 'three-pages.pdf')).lstrip('/') + ')\n\n'
                                 '| Item | Product category | Shipping and packing instructions | Package dimensions | Unit price | Storage locations | Ready status |\n|---|---|---|---|---|---|---|\n'
                                 '| 1 | Outdoor lantern and spare battery bundle | Pack the lantern in a padded box, label the spare batteries, and include the illustrated setup guide. | Large | 25 | 45; 6/6 bins | Ready |\n\n'
                                 '| Another | Independent chart |\n|---|---|\n| Long identifier | ' + 'a' * 150 + ' |', 0, self.root)
        # Execute real NAV, CSS and media code, without starting the live player or any model/voice service.
        nav = board.PLAYER[:board.PLAYER.index('\n})();') + len('\n})();')]
        normalize = board.CHAT.split('as = (h) => ', 1)[1].split(';\n', 1)[0]
        page = ("<!doctype html><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'>"
                "<link rel='stylesheet' href='/static/board.css'><link rel='stylesheet' href='/static/media.css'>"
                "<script>window.colonyPlayer={busy:()=>true,leave(){},placed(){}};</script><script>" + nav + "</script>"
                + '<script>window.mediaNormalize = (h) => ' + normalize + '; window.mediaIncoming = ' + json.dumps(prose).replace('</', '<\\/') + ';</script>'
                "<script type='module' src='/static/media.js'></script><main><div style='height:650px'></div>"
                "<div class='chat'><p>" + ('An ordinary sample message wraps naturally as the viewport changes. ' * 40)
                + "</p><div class='say reading' id='media-anchor'>" + prose + "</div></div><div style='height:800px'></div></main>"
                "<form id='media-composer' class='composer' style='position:fixed;bottom:0;left:12px;right:12px;margin:0'><textarea aria-label='Message'>A draft stays here</textarea></form>").encode()
        class Handler(board.Handler):
            def _get(self):
                if self.path == '/media-fixture':
                    return self._send(200, page)
                return super()._get()

            def log_message(self, *args):
                pass
        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close); self.addCleanup(server.shutdown)
        return f'http://127.0.0.1:{server.server_address[1]}'

    def test_the_viewer_accepts_the_address_the_board_writes_for_a_project_file(self):
        """The preview and the viewer check a file's address before fetching it. The board began naming a project in
        that address (n) where it had given its menu place (p), the check kept asking for p, and every PDF preview
        in Chat read 'Open PDF to view' for ten days: the browser tests that draw one don't run by default. So the
        check itself runs here against the address the board writes."""
        node = shutil.which('node')
        if not node:
            self.skipTest('Node is needed to run the viewer address check')
        from colony import media
        source = media.asset('media.js')[0].decode()
        check = source[source.index('const trusted = '):].split('\n  };\n', 1)[0] + '\n  };'
        written = html.unescape(re.search(r"data-src='([^']+)'", board.chat_prose('[PDF](three-pages.pdf)', 0, self.root)).group(1))
        cases = {'written': written, 'older': '/open?p=3&f=a.pdf', 'no project': '/open?f=a.pdf', 'an address': '/open?n=x&f=a.pdf&u=http://x',
                 'another page': '/chat?n=x&f=a.pdf', 'elsewhere': 'https://example.com/open?n=x&f=a.pdf'}
        script = ("const location = {href: 'http://board.test/?n=x', origin: 'http://board.test'};\n" + check +
                  "\nconst out = {}; for (const [k, v] of Object.entries(" + json.dumps(cases) + ")) { try { trusted(v); out[k] = true; } catch (e) { out[k] = false; } }"
                  "\nconsole.log(JSON.stringify(out));")
        result = subprocess.run([node, '-e', script], text=True, capture_output=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), {'written': True, 'older': True, 'no project': False, 'an address': False,
                                                     'another page': False, 'elsewhere': False})

    def test_media_previews_and_controls_keep_the_existing_file_boundary(self):
        from colony import media
        text = board.chat_prose('![Picture](wide.svg)\n\n[PDF](three-pages.pdf)\n\n| A | B |\n|---|---|\n| 1 | 2 |', 0, self.root)
        for kind in ('image', 'pdf', 'table'):
            self.assertIn(f"data-media='{kind}'", text)
        self.assertEqual(text.count('class=\'media-expand\''), 3)
        attached = board.chat_attachments(0, self.root, f'Attached: {self.root}/wide.svg\nAttached: {self.root}/three-pages.pdf')
        self.assertIn("data-media='image'", attached)
        self.assertIn("data-media='pdf'", attached)
        outside = board.chat_prose('![secret](/etc/hostname)\n\n[secret](/etc/secret.pdf)\n\n[remote](https://example.com/x.pdf)', 0, self.root)
        self.assertNotIn('data-media=', outside)
        self.assertNotIn('data-src=', outside)
        for path in ('../board.py', 'pdfjs/6.4.299/../../board.py', 'pdfjs/6.4.299/pdf.sandbox.mjs', 'pdfjs/6.4.299/wasm/quickjs-eval.wasm'):
            self.assertIsNone(media.asset(path))
        self.assertTrue(media.asset('pdfjs/6.4.299/pdf.mjs')[0].startswith(b'/**'))
        base = self.serve_media()
        for name in ('wide.svg', 'three-pages.pdf'):
            response = urllib.request.urlopen(base + '/open?n=plants&f=' + name + '&download=1')
            self.assertTrue(response.headers['Content-Disposition'].startswith('attachment;'))
            self.assertIn(name, response.headers['Content-Disposition'])
        for path in ('/open?n=plants&f=/etc/hostname&download=1', '/open?n=plants&f=missing.pdf&download=1', '/static/../board.py'):
            with self.assertRaises(urllib.error.HTTPError) as error:
                urllib.request.urlopen(base + path)
            self.assertEqual(error.exception.code, 404)

    def test_pdf_and_viewer_assets_survive_the_migration_zipapp(self):
        from colony import migrate
        target = Path(self.tmp.name) / 'program'; target.mkdir()
        archive = migrate._pyz(target)
        result = subprocess.run([sys.executable, '-I', '-c',
                                 "import sys; sys.path.insert(0, sys.argv[1]); from colony import media; "
                                 "assert '.pyz/' in media.__file__; "
                                 "assert b'media-viewer' in media.asset('media.js')[0]; "
                                 "assert media.asset('pdfjs/6.4.299/pdf.worker.mjs')[0]; "
                                 "assert media.asset('pdfjs/6.4.299/standard_fonts/FoxitSerif.pfb')[0]", str(archive)],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_install_wheel_includes_every_viewer_and_pdf_asset(self):
        import zipfile
        from colony import media
        dest = Path(self.tmp.name) / 'wheel'; dest.mkdir()
        result = subprocess.run([sys.executable, '-I', '-c', 'import sys; from setuptools.build_meta import build_wheel; build_wheel(sys.argv[1])', str(dest)],
                                cwd=ROOT, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        with zipfile.ZipFile(next(dest.glob('*.whl'))) as wheel:
            expected = {'media.js', 'media.css', 'pdfjs-assets.json'} | set(json.loads(media.STATIC.joinpath('pdfjs-assets.json').read_text()))
            self.assertTrue({'colony/static/' + name for name in expected} <= set(wheel.namelist()))

    @unittest.skipUnless(os.environ.get('COLONY_BROWSER_TEST') == '1', 'isolated Chrome/Playwright mounts are needed')
    def test_phone_media_fit_zoom_rotation_download_and_scroll_anchor(self):
        result = subprocess.run(['node', str(ROOT / 'tests/media_viewer.js'), self.serve_media()], text=True,
                                capture_output=True, timeout=90)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('PASS phone image, chart and multipage PDF', result.stdout)


class ReaderMediaTest(BoardBase):
    def setUp(self):
        super().setUp()
        board.track(self.root)
        docs = self.root / 'docs'; docs.mkdir()
        (docs / 'picture.svg').write_text('<svg xmlns="http://www.w3.org/2000/svg" width="1200" height="600"><rect width="1200" height="600" fill="teal"/><text x="40" y="90" font-size="50" fill="white">Sample inventory</text></svg>')
        objects = [b'<< /Type /Catalog /Pages 2 0 R >>', b'<< /Type /Pages /Kids [3 0 R] /Count 1 >>',
                   b'<< /Type /Page /Parent 2 0 R /MediaBox [0 0 600 800] /Resources << /Font << /F1 5 0 R >> >> /Contents 4 0 R >>']
        words = b'BT /F1 30 Tf 40 700 Td (Sample packing list) Tj ET'
        objects += [f'<< /Length {len(words)} >>\nstream\n'.encode() + words + b'\nendstream', b'<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>']
        pdf, offsets = b'%PDF-1.4\n', [0]
        for i, obj in enumerate(objects, 1):
            offsets.append(len(pdf)); pdf += f'{i} 0 obj\n'.encode() + obj + b'\nendobj\n'
        xref = len(pdf); pdf += f'xref\n0 {len(offsets)}\n0000000000 65535 f \n'.encode()
        pdf += b''.join(f'{offset:010d} 00000 n \n'.encode() for offset in offsets[1:])
        pdf += f'trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n'.encode()
        (docs / 'packing.pdf').write_bytes(pdf)
        prose = ('# Sample inventory\n\n' + 'Ordinary prose wraps naturally on a phone. ' * 40 + '\n\n'
                 '| Item number | Product category | Shipping and packing instructions | Package dimensions | Unit price | Storage locations | Ready status |\n'
                 '|---|---|---|---|---|---|---|\n'
                 '| 1 | Outdoor lantern bundle | Pack the lantern in a padded carton and include the illustrated setup guide. | Large carton | 25 | Six bins | Ready |\n\n'
                 '| Reference | Long stock identifier | Notes |\n|---|---|---|\n| Sample | ' + 'a' * 150 + ' | Long tokens stay inside this table. |\n\n'
                 '![Sample picture](picture.svg)\n\n[Sample packing list](packing.pdf)\n\n## Finish\n\nEnd of the sample document.\n')
        (docs / 'inventory.md').write_text(prose)
        self.entry = showcase.add(self.root, 'Inventory guide', 'A sample document', link='docs/inventory.md')
        self.picture_entry = showcase.add(self.root, 'Sample picture', 'A wide sample picture', link='docs/picture.svg')
        self.pdf_entry = showcase.add(self.root, 'Packing list', 'A sample PDF', link='docs/packing.pdf')
        self.pin = pins.add(self.root, 'docs/packing.pdf', 'Packing list')

    def another_project(self):
        from colony import nest
        self.other = Path(self.tmp.name) / 'other-project'; self.other.mkdir()
        (self.other / 'ROADMAP.md').write_text(ROADMAP)
        board.track(self.other)
        for root in (self.root, self.other):
            nest.join(root, 'Sample group')

    fetch = ReaderTest.fetch

    def serve(self):
        class Handler(board.Handler):
            def do_POST(self):
                if self.path == '/fixture/reorder':
                    reg = board.registry(); reg['projects'].reverse(); board.save_registry(reg)
                    return self._send(200, b'reordered')
                return super().do_POST()

            def log_message(self, *args):
                pass
        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close); self.addCleanup(server.shutdown)
        self.base = f'http://127.0.0.1:{server.server_address[1]}'
        return self.base

    def test_reader_documents_get_independent_media_and_keep_document_audio(self):
        self.serve()
        status, _, page = self.fetch('/open?n=plants&f=docs/inventory.md&s=' + self.entry['id'], Referer=self.base + '/?p=0&view=showcase')
        self.assertEqual(status, 200)
        self.assertEqual(page.count("data-media='table'"), 2)
        self.assertEqual(page.count("data-media='image'"), 1)
        self.assertEqual(page.count("data-media='pdf'"), 1)
        self.assertIn('Play document', page)
        self.assertIn("<h1 id='sample-inventory'>", page)
        self.assertIn("<h2 id='finish'>", page)
        self.assertIn("action='/showcase/comment'", page)
        self.assertIn('Back to Showcase', page)
        status, _, audio = self.fetch('/open?n=plants&f=docs/inventory.md&audio=1')
        self.assertEqual(status, 200)
        self.assertIn('End of the sample document.', audio)

    def test_showcase_media_uses_explicit_viewer_without_changing_raw_file_routes(self):
        from colony import opener
        self.serve()
        for entry, kind, content_type in ((self.picture_entry, 'image', 'image/svg+xml'), (self.pdf_entry, 'pdf', 'application/pdf')):
            view, new_tab = opener.entry_link(0, self.root, entry)
            self.assertIn('&viewer=1', view)
            self.assertFalse(new_tab)
            status, headers, page = self.fetch(view)
            self.assertEqual(status, 200)
            self.assertIn('text/html', headers['Content-Type'])
            self.assertIn(f"data-media='{kind}'", page)
            self.assertIn("action='/showcase/comment'", page)
            raw = html.unescape(re.search(r"data-src='([^']+)'", page)[1])
            self.assertNotIn('viewer=', raw)
            response = urllib.request.urlopen(self.base + raw)
            self.assertEqual(response.headers['Content-Type'], content_type)
            download = urllib.request.urlopen(self.base + view + '&download=1')
            self.assertTrue(download.headers['Content-Disposition'].startswith('attachment;'))
        self.assertIn('&viewer=1', opener.pin_link(0, self.root, self.pin)[0])
        for file in ('../outside.pdf', '/etc/hostname', 'missing.pdf'):
            self.assertEqual(self.fetch('/open?n=plants&f=' + urllib.parse.quote(file) + '&viewer=1')[0], 404)
        (self.root / 'page.html').write_text('<script>example()</script>')
        _, headers, page = self.fetch('/open?n=plants&f=page.html&viewer=1')
        self.assertEqual(headers['Content-Security-Policy'], board.SANDBOX)

    def test_reader_exit_returns_to_its_project_after_registered_order_changes(self):
        self.another_project(); self.serve()
        _, _, document = self.fetch('/open?n=plants&f=docs/inventory.md&s=' + self.entry['id'], Referer=self.base + '/?p=0&view=showcase')
        back = html.unescape(re.search(r"class='back' href='([^']+)'", document)[1])
        reg = board.registry(); reg['projects'].reverse(); board.save_registry(reg)
        _, _, returned = self.fetch(back.split('#')[0])
        self.assertIn("<body data-project='plants'>", returned)
        self.assertIn('Inventory guide', returned)
        self.assertIn('Back to Showcase', document)
        self.assertIn('Project: plants', document)
        _, _, from_foreign = self.fetch('/open?p=1&f=docs/inventory.md', Referer='https://foreign.invalid/?p=1&view=chat')
        back = html.unescape(re.search(r"class='back' href='([^']+)'", from_foreign)[1])
        self.assertIn('view=overview', back)
        self.assertNotIn('foreign.invalid', back)
        self.assertEqual(self.fetch('/reader/return?project=/etc&view=showcase')[0], 404)
        self.assertEqual(self.fetch('/reader/return?project=' + urllib.parse.quote(str(self.root), safe='') + '&view=foreign')[0], 400)
        _, _, pinned = self.fetch('/open?p=1&f=docs/packing.pdf&pin=' + self.pin['id'] + '&viewer=1')
        back = html.unescape(re.search(r"class='back' href='([^']+)'", pinned)[1])
        _, _, returned = self.fetch(back)
        self.assertIn("<body data-project='plants'>", returned)
        self.assertIn('<h2>Library</h2>', returned)

    @unittest.skipUnless(os.environ.get('COLONY_BROWSER_TEST') == '1', 'isolated Chrome/Playwright mounts are needed')
    def test_phone_showcase_reader_media_and_inline_table_scroll(self):
        self.another_project()
        pins.add(self.root, 'docs/inventory.md', 'Inventory guide')
        result = subprocess.run(['node', str(ROOT / 'tests/reader_media.js'), self.serve(), self.entry['id'], self.picture_entry['id'], self.pdf_entry['id']],
                                capture_output=True, text=True, timeout=90)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('PASS Showcase reader media and independent table scrolling', result.stdout)


class MailDeliveryStatusTest(BoardBase):
    def setUp(self):
        super().setUp()
        board.set_setting('messaging', 'on')
        board.track(self.root)
        self.shop = Path(self.tmp.name) / 'shop'
        self.shop.mkdir()
        board.track(self.shop)
        self.source = patch.object(mail, 'sender', return_value=(self.root, 'plants'))
        self.source.start()
        self.addCleanup(self.source.stop)

    def send(self, **kwargs):
        return mail.send('shop', 'Which columns?', **kwargs)

    def test_idle_watcher_with_no_mail_leaves_project_files_untouched(self):
        def files():
            return {str(path): (path.stat().st_mtime_ns, path.read_bytes())
                    for root in (self.root, self.shop) for path in root.rglob('*')
                    if path.is_file() and '.git' not in path.parts}

        for empty_log in (False, True):
            with self.subTest(empty_log=empty_log):
                if empty_log:
                    for root in (self.root, self.shop):
                        (root / '.board' / mail.FILE).write_text('')
                before = files()
                with patch.object(board, 'open_notes', return_value=[]), patch.object(console, 'snapshot') as snapshot:
                    monitor.Watcher().mail()
                    monitor.Watcher().mail()
                snapshot.assert_not_called()
                self.assertEqual(files(), before)

    def test_handoff_is_mirrored_without_waking_healthy_sender(self):
        m = self.send(ask=True)
        self.assertEqual(m['delivery']['status'], 'queued')
        mail.delivered(self.shop, [m])
        for root in (self.root, self.shop):
            got = mail.messages(root)[0]
            self.assertTrue(got['delivered_at'])
            self.assertEqual(got['delivery']['status'], 'handed')
            self.assertIsNone(got['answer'])
        self.assertEqual(board.notes(self.root), [])

    def test_delay_deduplicates_after_reload_and_obsolete_unread_note_is_closed(self):
        m = self.send()
        mail.report(self.shop, [m], 'delayed', 'authentication expired', 'auth')
        mail.report(self.shop, mail.inbox(self.shop), 'delayed', 'authentication expired', 'auth')
        self.assertEqual(len(board.notes(self.root)), 1)
        self.assertIn(m['id'], board.notes(self.root)[0]['text'])
        mail.delivered(self.shop, mail.inbox(self.shop))
        self.assertEqual(board.open_notes(self.root), [])
        self.assertEqual(len(board.notes(self.root)), 1, 'unseen delay needs no recovery wake')

    def test_read_delay_gets_one_recovery_and_reply_delay_keeps_receipt(self):
        m = self.send(ask=True)
        mail.report(self.shop, [m], 'delayed', 'quota exhausted', 'rate-limit')
        board.delivered(self.root, board.notes(self.root))
        mail.delivered(self.shop, [m])
        self.assertEqual(len(board.notes(self.root)), 2)
        receipt = mail.messages(self.root)[0]['delivered_at']
        mail.report(self.shop, mail.inbox(self.shop), 'reply-delayed', 'signed out', 'auth')
        self.assertEqual(mail.messages(self.root)[0]['delivered_at'], receipt)
        self.assertIn('reply', board.notes(self.root)[-1]['text'])
        mail.report(self.shop, mail.inbox(self.shop), 'reply-delayed', 'signed out', 'auth')
        self.assertEqual(len(board.notes(self.root)), 3)

    def test_preflight_uses_cached_pause_and_auth_without_duplicate_note(self):
        from colony import usage
        with patch.object(usage, 'paused', return_value={str(self.shop): {'provider': 'claude', 'window': 'weekly'}}):
            m = self.send()
        self.assertEqual(m['delivery']['status'], 'delayed')
        self.assertIn('weekly', m['delivery']['reason'])
        self.assertEqual(board.notes(self.root), [])
        with patch.object(usage, 'paused', return_value={}), patch.object(board, 'signed_out', return_value={'claude': 'yesterday'}):
            blocked = mail.blocker(self.shop)
        self.assertIn('last check', blocked['reason'])
        self.assertIn('signed out', blocked['reason'])

    def test_legacy_route_and_unregistered_source_cannot_write_arbitrary_folder(self):
        m = {'type': 'message', 'id': 'legacy', 'at': board.now(), 'from': 'plants', 'to': 'shop',
             'text': 'Which columns?', 'ask': True, 're': None}
        for root in (self.root, self.shop):
            board.append(root, mail.FILE, m)
        mail.report(self.shop, [m], 'delayed', 'off', 'off')
        self.assertEqual(mail.messages(self.root)[0]['delivery']['status'], 'delayed')
        foreign = Path(self.tmp.name) / 'unregistered'
        foreign.mkdir()
        forged = dict(m, id='forged', source_root=str(foreign), **{'from': 'unknown'})
        board.append(self.shop, mail.FILE, forged)
        mail.report(self.shop, [forged], 'delayed', 'off', 'off')
        self.assertFalse((foreign / '.board').exists())

    def test_source_failure_prevents_recipient_queue_and_recipient_failure_is_recorded(self):
        append = board.append
        def broken_source(root, filename, record):
            if root == self.root and filename == mail.FILE:
                raise OSError('source disk full')
            return append(root, filename, record)
        with patch.object(board, 'append', side_effect=broken_source):
            with self.assertRaisesRegex(OSError, 'source disk full'):
                self.send()
        self.assertEqual(mail.inbox(self.shop), [])
        def broken_recipient(root, filename, record):
            if root == self.shop and filename == mail.FILE:
                raise OSError('recipient disk full')
            return append(root, filename, record)
        with patch.object(board, 'append', side_effect=broken_recipient):
            with self.assertRaisesRegex(OSError, 'm[0-9a-f]+.*recipient disk full'):
                self.send()
        m = mail.messages(self.root)[0]
        self.assertEqual(m['delivery']['status'], 'failed')
        self.assertIn('recipient disk full', m['delivery']['reason'])

    def test_cli_is_queued_shows_reason_and_file_error_has_no_traceback(self):
        from argparse import Namespace
        from contextlib import redirect_stdout
        from io import StringIO
        from colony import cli
        args = Namespace(to='shop', text='Which columns?', ask=True, urgent=False)
        output = StringIO()
        with redirect_stdout(output):
            cli.cmd_send(args)
        self.assertIn('queued', output.getvalue())
        self.assertIn('answer expected', output.getvalue())
        with patch.object(mail, 'send', side_effect=OSError('m123: source disk full')):
            with self.assertRaisesRegex(SystemExit, 'm123: source disk full'):
                cli.cmd_send(args)


    def test_changed_delay_reason_is_fresh_but_unread_old_reason_is_suppressed(self):
        m = self.send()
        mail.report(self.shop, [m], 'delayed', 'quota exhausted', 'rate-limit')
        mail.report(self.shop, [m], 'delayed', 'authentication expired', 'auth')
        self.assertEqual(len(board.open_notes(self.root)), 1)
        self.assertIn('authentication expired', board.open_notes(self.root)[0]['text'])
        self.assertEqual(mail.messages(self.root)[0]['delivery']['reason'], 'authentication expired')

    def test_preflight_fresh_diagnostic_precedes_cache_and_off_never_exposes_pane(self):
        from colony import usage
        snap = {'state': 'off', 'lines': ['secret private pane text'],
                'delivery_blocker': {'reason': 'fresh quota diagnostic', 'code': 'rate-limit'}}
        with patch.object(usage, 'paused', return_value={}), patch.object(board, 'signed_out', return_value={'claude': 'yesterday'}):
            self.assertEqual(mail.blocker(self.shop, snap)['reason'], 'fresh quota diagnostic')
        with patch.object(usage, 'paused', return_value={}), patch.object(board, 'signed_out', return_value={}):
            blocked = mail.blocker(self.shop, {'state': 'off', 'lines': snap['lines']})
        self.assertEqual(blocked['code'], 'console-off')
        self.assertNotIn('secret', blocked['reason'])

    def test_cli_shows_delay_reason_in_send_reply_and_mail(self):
        from argparse import Namespace
        from contextlib import redirect_stdout
        from io import StringIO
        from colony import cli
        with patch.object(mail, 'blocker', return_value={'code': 'auth', 'reason': 'authentication expired'}):
            output = StringIO()
            with redirect_stdout(output):
                cli.cmd_send(Namespace(to='shop', text='Which columns?', ask=True, urgent=False))
            self.assertIn('authentication expired', output.getvalue())
        m = mail.messages(self.root)[0]
        with patch.object(mail, 'reply', return_value=m):
            output = StringIO()
            with redirect_stdout(output):
                cli.cmd_reply(Namespace(id='original', text='answer'))
            self.assertIn('queued', output.getvalue())
            self.assertIn('authentication expired', output.getvalue())
        output = StringIO()
        with patch.object(board, 'root_of', return_value=self.root), redirect_stdout(output):
            cli.cmd_mail(Namespace(project=None, last=10))
        self.assertIn('[delayed: authentication expired]', output.getvalue())
        self.assertEqual(board.notes(self.root), [], 'CLI directly reported the reason')

    def test_stale_delay_cannot_replace_handoff_or_invent_reply_delay(self):
        m = self.send()
        mail.delivered(self.shop, [m])
        returned = mail.report(self.shop, [m], 'delayed', 'old outage', 'off')
        self.assertEqual(returned[0]['delivery']['status'], 'handed')
        mail.report(self.shop, [m], 'reply-delayed', 'old outage', 'off')
        self.assertEqual(mail.messages(self.root)[0]['delivery']['status'], 'handed')
        self.assertEqual(board.notes(self.root), [])


    def test_partial_recipient_write_is_explicit_and_later_handoff_repairs_source_status(self):
        append = board.append
        def partial(root, filename, record):
            append(root, filename, record)
            if root == self.shop and filename == mail.FILE and record['type'] == 'message':
                raise OSError('flush failed')
        with patch.object(board, 'append', side_effect=partial):
            with self.assertRaisesRegex(OSError, 'partial write may have queued it.*flush failed'):
                self.send()
        self.assertEqual(mail.messages(self.root)[0]['delivery']['status'], 'failed')
        mail.delivered(self.shop, mail.inbox(self.shop))
        self.assertEqual(mail.messages(self.root)[0]['delivery']['status'], 'handed')
        self.assertTrue(mail.messages(self.root)[0]['delivered_at'])

    def test_report_serializes_competing_delay_notifications(self):
        from concurrent.futures import ThreadPoolExecutor
        m = self.send()
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(mail.report, self.shop, [m], 'delayed', 'quota exhausted', 'rate-limit')
                       for _ in range(2)]
            for future in futures:
                future.result()
        self.assertEqual(len(board.notes(self.root)), 1)

    def test_identical_report_repairs_failed_sender_receipt(self):
        m = self.send()
        append = board.append
        def broken(root, filename, record):
            if root == self.root and filename == mail.FILE:
                raise OSError('source disk full')
            append(root, filename, record)
        with patch.object(board, 'append', side_effect=broken):
            mail.delivered(self.shop, [m])
        self.assertTrue(mail.inbox(self.shop)[0]['delivered_at'])
        self.assertEqual(mail.messages(self.root)[0]['delivery']['status'], 'queued')
        mail.delivered(self.shop, [m])
        self.assertEqual(mail.messages(self.root)[0]['delivery']['status'], 'handed')
        self.assertEqual(board.notes(self.root), [])

    def test_repair_finishes_handed_fyi_without_redelivery(self):
        m = self.send()
        append = board.append
        def broken(root, filename, record):
            if root == self.root and filename == mail.FILE:
                raise OSError('source disk full')
            append(root, filename, record)
        with patch.object(board, 'append', side_effect=broken):
            mail.delivered(self.shop, [m])
        receipt = mail.inbox(self.shop)[0]['delivered_at']
        mail.repair(self.shop)
        mail.repair(self.shop)
        self.assertEqual(mail.deliver(self.shop, mark=False), ([], []))
        self.assertEqual(mail.messages(self.root)[0]['delivered_at'], receipt)
        self.assertEqual(len([r for r in board.read(self.root, mail.FILE) if r['type'] == 'delivery']), 1)
        self.assertEqual(board.notes(self.root), [])

    def test_repair_preserves_first_handoff_after_multiple_missed_statuses(self):
        m = self.send(ask=True)
        append = board.append
        def broken(root, filename, record):
            if root == self.root and filename == mail.FILE:
                raise OSError('source disk full')
            append(root, filename, record)
        with patch.object(board, 'append', side_effect=broken):
            with patch.object(board, 'now', return_value='2026-10-29T00:00:00Z'):
                mail.delivered(self.shop, [m])
            with patch.object(board, 'now', return_value='2026-10-29T00:01:00Z'):
                mail.report(self.shop, [m], 'reply-delayed', 'authentication expired', 'auth')
        self.assertEqual(mail.messages(self.root)[0]['delivery']['status'], 'queued')
        mail.repair(self.shop)
        got = mail.messages(self.root)[0]
        self.assertEqual(got['delivered_at'], '2026-10-29T00:00:00Z')
        self.assertEqual(got['delivery']['status'], 'reply-delayed')
        self.assertEqual(len(board.notes(self.root)), 1)

    def test_repair_reads_each_source_once_for_many_completed_messages(self):
        originals = [self.send() for _ in range(16)]
        mail.report(self.shop, originals, 'delayed', 'authentication expired', 'auth')
        mail.delivered(self.shop, originals)
        with patch.object(board, 'read', wraps=board.read) as reads, \
                patch.object(mail, 'names', wraps=mail.names) as names, \
                patch.object(board, 'append', wraps=board.append) as writes:
            mail.repair(self.shop)
        source_reads = [call.args[1] for call in reads.call_args_list if call.args[0] == self.root]
        self.assertEqual(source_reads.count(mail.FILE), 1)
        self.assertEqual(source_reads.count('notes.jsonl'), 1)
        self.assertLessEqual(names.call_count, 2)
        writes.assert_not_called()

    def test_repair_restores_missing_original_before_receipt_and_stops_appending(self):
        m = self.send(ask=True)
        original = board.read(self.shop, mail.FILE)[0]
        with patch.object(board, 'now', return_value='2026-10-29T00:00:00Z'):
            mail.delivered(self.shop, [m])
        with patch.object(board, 'now', return_value='2026-10-29T00:01:00Z'):
            mail.report(self.shop, [m], 'reply-delayed', 'authentication expired', 'auth')
        expected = mail.inbox(self.shop)[0]
        event = board.read(self.shop, mail.FILE)[-1]
        for orphaned in (False, True):
            with self.subTest(orphaned_receipt=orphaned):
                (self.root / '.board' / mail.FILE).write_text(json.dumps(event) + '\n' if orphaned else '')
                mail.repair(self.shop)
                restored = mail.messages(self.root)
                self.assertEqual(len(restored), 1)
                self.assertEqual(restored[0]['delivery'], expected['delivery'])
                self.assertEqual(restored[0]['delivered_at'], '2026-10-29T00:00:00Z')
                self.assertEqual([r for r in board.read(self.root, mail.FILE) if r['type'] == 'message'], [original])
                with patch.object(board, 'append', wraps=board.append) as writes:
                    mail.repair(self.shop)
                writes.assert_not_called()
        self.assertEqual(len(board.notes(self.root)), 1)

    def test_repair_retries_partial_restoration_without_duplicate_message_or_receipt(self):
        m = self.send()
        mail.delivered(self.shop, [m])
        receipt = mail.inbox(self.shop)[0]['delivered_at']
        append = board.append
        for failed_type in ('message', 'delivery'):
            with self.subTest(partial_write=failed_type):
                (self.root / '.board' / mail.FILE).write_text('')
                def partial(root, filename, record):
                    append(root, filename, record)
                    if root == self.root and filename == mail.FILE and record['type'] == failed_type:
                        raise OSError('source flush failed')
                with patch.object(board, 'append', side_effect=partial):
                    mail.repair(self.shop)
                mail.repair(self.shop)
                self.assertEqual([r['type'] for r in board.read(self.root, mail.FILE)], ['message', 'delivery'])
                self.assertEqual(mail.messages(self.root)[0]['delivered_at'], receipt)
                with patch.object(board, 'append', wraps=append) as writes:
                    mail.repair(self.shop)
                writes.assert_not_called()

    def test_local_receipt_failure_cannot_create_or_close_sender_notes(self):
        m = self.send()
        mail.report(self.shop, [m], 'delayed', 'old outage', 'network')
        append = board.append
        def broken(root, filename, record):
            if root == self.shop and filename == mail.FILE:
                raise OSError('recipient disk full')
            append(root, filename, record)
        with patch.object(board, 'append', side_effect=broken):
            with self.assertRaisesRegex(OSError, 'recipient disk full'):
                mail.report(self.shop, [m], 'delayed', 'authentication expired', 'auth')
        self.assertEqual(len(board.notes(self.root)), 1)
        self.assertEqual(len(board.open_notes(self.root)), 1)
        self.assertIn('old outage', board.open_notes(self.root)[0]['text'])
        mail.report(self.shop, [m], 'delayed', 'authentication expired', 'auth')
        self.assertEqual(len(board.notes(self.root)), 2)
        self.assertEqual(len(board.open_notes(self.root)), 1)

    def test_partial_sender_note_write_is_repaired_without_duplicate_or_orphan(self):
        m = self.send()
        append = board.append
        def partial(root, filename, record):
            append(root, filename, record)
            if root == self.root and filename == 'notes.jsonl':
                raise OSError('source flush failed')
        with patch.object(board, 'append', side_effect=partial):
            mail.report(self.shop, [m], 'delayed', 'authentication expired', 'auth')
        mail.repair(self.shop)
        self.assertEqual(len(board.read(self.root, 'notes.jsonl')), 1)
        self.assertEqual(len(board.notes(self.root)), 1)
        with patch.object(board, 'append', side_effect=partial):
            mail.delivered(self.shop, [m])
        mail.repair(self.shop)
        self.assertEqual(board.open_notes(self.root), [])
        self.assertEqual(len(board.notes(self.root)), 1, 'automatic closure is not evidence the sender saw a delay')

    def test_partial_recovery_note_write_has_one_durable_identity(self):
        m = self.send()
        mail.report(self.shop, [m], 'delayed', 'authentication expired', 'auth')
        board.delivered(self.root, board.notes(self.root))
        append = board.append
        def partial(root, filename, record):
            append(root, filename, record)
            if root == self.root and filename == 'notes.jsonl' and record['type'] == 'note':
                raise OSError('source flush failed')
        with patch.object(board, 'append', side_effect=partial):
            mail.delivered(self.shop, [m])
        mail.repair(self.shop)
        mail.repair(self.shop)
        self.assertEqual(len([r for r in board.read(self.root, 'notes.jsonl') if r['type'] == 'note']), 2)
        self.assertEqual(len(board.open_notes(self.root)), 1)
        self.assertIn('handed to the recipient session', board.open_notes(self.root)[0]['text'])

    def test_answer_queued_clears_reply_delay_during_repair(self):
        m = self.send(ask=True)
        mail.delivered(self.shop, [m])
        mail.report(self.shop, [m], 'reply-delayed', 'authentication expired', 'auth')
        board.delivered(self.root, board.notes(self.root))
        with patch.object(mail, 'sender', return_value=(self.shop, 'shop')):
            answer = mail.reply(m['id'], 'Use the first two.')
        self.assertEqual(mail.unanswered(self.shop), [])
        mail.repair(self.shop)
        mail.repair(self.shop)
        original = next(row for row in mail.messages(self.root) if row['id'] == m['id'])
        self.assertEqual(original['delivery']['status'], 'handed')
        self.assertIn(answer['id'], original['delivery']['reason'])
        self.assertIn('queued', original['delivery']['reason'])
        self.assertEqual(len(board.open_notes(self.root)), 1)
        self.assertIn(answer['id'], board.open_notes(self.root)[0]['text'])
        self.assertNotIn('authentication expired', board.open_notes(self.root)[0]['text'])

    def test_reply_recovery_and_safe_pause_do_not_claim_unproved_limits(self):
        from colony import usage
        m = self.send(ask=True)
        mail.delivered(self.shop, [m])
        mail.report(self.shop, [m], 'reply-delayed', 'authentication expired', 'auth')
        board.delivered(self.root, board.notes(self.root))
        mail.delivered(self.shop, [m])
        recovery = board.open_notes(self.root)[0]['text']
        self.assertIn('no longer observed', recovery)
        self.assertNotIn('can resume', recovery)
        with patch.object(usage, 'paused', return_value={str(self.shop): {'window': 'weekly'}}):
            reason = mail.blocker(self.shop)['reason']
        self.assertIn('configured', reason)
        self.assertIn('safe-pause', reason)
        self.assertNotIn('usage limit', reason)


class ProviderMailProblemTest(unittest.TestCase):
    """Only a current provider diagnostic can explain another project's unanswered mail."""

    def claude(self, output, draft=''):
        return output + '\n────────────────────\n❯ ' + draft + '\n────────────────────'

    def codex(self, output, draft=''):
        return output + '\n› ' + draft

    def test_unknown_provider_has_no_diagnostic(self):
        self.assertIsNone(providers.Provider().mail_problem('API Error: 401 Invalid token', stopped=True))

    def test_claude_current_limit_and_authentication_are_safe_and_specific(self):
        p = providers.get('claude')
        limit = p.mail_problem(self.claude("  ⎿ You've hit your session limit · resets 3:40pm (America/Los_Angeles)"))
        self.assertEqual(limit['code'], 'usage-limit')
        self.assertIn('session', limit['reason'])
        auth = p.mail_problem(self.claude('  ⎿ API Error: 401 Invalid authentication token SECRET-TOKEN'))
        self.assertEqual(auth, {'code': 'authentication', 'reason': 'Claude Code authentication failed (HTTP 401).'})
        self.assertNotIn('SECRET', str(auth))

    def test_codex_current_http_authentication_and_usage_errors(self):
        p = providers.get('codex')
        self.assertEqual(p.mail_problem(self.codex('■ unexpected status 401 Unauthorized: SECRET-TOKEN')),
                         {'code': 'authentication', 'reason': 'Codex authentication failed (HTTP 401).'})
        self.assertEqual(p.mail_problem(self.codex("■ You've hit your usage limit. Visit https://example.test/private")),
                         {'code': 'usage-limit', 'reason': 'Codex usage limit reached.'})

    def test_actual_http_rate_and_server_status_remain_known_causes(self):
        for key, wrap, row in [('claude', self.claude, '  ⎿ API Error: '),
                               ('codex', self.codex, '■ unexpected status ')]:
            with self.subTest(provider=key):
                p = providers.get(key)
                hit = p.mail_problem(wrap(row + '429 Too Many Requests'))
                self.assertEqual(hit['code'], 'usage-limit')
                self.assertIn('429', hit['reason'])
                down = p.mail_problem(wrap(row + '503 Service Unavailable'))
                self.assertEqual(down['code'], 'server-error')
                self.assertIn('503', down['reason'])

    def test_network_errors_use_the_existing_provider_vocabulary(self):
        for key, wrap, row in [('claude', self.claude, "  ⎿ API Error: Can't reach the API server"),
                               ('codex', self.codex, '■ stream disconnected before completion: error sending request')]:
            with self.subTest(provider=key):
                result = providers.get(key).mail_problem(wrap(row))
                self.assertEqual(result['code'], 'network')
                self.assertNotIn('error sending request', result['reason'])
        self.assertIsNone(providers.get('codex').mail_problem(self.codex('■ stream disconnected before completion: Incomplete response returned')))

    def test_history_success_quotes_assistant_prose_and_drafts_are_not_failures(self):
        for key, wrap, error, reply in [('claude', self.claude, '  ⎿ API Error: 401 Invalid token', '● Everything works now.'),
                                       ('codex', self.codex, '■ unexpected status 401 Unauthorized', '• Everything works now.')]:
            p = providers.get(key)
            cases = [wrap(error + '\n' + reply), wrap('> ' + error), wrap('The log said: ' + error),
                     wrap('```\n' + error + '\n```'), wrap('All done.', error),
                     wrap('All done.', 'Please explain:\n' + error),
                     wrap(reply + '\n  ' + error.strip())]
            for case in cases:
                with self.subTest(provider=key, screen=case):
                    self.assertIsNone(p.mail_problem(case))
            self.assertIsNone(p.mail_problem('API Error: 401 Invalid token'))

    def test_a_new_request_can_fail_after_an_earlier_success(self):
        for key, wrap, output in [('claude', self.claude, '● Previous success.\n❯ New request\n  ⎿ API Error: 401 Invalid token'),
                                  ('codex', self.codex, '• Previous success.\n› New request\n■ unexpected status 401 Unauthorized')]:
            with self.subTest(provider=key):
                self.assertEqual(providers.get(key).mail_problem(wrap(output))['code'], 'authentication')

    def test_verified_stopped_console_can_supply_an_unmarked_diagnostic(self):
        for key, row in [('claude', 'API Error: 401 Invalid token SECRET'),
                         ('codex', 'Error: unexpected status 401 Unauthorized SECRET')]:
            with self.subTest(provider=key):
                result = providers.get(key).mail_problem(row, stopped=True)
                self.assertEqual(result['code'], 'authentication')
                self.assertNotIn('SECRET', str(result))
        self.assertIsNone(providers.get('codex').mail_problem('Error: some unknown problem SECRET', stopped=True))


class ConsoleBrowserTest(BoardBase):
    @unittest.skipUnless(os.environ.get('COLONY_BROWSER_TEST') and os.environ.get('COLONY_TEST_XTERM'),
                         'requires isolated Chrome/Playwright and the existing pinned xterm CDN assets')
    def test_phone_cold_player_navigation_rotation_and_reconnect(self):
        board.track(self.root)
        # A real browser terminal and the real WebSocket/tmux bridge, with only a harmless shell behind it.
        console.COMMAND = "printf 'Console recovery fixture ready\\n'; exec /bin/sh"
        catchup = patch.object(console, 'catch_up')
        catchup.start(); self.addCleanup(catchup.stop)
        asset_root = Path(os.environ['COLONY_TEST_XTERM'])
        assets = {'xterm.js': ('application/javascript', (asset_root / 'xterm.js').read_bytes()),
                  'addon-fit.js': ('application/javascript', (asset_root / 'addon-fit.js').read_bytes()),
                  'xterm.css': ('text/css', (asset_root / 'xterm.css').read_bytes())}
        assets['xterm.js'] = (assets['xterm.js'][0], assets['xterm.js'][1] + b'\n{const T=window.Terminal; window.Terminal=class extends T {constructor(...a){super(...a);window.fixtureTerminal=this;}};}')
        body = console.PAGE.format(label='Shell', path='fixture', name='fixture', pid=0, back='/?n=plants&view=console',
                                   token=console.token(), focus='true', scrolled='')
        for old, name in [('https://cdn.jsdelivr.net/npm/@xterm/xterm@5.5.0/lib/xterm.js', 'xterm.js'),
                          ('https://cdn.jsdelivr.net/npm/@xterm/addon-fit@0.10.0/lib/addon-fit.js', 'addon-fit.js'),
                          ('https://cdn.jsdelivr.net/npm/@xterm/xterm@5.5.0/css/xterm.css', 'xterm.css')]:
            body = body.replace(old, '/fixture/' + name)
        def fixture(console_page):
            return ("<!doctype html><html><head><meta name='viewport' content='width=device-width,initial-scale=1'>"
                    "<link rel='stylesheet' href='/static/board.css'></head><body>"
                    '<script>' + board.player_js() + '</script><nav style="height:80px">Fixture projects</nav><main>'
                    "<header><h1>Shell fixture</h1><div class='tabs'><a href='/fixture/chat'>Chat</a>"
                    "<a href='/fixture/console'>Console</a></div></header>"
                    + (body if console_page else '<p>Chat fixture</p>') + '</main></body></html>').encode()
        class Handler(board.Handler):
            def _get(self):
                if self.path.startswith('/chat/line'):
                    data = json.dumps({'line': [], 'projects': {'0': {'name': 'Shell fixture', 'href': '/fixture/chat'}},
                                       'total': 0, 'ready': True}).encode()
                    self.send_response(200); self.send_header('Content-Type', 'application/json')
                    self.send_header('Content-Length', str(len(data))); self.end_headers()
                    return self.wfile.write(data)
                if self.path in ('/fixture/chat', '/fixture/console'):
                    return self._send(200, fixture(self.path.endswith('/console')))
                name = self.path.removeprefix('/fixture/')
                if name in assets:
                    kind, data = assets[name]
                    self.send_response(200); self.send_header('Content-Type', kind)
                    self.send_header('Content-Length', str(len(data))); self.end_headers()
                    return self.wfile.write(data)
                return super()._get()
            def log_message(self, *args):
                pass
        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close); self.addCleanup(server.shutdown)
        import ssl
        cert, key = Path(self.tmp.name) / 'fixture.crt', Path(self.tmp.name) / 'fixture.key'
        subprocess.run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '1',
                        '-subj', '/CN=localhost', '-keyout', str(key), '-out', str(cert)],
                       check=True, capture_output=True)
        secure = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER); tls.load_cert_chain(cert, key)
        secure.socket = tls.wrap_socket(secure.socket, server_side=True)
        threading.Thread(target=secure.serve_forever, daemon=True).start()
        self.addCleanup(secure.server_close); self.addCleanup(secure.shutdown)
        artifacts = Path(os.environ['COLONY_TEST_ARTIFACTS']); artifacts.mkdir(parents=True, exist_ok=True)
        result = subprocess.run(['node', str(ROOT / 'tests/console_browser.js'),
                                 f'http://127.0.0.1:{server.server_address[1]}', str(artifacts),
                                 f'https://127.0.0.1:{secure.server_address[1]}'],
                                capture_output=True, text=True, timeout=90)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('PASS phone Console cold, player navigation, rotation and reconnect', result.stdout)


class ProjectRenameTest(BoardBase):
    def setUp(self):
        super().setUp()
        board.track(self.root)
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), board.Handler)
        self.base = f'http://127.0.0.1:{self.server.server_address[1]}'
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def rename(self, name, **extra):
        data = urllib.parse.urlencode(dict(project=str(self.root), name=name, **extra)).encode()
        return urllib.request.urlopen(urllib.request.Request(self.base + '/project/rename', data=data,
                                      headers={'Origin': self.base}))

    def test_rename_persists_the_label_and_delivers_one_person_directive(self):
        from colony import project_names
        before = console.session_name(self.root)
        address = mail.address(self.root)
        self.assertEqual(self.rename('  Garden journal  ').status, 200)
        self.assertEqual(project_names.name_of(self.root), 'Garden journal')
        self.assertEqual(json.loads((self.root / '.board/name.json').read_text())['name'], 'Garden journal')
        notes = board.notes(self.root)
        self.assertEqual(len(notes), 1)
        self.assertEqual(notes[0]['author'], 'person')
        for text in ['plants', 'Garden journal', 'Their new name:', 'What this means:', 'rename the project folder',
                     'Colony registration', 'old mail address', 'impractical', 'proper bookkeeping']:
            self.assertIn(text, notes[0]['text'])
        self.assertEqual(self.rename('Garden journal').status, 200)
        self.assertEqual(len(board.notes(self.root)), 1)
        self.assertTrue(self.root.is_dir())
        self.assertEqual(console.session_name(self.root), before)
        self.assertEqual(mail.address(self.root), address)
        self.assertEqual(mail.resolve(address), self.root)
        self.assertEqual(board.projects(), [self.root])
        self.assertNotIn('name', board.project_settings(self.root)[1])
        status = json.load(urllib.request.urlopen(self.base + '/status'))
        self.assertEqual(status['projects'][0]['name'], 'Garden journal')
        self.assertEqual(status['projects'][0]['project'], str(self.root))
        from colony.cli import _project
        self.assertEqual(_project('plants'), self.root)
        self.assertEqual(_project('Garden journal'), self.root)

    def test_bad_or_cross_origin_names_make_no_changes(self):
        for name in ['', '   ', 'x' * 121, 'a\nb', 'a\x00b', 'a\x7fb']:
            with self.subTest(name=name), self.assertRaises(urllib.error.HTTPError) as error:
                self.rename(name)
            self.assertEqual(error.exception.code, 400)
        request = urllib.request.Request(self.base + '/project/rename',
                    data=urllib.parse.urlencode({'project': str(self.root), 'name': 'evil'}).encode(),
                    headers={'Origin': 'https://elsewhere.example'})
        with self.assertRaises(urllib.error.HTTPError) as error:
            urllib.request.urlopen(request)
        self.assertEqual(error.exception.code, 403)
        self.assertEqual(board.name_of(self.root), 'plants')
        self.assertFalse((self.root / '.board/name.json').exists())
        self.assertEqual(board.notes(self.root), [])

    def test_markup_is_text_everywhere_and_internal_chat_id_is_stable(self):
        label = "Garden <img src=x onerror=alert(1)> & ' \""
        self.rename(label)
        for page in [board.render(board.registry(), 0), board.all_projects_page(board.registry()),
                     board.sidebar(board.registry(), 0), board.render(board.registry(), 0, 'chat')]:
            self.assertIn(html.escape(label, quote=True), page)
            self.assertNotIn('<img src=x onerror=alert(1)>', page)
        self.assertIn("data-project='plants'", board.render(board.registry(), 0, 'chat'))
        self.assertNotIn(label, board.settings_panel(0, self.root))

    def test_shared_agent_renames_only_its_own_label_and_receives_the_instruction(self):
        from colony import lead
        other = Path(self.tmp.name) / 'other'
        other.mkdir()
        board.track(other)
        lead.pair(self.root, other)
        mine, theirs = len(board.notes(self.root)), len(board.notes(other))
        self.rename('Garden keeper')
        self.assertEqual(board.name_of(self.root), 'Garden keeper')
        self.assertEqual(board.name_of(other), 'other')
        self.assertEqual(len(board.notes(self.root)), mine + 1)
        self.assertEqual(len(board.notes(other)), theirs)
        self.assertIn('declared lead', board.notes(self.root)[-1]['text'])

    def test_display_aliases_are_unique_and_folder_addresses_take_precedence(self):
        from colony import project_names
        from colony.cli import _project
        other = Path(self.tmp.name) / 'other'
        other.mkdir()
        board.track(other)
        self.rename('Same label')
        project_names.rename(other, 'Same label')
        with self.assertRaisesRegex(SystemExit, 'more than one'):
            _project('Same label')
        self.assertEqual(_project('plants'), self.root)
        project_names.rename(other, 'plants')
        self.assertEqual(_project('plants'), self.root)

    def test_stale_list_positions_and_repeated_form_fields_cannot_rename_another_project(self):
        other = Path(self.tmp.name) / 'other'
        other.mkdir()
        board.track(other)
        registry = board.registry()
        registry['projects'].reverse()
        board.save_registry(registry)
        self.rename('Garden journal', p='0')
        self.assertEqual(board.name_of(self.root), 'Garden journal')
        self.assertEqual(board.name_of(other), 'other')
        for fields in [[('project', str(self.root)), ('project', str(other)), ('name', 'wrong')],
                       [('project', str(self.root)), ('name', 'wrong'), ('name', 'also wrong')],
                       [('project', str(self.root.parent)), ('name', 'wrong')]]:
            request = urllib.request.Request(self.base + '/project/rename', data=urllib.parse.urlencode(fields).encode())
            with self.assertRaises(urllib.error.HTTPError):
                urllib.request.urlopen(request)
        self.assertEqual(board.name_of(self.root), 'Garden journal')
        self.assertEqual(board.name_of(other), 'other')
        self.assertEqual(len(board.notes(self.root)), 1)

    def test_an_agent_can_rename_itself_without_claiming_the_person_said_it(self):
        address, session = mail.address(self.root), console.session_name(self.root)
        result = self.cli('rename', '  Garden keeper  ', '--why', 'Matches the work')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(board.name_of(self.root), 'Garden keeper')
        record = json.loads((self.root / '.board/name.json').read_text())
        self.assertEqual(record['changed_by'], 'agent')
        self.assertEqual(record['previous_name'], 'plants')
        self.assertEqual(record['why'], 'Matches the work')
        self.assertTrue(record['changed_at'])
        self.assertEqual(board.notes(self.root), [])
        self.assertIn('project folder', result.stdout)
        self.assertIn('bookkeeping', result.stdout)
        self.assertEqual(mail.address(self.root), address)
        self.assertEqual(console.session_name(self.root), session)
        before = (self.root / '.board/name.json').read_bytes()
        result = self.cli('rename', 'Garden keeper')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.root / '.board/name.json').read_bytes(), before)
        self.rename('Human name')
        self.assertEqual(json.loads((self.root / '.board/name.json').read_text())['changed_by'], 'person')
        self.assertEqual([n['author'] for n in board.notes(self.root)], ['person'])

    def test_agent_rename_uses_its_logical_root_and_refuses_unknown_scopes(self):
        other = Path(self.tmp.name) / 'other'
        other.mkdir()
        board.track(other)
        prior_notes = board.notes(other)
        invoke = lambda project, cwd=self.root, name='Agent name': subprocess.run(
            [sys.executable, '-m', 'colony', 'rename', name], cwd=cwd, capture_output=True, text=True,
            env=dict(os.environ, PYTHONPATH=str(ROOT), COLONY_PROJECT=project))
        result = invoke(str(other))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(board.name_of(self.root), 'plants')
        self.assertEqual(board.name_of(other), 'Agent name')
        outside = Path(self.tmp.name) / 'outside'
        outside.mkdir()
        for scope in [str(outside), str(outside / 'missing'), 'other', '']:
            with self.subTest(scope=scope):
                self.assertNotEqual(invoke(scope).returncode, 0)
        self.assertFalse((outside / '.board').exists())
        (outside / '.board').mkdir()
        self.assertNotEqual(invoke(str(outside)).returncode, 0, 'an unregistered .board is insufficient')
        result = subprocess.run([sys.executable, '-m', 'colony', 'rename', 'Outside'], cwd=outside,
                                capture_output=True, text=True,
                                env={k: v for k, v in dict(os.environ, PYTHONPATH=str(ROOT)).items() if k != 'COLONY_PROJECT'})
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse((outside / '.board/name.json').exists())
        self.assertEqual(board.name_of(self.root), 'plants')
        self.assertEqual(board.name_of(other), 'Agent name')
        self.assertEqual(board.notes(other), prior_notes)

    def test_agent_rename_validates_names_and_has_no_other_project_target(self):
        for name in ['', '   ', 'x' * 121, 'line\nbreak']:
            with self.subTest(name=name):
                self.assertNotEqual(self.cli('rename', name).returncode, 0)
        self.assertNotEqual(self.cli('rename', 'Name', '--project', 'plants').returncode, 0)
        self.assertEqual(board.name_of(self.root), 'plants')
        self.assertEqual(board.notes(self.root), [])
        self.assertFalse((self.root / '.board/name.json').exists())

    @unittest.skipUnless(os.environ.get('COLONY_BROWSER_TEST'), 'requires the isolated Chrome fixture')
    def test_phone_pencils_cancel_save_poll_and_escape(self):
        script = r'''
const {chromium} = require('/opt/colony-test-playwright');
(async () => {
  const browser = await chromium.launch({executablePath: '/opt/colony-test-chrome/chrome',
    headless: true, args: ['--no-sandbox', '--disable-dev-shm-usage']});
  const page = await browser.newPage({viewport: {width: 390, height: 844}});
  const base = process.argv[1], folder = process.argv[2], label = process.argv[3], out = process.argv[4];
  const assert = (ok, why) => { if (!ok) throw new Error(why); };
  await page.goto(base + '/?p=0');
  const pencil = page.locator('h1 .rename-project');
  const box = await pencil.boundingBox();
  assert(box.width >= 44 && box.height >= 44 && box.x + box.width <= 390, 'phone pencil must be reachable');
  let posts = 0;
  page.on('request', r => { if (r.url().endsWith('/project/rename')) posts++; });
  const original = page.url();
  page.once('dialog', d => d.dismiss());
  await pencil.click();
  await page.waitForTimeout(100);
  assert(posts === 0 && page.url() === original, 'cancel must neither save nor navigate');
  page.once('dialog', d => d.accept(label));
  await pencil.click();
  await page.waitForFunction(label => document.querySelector('h1 .project-label').textContent === label, label);
  assert(posts === 1, 'one save');
  assert(await page.locator('nav .project-label').first().textContent() === label, 'sidebar follows header');
  assert(await page.locator('h1 img').count() === 0, 'markup must stay text');
  await page.reload();
  assert(await page.locator('h1 .project-label').textContent() === label, 'reload retains label');
  await page.request.post(base + '/project/rename', {form: {project: folder, name: 'Changed on another device'}});
  await page.waitForFunction(() => document.querySelector('h1 .project-label').textContent === 'Changed on another device');
  await page.screenshot({path: out + '/rename-phone-header.png', fullPage: true});
  await page.goto(base + '/projects');
  const row = page.locator('.prow').first(), rowPencil = row.locator('.rename-project');
  assert(await row.locator('.project-label').textContent() === 'Changed on another device', 'project list follows');
  const listURL = page.url();
  page.once('dialog', d => d.dismiss());
  await rowPencil.click();
  assert(page.url() === listURL, 'list pencil must not follow its project link');
  await rowPencil.focus();
  page.once('dialog', d => d.accept('Keyboard name'));
  await page.keyboard.press('Enter');
  await page.waitForFunction(() => document.querySelector('.prow .project-label').textContent === 'Keyboard name');
  await page.screenshot({path: out + '/rename-phone-list.png', fullPage: true});
  await browser.close();
})().catch(e => { console.error(e); process.exit(1); });
'''
        artifacts = Path(os.environ['COLONY_TEST_ARTIFACTS'])
        artifacts.mkdir(parents=True, exist_ok=True)
        result = subprocess.run(['node', '-e', script, self.base, str(self.root), '<img src=x onerror=alert(1)>',
                                 str(artifacts)], capture_output=True, text=True, timeout=90)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


class ProjectRenameRetryTest(unittest.TestCase):
    def setUp(self):
        from colony import project_names
        self.names = project_names
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / 'plants'
        self.root.mkdir()
        guidance = patch.object(project_names, 'guidance', return_value='Keep the original project guidance.')
        guidance.start()
        self.addCleanup(guidance.stop)

    def record(self):
        return json.loads((self.root / '.board/name.json').read_text())

    def test_retry_repairs_a_failed_note_with_the_original_person_event(self):
        append = board.append
        def fail_note(root, filename, value):
            if filename == 'notes.jsonl':
                raise OSError('note write failed')
            return append(root, filename, value)
        with patch.object(board, 'now', return_value='2026-10-28T10:00:00Z'), \
                patch.object(board, 'append', side_effect=fail_note), self.assertRaises(OSError):
            self.names.rename(self.root, 'Garden journal', why='Original reason')
        before = self.record()
        self.assertEqual(self.names.name_of(self.root), 'Garden journal')
        self.assertEqual(board.notes(self.root), [])
        # The retry caller supplies neither the origin nor the event time of the saved change.
        with patch.object(board, 'now', return_value='2026-10-29T11:00:00Z'), \
                patch.object(self.names, 'guidance', return_value='Changed guidance.'):
            self.assertFalse(self.names.rename(self.root, 'Garden journal', changed_by='agent', why='Retry reason'))
        notes = board.notes(self.root)
        self.assertEqual(len(notes), 1)
        self.assertEqual(notes[0]['author'], 'person')
        self.assertEqual(notes[0]['at'], '2026-10-28T10:00:00Z')
        self.assertIn('from "plants" to "Garden journal"', notes[0]['text'])
        self.assertIn('Keep the original project guidance.', notes[0]['text'])
        for key in ('name', 'previous_name', 'changed_by', 'changed_at', 'why'):
            self.assertEqual(self.record()[key], before[key])
        saved_name = (self.root / '.board/name.json').read_bytes()
        saved_notes = (self.root / '.board/notes.jsonl').read_bytes()
        self.assertFalse(self.names.rename(self.root, 'Garden journal'))
        self.assertEqual((self.root / '.board/name.json').read_bytes(), saved_name)
        self.assertEqual((self.root / '.board/notes.jsonl').read_bytes(), saved_notes)

    def test_write_then_error_retry_does_not_duplicate_an_already_addressed_note(self):
        append = board.append
        def write_then_fail(root, filename, value):
            result = append(root, filename, value)
            if filename == 'notes.jsonl':
                raise OSError('note written but acknowledgement failed')
            return result
        with patch.object(board, 'now', side_effect=['2026-10-28T10:00:00Z', '2026-10-28T10:00:01Z']), \
                patch.object(board, 'append', side_effect=write_then_fail), self.assertRaises(OSError):
            self.names.rename(self.root, 'Garden journal')
        [note] = board.notes(self.root)
        board.append(self.root, 'notes.jsonl', dict(type='addressed', of=note['id'],
                                                  at=board.now(), text='Acted on it.'))
        saved_notes = (self.root / '.board/notes.jsonl').read_bytes()
        with patch.object(board, 'now', return_value='2026-10-29T11:00:00Z'):
            self.assertFalse(self.names.rename(self.root, 'Garden journal'))
            self.assertFalse(self.names.rename(self.root, 'Garden journal'))
        self.assertEqual((self.root / '.board/notes.jsonl').read_bytes(), saved_notes)
        self.assertEqual(board.notes(self.root)[0]['at'], '2026-10-28T10:00:00Z')
        self.assertEqual(board.notes(self.root)[0]['author'], 'person')
        self.assertEqual(self.record()['previous_name'], 'plants')
        self.assertEqual(self.record()['changed_at'], '2026-10-28T10:00:00Z')

    def test_a_different_agent_rename_repairs_the_person_notice_before_replacing_the_record(self):
        with patch.object(board, 'append', side_effect=OSError('note write failed')), self.assertRaises(OSError):
            self.names.rename(self.root, 'Garden journal')
        self.assertTrue(self.names.rename(self.root, 'Garden keeper', changed_by='agent'))
        notes = board.notes(self.root)
        self.assertEqual(len(notes), 1)
        self.assertIn('from "plants" to "Garden journal"', notes[0]['text'])
        self.assertNotIn('Garden keeper', notes[0]['text'])
        self.assertEqual(notes[0]['author'], 'person')
        self.assertEqual(self.record()['previous_name'], 'Garden journal')
        self.assertEqual(self.record()['changed_by'], 'agent')

    def test_an_agent_event_stays_quiet_even_if_the_person_retries_its_name(self):
        self.assertTrue(self.names.rename(self.root, 'Garden keeper', changed_by='agent', why='Matches the work'))
        saved = (self.root / '.board/name.json').read_bytes()
        self.assertFalse(self.names.rename(self.root, 'Garden keeper'))
        self.assertEqual((self.root / '.board/name.json').read_bytes(), saved)
        self.assertEqual(board.notes(self.root), [])


class ReadingFollowTest(BoardBase):
    def test_a_touch_stops_a_scroll_the_reading_began_and_no_clock_is_kept(self):
        node = shutil.which('node')
        if not node:
            self.skipTest('Node is needed for the production reading-follow module')
        result = subprocess.run([node, str(ROOT / 'tests/reading_follow.js')], input=board.player_js(), text=True,
                                capture_output=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('PASS production reading-follow clock', result.stdout)

    def serve_reading(self, feed=None):
        board.track(self.root)
        feed = feed or ("<div class='msg'><section class='say' data-k='part1' data-t='A'><p>First part. Another sentence.</p></section>"
                "<div style='height:1600px'></div><section class='say' data-k='part2' data-t='A'><p>Second part. More sentences.</p></section>"
                "<section class='say' data-k='explicit' data-t='E'><p>Opening sentence.</p>"
                "<div style='height:1600px'></div><p>Last sentence.</p></section></div>")
        with patch.object(board, 'chat_feed', return_value=feed), patch('colony.voice.ready', return_value=False):
            chat = board.chat_page('0', self.root)
        other = Path(self.tmp.name) / 'other-chat'; other.mkdir(); board.track(other)
        with patch.object(board, 'chat_feed', return_value=feed), patch('colony.voice.ready', return_value=False), patch.object(board, 'name_of', return_value='plants'):
            other_chat = board.chat_page('1', other)
        with patch.object(board, 'chat_feed', return_value=feed), patch('colony.voice.ready', return_value=False), patch.object(board, 'name_of', return_value='Renamed plants'):
            renamed_chat = board.chat_page('0', self.root)
        (self.root / 'listening.md').write_text('# Opening\nDocument first sentence. Another sentence.\n\n## Closing\nDocument last sentence. The end.')
        link = "<a id='fixture-manual' href='/fixture/reading-manual' style='position:fixed;right:12px;top:100px;z-index:99'>Manual page</a>"
        pages = {
            '/fixture/reading-source': "<h1>Source Chat</h1><div id='chat'><p style='height:2500px'>Keep my reading place.</p></div><form id='composer'><textarea></textarea></form>",
            '/fixture/reading-chat': link + chat,
            '/fixture/reading-other': link + other_chat,
            '/fixture/reading-renamed': link + renamed_chat,
            '/fixture/reading-manual': '<h1>Manual page</h1>',
            '/fixture/reading-external': "<h1>Dependency Chat</h1><div id='chat'></div><form id='composer'><textarea></textarea></form><script src='/fixture/reading-dependency.js'></script><script>window.fixtureActivated=(window.fixtureActivated||0)+1;</script>",
        }
        reg = board.registry()
        class Handler(board.Handler):
            def _get(self):
                if self.path in pages:
                    return self._send(200, board.shell(reg, 0, pages[self.path]).encode())
                return super()._get()
            def log_message(self, *args):
                pass
        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close); self.addCleanup(server.shutdown)
        return f'http://127.0.0.1:{server.server_address[1]}'

    @unittest.skipUnless(os.environ.get('COLONY_BROWSER_TEST'), 'requires isolated Chrome/Playwright')
    def test_phone_follow_goes_from_anywhere_when_on_never_when_off_and_lets_go_when_left(self):
        base = self.serve_reading()
        result = subprocess.run(['node', str(ROOT / 'tests/reading_follow_browser.js'), base],
                                text=True, capture_output=True, timeout=45)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('PASS follow by the switch: from anywhere when on, never when off, off when left by hand', result.stdout)

    @unittest.skipUnless(os.environ.get('COLONY_BROWSER_TEST'), 'requires isolated Chrome/Playwright')
    def test_phone_follow_switch_on_off_left_by_hand_and_kept(self):
        base = self.serve_reading()
        result = subprocess.run(['node', str(ROOT / 'tests/reading_controls_browser.js'), base], text=True,
                                capture_output=True, timeout=45)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('PASS the follow switch: on, off, left by hand, kept, and typed words', result.stdout)

    @unittest.skipUnless(os.environ.get('COLONY_BROWSER_TEST'), 'requires isolated Chrome/Playwright')
    def test_phone_current_sentence_in_long_reply_follows_without_a_clock(self):
        paragraphs = ''.join(
            f'<p>Paragraph {i} opens with a quiet walk beside the river and a patient look at the hills. '
            f'Current sentence number {i} follows the winding trail toward the distant lighthouse and its sheltered garden.</p>'
            for i in range(1, 25))
        base = self.serve_reading("<div class='msg'><section class='say' data-k='long' data-t='A'>"
                                  + paragraphs + "</section></div><div style='height:1200px'></div>")
        result = subprocess.run(['node', str(ROOT / 'tests/reading_refocus_browser.js'), base], text=True,
                                capture_output=True, timeout=45)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('PASS the sentence being read: no clock; scrolled away, it lets go; one tap goes back', result.stdout)

    @unittest.skipUnless(os.environ.get('COLONY_BROWSER_TEST'), 'requires isolated Chrome/Playwright')
    def test_phone_the_sentence_glows_and_turns_up_before_it_reaches_the_thumb_button_or_the_player(self):
        # the person, Nov 19: the last line before a turn sat behind the player; and a soft glow, not a block
        base = self.serve_reading("<div class='msg'><section class='say' data-k='long' data-t='A'>"
                                  + ''.join(f'<p>Short line number {n} goes on.</p>' for n in range(1, 41))
                                  + "</section></div><div style='height:1200px'></div>")
        shots = os.environ.get('COLONY_SHOTS') or tempfile.mkdtemp()
        for scheme in ('light', 'dark'):
            result = subprocess.run(['node', str(ROOT / 'tests/reading_glow_browser.js'), base, shots, scheme], text=True,
                                    capture_output=True, timeout=90)
            self.assertEqual(result.returncode, 0, scheme + ': ' + result.stdout + result.stderr)
            self.assertIn('PASS the glow and the bottom margin', result.stdout)

    @unittest.skipUnless(os.environ.get('COLONY_BROWSER_TEST'), 'requires isolated Chrome/Playwright')
    def test_phone_scrolled_away_follow_lets_go_shows_it_and_one_tap_goes_back(self):
        # the person, Nov 19: scrolled away, the page stayed there while the switch still showed on, so going back
        # took two taps, off and on
        base = self.serve_reading("<div class='msg'><section class='say' data-k='long' data-t='A'>"
                                  + ''.join(f'<p>Short line number {n} goes on.</p>' for n in range(1, 41))
                                  + "</section></div><div style='height:1200px'></div>")
        result = subprocess.run(['node', str(ROOT / 'tests/reading_away_browser.js'), base], text=True,
                                capture_output=True, timeout=90)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('PASS scrolled away or back: Follow lets go, shows it, and one tap goes back', result.stdout)

    @unittest.skipUnless(os.environ.get('COLONY_BROWSER_TEST'), 'requires isolated Chrome/Playwright')
    def test_phone_collapsed_auto_pause_keeps_arrivals_until_explicit_resume(self):
        base = self.serve_reading()
        result = subprocess.run(['node', str(ROOT / 'tests/auto_pause_browser.js'), base], text=True,
                                capture_output=True, timeout=45)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('PASS collapsed Auto pause and persistent queue', result.stdout)



# ---------------------------------------------------------------- R142: idle sessions hibernate
# Each test has its own board home and stand-in consoles (`sleep 60` in tmux, from BoardBase); none touches a real
# console, the real home or a project folder.
from contextlib import ExitStack  # noqa: E402
import io  # noqa: E402
from colony import hibernate, wakes  # noqa: E402

LATER = hibernate.HIBERNATE + 60


class HibernateBase(BoardBase):
    def setUp(self):
        super().setUp()
        board.track(self.root)
        self.name = console.session_name(self.root)
        console.ensure(self.root)
        self.assertTrue(console.running(self.name))
        hibernate._looked[0] = 0.0
        hibernate._woke.clear()
        # a conversation colony remembers for it: what it resumes when it wakes
        self.transcript = Path(self.tmp.name) / "conv.jsonl"
        self.transcript.write_text(json.dumps({"type": "user", "message": {"content": "hi"}}) + "\n")
        console.remember(self.root, "conv-1", str(self.transcript))

    def quiet(self, stack, **over):
        """Everything that could keep it awake, settled; `over` sets one back."""
        values = dict(last_turn=time.time() - LATER, state="idle", drafting=False, attached=False, busy=None,
                      commands=[], helpers=[])
        values.update(over)
        from colony import chat, lingering
        stack.enter_context(patch.object(hibernate, "last_turn", return_value=values["last_turn"]))
        real = console.snapshot

        def snap(root, lines=6, name=None):
            if not console.running(name or console.session_name(root)):
                return real(root, lines, name)
            return {"state": values["state"], "lines": []}
        stack.enter_context(patch.object(console, "snapshot", side_effect=snap))
        stack.enter_context(patch.object(console, "drafting", return_value=values["drafting"]))
        stack.enter_context(patch.object(console, "attached", return_value=values["attached"]))
        stack.enter_context(patch.object(console, "busy", return_value=values["busy"]))
        stack.enter_context(patch.object(lingering, "commands", return_value=values["commands"]))
        stack.enter_context(patch.object(chat, "helpers", return_value=values["helpers"]))

    def sleep_now(self):
        with ExitStack() as stack:
            self.quiet(stack)
            self.assertTrue(hibernate.hibernate(self.root))
        self.assertFalse(console.running(self.name))
        self.assertTrue(hibernate.asleep(self.root))


class HibernateStaysAwakeTest(HibernateBase):
    def reason(self, **over):
        with ExitStack() as stack:
            self.quiet(stack, **over)
            return hibernate.awake(self.root)

    def test_it_may_sleep_only_when_nothing_keeps_it_awake(self):
        self.assertIsNone(self.reason())
        self.assertEqual(self.reason(last_turn=time.time() - 3600), "took a turn within the day")
        self.assertEqual(self.reason(state="working"), "working", "mid-turn")
        self.assertEqual(self.reason(state="needs you"), "needs you", "a choice on its screen")
        self.assertEqual(self.reason(drafting=True), "something is typed in its box")
        self.assertEqual(self.reason(attached=True), "someone is at its terminal")
        self.assertEqual(self.reason(busy="a command it started is still running"), "a command it started is still running")
        self.assertEqual(self.reason(commands=[{"pid": 1}]), "a background command still runs")
        self.assertEqual(self.reason(helpers=[{"name": "colony-rote"}]), "a helper still runs")

    def test_a_wake_of_its_own_keeps_it_awake(self):
        wakes.make(self.root, "check the build", within="2h")
        self.assertEqual(self.reason(), "a wake of its own is set")

    def test_a_safe_pause_or_a_limit_waiting_to_lift_keeps_it_awake(self):
        from colony import usage
        usage.folder().mkdir(parents=True, exist_ok=True)
        (usage.folder() / "paused.json").write_text(json.dumps({str(self.root): {"provider": "claude"}}))
        self.assertEqual(self.reason(), "the safe pause holds it until the reset")
        (usage.folder() / "paused.json").write_text("{}")
        (usage.folder() / "cut.json").write_text(json.dumps({str(self.root): {"n": 1, "until": time.time() + 86400}}))
        self.assertIn("usage limit", self.reason())

    def test_something_waiting_to_be_handed_over_keeps_it_awake(self):
        board.add_note(self.root, None, "Look at this", author="person")
        self.assertEqual(self.reason(), "something waits to be handed to it")


class HibernateSleepsTest(HibernateBase):
    def test_after_a_day_idle_the_watcher_closes_it_and_records_the_conversation(self):
        with ExitStack() as stack:
            self.quiet(stack, last_turn=time.time() - 3600)
            self.assertEqual(hibernate.tick(), [], "a turn within the day: awake")
        self.assertTrue(console.running(self.name))
        hibernate._looked[0] = 0.0
        with ExitStack() as stack:
            self.quiet(stack)
            self.assertEqual(hibernate.tick(), [self.root])
        self.assertFalse(console.running(self.name), "its session and program are stopped")
        row = hibernate.asleep(self.root)
        self.assertEqual(row["conversation"], "conv-1")
        self.assertEqual(row["session"], self.name)
        self.assertEqual(json.loads((board.home() / "hibernating.json").read_text())[str(self.root)]["conversation"], "conv-1")
        snap = console.snapshot(self.root)
        self.assertEqual(snap["state"], "off")
        self.assertTrue(snap["asleep"])
        self.assertIn("next message wakes it", snap["lines"][0])
        self.assertIn("ChatGPT apps can't reach it", snap["lines"][0])

    def test_the_watcher_looks_only_every_few_minutes(self):
        with ExitStack() as stack:
            self.quiet(stack)
            now = time.time()
            hibernate._looked[0] = now
            self.assertEqual(hibernate.tick(now=now + 60), [])
            self.assertTrue(console.running(self.name))
            self.assertEqual(hibernate.tick(now=now + hibernate.CHECK + 1), [self.root])

    def test_the_watcher_pass_runs_it(self):
        with patch.object(hibernate, "tick") as tick:
            monitor.Watcher().tick()
        tick.assert_called_once()


class HibernateWakesTest(HibernateBase):
    def watch_ensure(self, stack, order):
        real = console.ensure

        def ensure(root, *a, **k):
            order.append(("ensure", Path(root)))
            return real(root, *a, **k)
        stack.enter_context(patch.object(console, "ensure", side_effect=ensure))

    def assert_woken(self):
        self.assertTrue(console.running(self.name), "started again")
        self.assertIsNone(hibernate.asleep(self.root), "the record is cleared")

    def test_typing_into_it_starts_it_first(self):
        self.sleep_now()
        order = []
        with ExitStack() as stack:
            self.watch_ensure(stack, order)
            stack.enter_context(patch.object(console, "ready", side_effect=lambda name, wait=0: order.append(("ready", wait))))
            console.type_into(self.name, "[colony] You have a note.")
        self.assertEqual(order[0], ("ensure", self.root), "started before anything is typed")
        self.assertEqual(order[1], ("ready", hibernate.WAKE_WAIT), "its box waited for as it comes up")
        self.assert_woken()

    def test_the_persons_pasted_message_starts_it_first(self):
        self.sleep_now()
        order = []
        with ExitStack() as stack:
            self.watch_ensure(stack, order)
            stack.enter_context(patch.object(console, "ready", side_effect=lambda name, wait=0: order.append(("ready", wait))))
            stack.enter_context(patch.object(console, "asking", return_value=True))
            console.paste_into(self.name, "line one\nline two", answer=False)
        self.assertEqual(order[0], ("ensure", self.root))
        self.assert_woken()

    def test_colony_words_dont_wake_a_project_the_person_paused(self):
        self.sleep_now()
        board.pause_project(self.root)
        self.assertFalse(console.type_into(self.name, "[colony] carry on"))
        self.assertFalse(console.running(self.name))

    def test_the_boards_message_tell_and_reply_start_it_through_ensure(self):
        self.sleep_now()
        console.ensure(self.root)          # as Chat, the console page's Message, /reply and colony tell do
        self.assert_woken()
        waited = []
        with patch.object(console, "ready", side_effect=lambda name, wait=0: waited.append(wait)), \
                patch.object(console, "asking", return_value=True):
            console.paste_into(self.name, "Water the ferns", answer=False, wait=20)
        self.assertEqual(waited, [hibernate.WAKE_WAIT], "just woken, it reads its conversation back: its box waited for longer")

    def test_colony_tell_wakes_it(self):
        self.sleep_now()
        r = self.cli("tell", self.root.name, "Look at the pots")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assert_woken()

    def test_a_note_mail_or_gate_answer_is_delivered_by_starting_it(self):
        for deliver in ("note", "gate", "mail"):
            with self.subTest(deliver):
                self.sleep_now()
                if deliver == "note":
                    board.add_note(self.root, None, "Water the ferns", author="person")
                elif deliver == "gate":
                    g = board.add_gate(self.root, "Which pot?")
                    board.answer_gate(self.root, g["id"], "the blue one")
                else:
                    from colony import mail
                    reg = board.registry()
                    reg["settings"]["messaging"] = True
                    board.save_registry(reg)
                    mail.send(mail.address(self.root), "hello from next door")
                order = []
                with ExitStack() as stack:
                    self.watch_ensure(stack, order)
                    monitor.Watcher().mail()
                self.assertIn(("ensure", self.root), order)
                self.assert_woken()
                for n in board.open_notes(self.root):
                    board.append(self.root, "notes.jsonl", {"type": "delivered", "of": n["id"], "at": board.now()})

    def test_a_wake_falling_due_wakes_it(self):
        self.sleep_now()
        w = wakes.make(self.root, "check the build", within="1h")
        wakes.tick(now=board.epoch(w["due"]) + 1)
        self.assertTrue(any(n.get("kind") == "wake" for n in board.open_notes(self.root)))
        monitor.Watcher().mail()
        self.assert_woken()

    def test_the_carry_on_nudge_wakes_it_for_work_it_can_start(self):
        from colony import carryon
        self.sleep_now()
        carryon._idle.clear()
        with patch.object(carryon, "startable", return_value=["R3"]), patch.object(carryon, "wanted", return_value=True), \
                patch.object(console, "ready", return_value=None):
            carryon.tick(now=1000)
            self.assertFalse(console.running(self.name), "not yet: idle a while first, as for any console")
            carryon.tick(now=1000 + carryon.IDLE + 1)
        self.assert_woken()

    def test_a_network_recovery_nudge_wakes_it(self):
        from colony import recovery
        self.sleep_now()
        found = {"key": "k1", "at": 0, "ok_at": 0, "helpers": [], "error": "connection reset"}
        with patch.object(recovery, "stop", return_value=found), patch.object(recovery, "reachable", return_value=True), \
                patch.object(console, "ready", return_value=None):
            recovery.tick(self.root)
        self.assert_woken()

    def test_turbos_nudge_counts_it_idle_and_wakes_it(self):
        from colony import turbo
        self.sleep_now()
        with patch.object(turbo, "options", return_value={"turbo_models": False}), \
                patch.object(turbo, "wanted", return_value={"deeper": True}), \
                patch.object(turbo, "due", return_value=True), patch.object(turbo, "said_nothing", return_value=False), \
                patch.object(turbo, "advice_due", return_value=False), patch.object(turbo, "held", return_value=None), \
                patch.object(turbo, "settled", return_value=True), patch.object(console, "ready", return_value=None):
            rec = {"projects": {}, "resets_at": time.time() + 86400}
            turbo.visit({}, rec, self.root, providers.key(providers.of(self.root)), time.time(), {})
        self.assert_woken()

    def test_the_resumed_console_uses_the_remembered_conversation(self):
        self.sleep_now()
        prov = providers.of(self.root)
        got = {}

        def command(label, s, resume=None, root=None):
            got["resume"] = resume
            return "sleep 60"
        with patch.object(console, "COMMAND", None), patch.object(type(prov), "command", side_effect=command):
            console.command(self.root.name, self.root)
        self.assertEqual(got["resume"], "conv-1")
        self.assertEqual(hibernate.asleep(self.root)["conversation"], "conv-1")

    def test_dev_mail_leaves_a_sleeper_asleep_and_plain_mail_wakes_it(self):
        """R148: a dev report waits for colony's next turn; it never wakes a sleeping colony, as plain mail does."""
        from colony import mail
        board.set_setting("messaging", "on")
        self.sleep_now()
        m = mail.send(mail.address(self.root), "colony gate's wording misled me", dev=True)
        self.assertTrue(m["dev"] and m["quiet"])
        order = []
        with ExitStack() as stack:
            self.watch_ensure(stack, order)
            monitor.Watcher().mail()
        self.assertNotIn(("ensure", self.root), order, "dev mail wakes no one")
        self.assertTrue(hibernate.asleep(self.root))
        with ExitStack() as stack:
            self.quiet(stack)
            self.assertIsNone(hibernate.held(self.root), "nor keeps one awake")
        fresh, _ = mail.deliver(self.root, mark=False)
        self.assertIn("(dev report)", mail.render(fresh, "Mail:"), "the tag shows when it is read")
        mail.send(mail.address(self.root), "you are blocking me")
        with ExitStack() as stack:
            self.watch_ensure(stack, order)
            monitor.Watcher().mail()
        self.assertIn(("ensure", self.root), order, "plain mail wakes it as before")
        self.assert_woken()
        self.assertIn("[dev]", self.cli("mail").stdout)


class DevModeTest(BoardBase):
    """R148: one switch; while on, every project's instructions carry the dev line, colony's own its own line."""
    def setUp(self):
        super().setUp()
        board.track(self.root)                                    # stands in for colony's own repository
        self.ferns = Path(self.tmp.name) / "ferns"
        self.ferns.mkdir()
        board.track(self.ferns)
        self.moss = Path(self.tmp.name) / "moss"
        (self.moss / ".board").mkdir(parents=True)
        board.project_settings(self.moss, {"provider": "codex"})
        board.track(self.moss)
        own = patch.object(board, "colony_project", return_value=self.root)
        own.start()
        self.addCleanup(own.stop)

    def texts(self):
        return {"colony": (self.root / "CLAUDE.md").read_text(), "ferns": (self.ferns / "CLAUDE.md").read_text(),
                "moss": (self.moss / "AGENTS.md").read_text()}

    def test_the_line_is_in_every_project_but_colony_while_on_and_gone_when_off(self):
        board.set_setting("dev_mode", "on")
        line = board.DEV_LINE.replace("{name}", "plants").strip()
        got = self.texts()
        for name in ("ferns", "moss"):
            self.assertIn(line, got[name], name)
            self.assertNotIn(board.DEV_OWN.strip(), got[name])
        self.assertNotIn(line, got["colony"], "colony doesn't report to itself")
        self.assertIn(board.DEV_OWN.strip(), got["colony"], "it hears the reports arrive as quiet mail")
        self.assertLess(len(line.split()), 75, "about 60 words, read on every turn")
        board.set_setting("dev_mode", "off")
        for name, text in self.texts().items():
            self.assertNotIn("Dev mode is on", text, name)

    def test_the_switch_shows_only_where_colony_is_a_project(self):
        self.assertIn("name='dev_mode'", board.settings_page(board.registry()))
        with patch.object(board, "colony_project", return_value=None):
            self.assertNotIn("name='dev_mode'", board.settings_page(board.registry()))
            self.assertEqual(board.dev_line(self.ferns), "", "nor any line: nobody would receive the reports")

    def test_colony_project_is_found_by_its_source_folder(self):
        source = Path(board.__file__).resolve().parent.parent
        self.assertIsNone(REAL_COLONY_PROJECT([self.root, self.ferns]))
        self.assertEqual(REAL_COLONY_PROJECT([self.ferns, source]), source)


REAL_COLONY_PROJECT = board.colony_project


class HibernatePausedTest(HibernateBase):
    def setUp(self):
        super().setUp()
        reg = board.registry()
        reg["settings"]["messaging"] = True
        board.save_registry(reg)

    def assert_may_sleep(self):
        with ExitStack() as stack:
            self.quiet(stack)
            self.assertIsNone(hibernate.awake(self.root))
            self.assertIsNone(hibernate.cold(self.root, time.time()))
            self.assertEqual(hibernate.tick(), [self.root])
        self.assertFalse(console.running(self.name))
        self.assertEqual(hibernate.asleep(self.root)["conversation"], "conv-1")

    def test_a_paused_project_with_a_held_note_may_sleep(self):
        board.pause_project(self.root)
        board.add_note(self.root, None, "Water the ferns", author="person")
        self.assert_may_sleep()

    def test_a_paused_project_with_held_mail_may_sleep(self):
        board.pause_project(self.root)
        mail.send(mail.address(self.root), "Hello from next door")
        self.assert_may_sleep()

    def assert_stays_asleep(self, kind):
        self.sleep_now()
        board.pause_project(self.root)
        watcher = monitor.Watcher()
        if kind.endswith("mail"):
            mail.send(mail.address(self.root), kind, urgent=kind == "urgent mail")
        else:
            board.add_note(self.root, None, kind, author="colony", quiet=kind == "quiet note")
        with patch.object(console, "ensure", wraps=console.ensure) as ensure:
            watcher.mail()
        ensure.assert_not_called()
        self.assertFalse(console.running(self.name))
        self.assertEqual(hibernate.asleep(self.root)["conversation"], "conv-1")
        self.assertTrue(all(not n["delivered_at"] for n in board.open_notes(self.root)))
        self.assertTrue(all(not m["delivered_at"] for m in mail.inbox(self.root)))
        self.assertTrue(all(m["delivery"]["code"] == "project-paused" for m in mail.inbox(self.root)))

    def test_a_held_note_does_not_wake_a_paused_sleeper(self):
        self.assert_stays_asleep("note")

    def test_a_held_quiet_note_does_not_wake_a_paused_sleeper(self):
        self.assert_stays_asleep("quiet note")

    def test_held_mail_does_not_wake_a_paused_sleeper(self):
        self.assert_stays_asleep("mail")

    def test_held_urgent_mail_does_not_wake_a_paused_sleeper(self):
        self.assert_stays_asleep("urgent mail")

    def test_resuming_wakes_and_delivers_in_the_same_conversation(self):
        self.sleep_now()
        board.pause_project(self.root)
        note = board.add_note(self.root, None, "Water the ferns", author="person")
        quiet = board.add_note(self.root, None, "Cleanup check", author="colony", quiet=True)
        letter = mail.send(mail.address(self.root), "Hello from next door")
        watcher = monitor.Watcher()
        watcher.mail()
        self.assertTrue(hibernate.asleep(self.root))
        self.assertEqual(board.resume_project(self.root), "resumed")
        prov = providers.of(self.root)
        with patch.object(console, "COMMAND", None), patch.object(providers, "installed", return_value=True), \
                patch.object(type(prov), "command", return_value="sleep 60") as command:
            watcher.mail()
        self.assertEqual(command.call_args.kwargs["resume"], "conv-1")
        self.assertTrue(console.running(self.name), (console.died(self.name), mail.inbox(self.root)))
        self.assertIsNone(hibernate.asleep(self.root))
        with ExitStack() as stack:
            self.quiet(stack)
            stack.enter_context(patch.object(console, "age", return_value=3600))
            typed = stack.enter_context(patch.object(console, "type_into", return_value=True))
            watcher.mail()
        self.assertIn("mail from another project", typed.call_args.args[1])
        self.assertTrue({note["id"], quiet["id"], letter["id"]} <= watcher.nudged)
        fresh_notes, _ = board.deliver(self.root)
        fresh_mail, _ = mail.deliver(self.root)
        self.assertTrue({note["id"], quiet["id"]} <= {n["id"] for n in fresh_notes})
        self.assertEqual([m["id"] for m in fresh_mail], [letter["id"]])
        self.assertTrue(all(n["delivered_at"] for n in board.open_notes(self.root)))
        self.assertTrue(mail.inbox(self.root)[0]["delivered_at"])

    def test_a_person_pause_does_not_hide_a_scheduled_wake(self):
        board.pause_project(self.root)
        board.add_note(self.root, None, "Water the ferns", author="person")
        wakes.make(self.root, "check the build", within="2h")
        with ExitStack() as stack:
            self.quiet(stack)
            self.assertEqual(hibernate.awake(self.root), "a wake of its own is set")


class HibernateViewingTest(HibernateBase):
    def test_viewing_it_on_the_board_doesnt_wake_it(self):
        self.sleep_now()
        reg = board.registry()
        pid = board.projects().index(self.root)
        for view in ("overview", "chat", "console", "roadmap"):
            page = board.render(reg, pid, view)
            self.assertFalse(console.running(self.name), view)
            if view in ("chat", "console"):
                self.assertIn("<p class='muted asleep'>Asleep since", page, view)
            if view == "overview":
                self.assertIn("<div class='asleep muted'>Asleep after a day", page, "shown, not hidden")
        rows = json.loads(board.status_payload(reg, board.projects()))["projects"]
        self.assertEqual(rows[0]["shown"], "asleep")
        self.assertTrue(hibernate.asleep(self.root))
        self.assertFalse(console.running(self.name))

    def frame(self, payload, opcode=1):
        data = json.dumps(payload).encode() if opcode == 1 else payload
        mask = b"\x01\x02\x03\x04"
        return bytes([0x80 | opcode, 0x80 | len(data)]) + mask + bytes(c ^ mask[i % 4] for i, c in enumerate(data))

    def test_its_console_page_waits_for_a_key_before_waking_it(self):
        self.sleep_now()
        page, client = socket.socketpair()
        try:
            client.sendall(self.frame({"r": [120, 40]}) + self.frame({"i": "x"}))
            self.assertEqual(console._asleep_until_touched(page, self.root), [120, 40])
            told = client.recv(65536)
            self.assertIn(b"Press any key to wake it", told)
            self.assertFalse(console.running(self.name), "the key wakes it in bridge(), through ensure")
            client.sendall(self.frame(b"", opcode=8))
            self.assertFalse(console._asleep_until_touched(page, self.root), "the page left: nothing woken")
        finally:
            page.close()
            client.close()
        self.assertIsNone(console._asleep_until_touched(None, Path(self.tmp.name) / "nothing"), "not asleep: as before")


class HibernateCodexTest(HibernateBase):
    def test_codex_drains_its_own_project_host_and_never_the_repair_host(self):
        from colony import codex_remote, repair
        codex = providers.get("codex")
        drained = []
        with patch.object(codex_remote, "alive", return_value=True), \
                patch.object(codex_remote, "drain", side_effect=lambda home, timeout=15: drained.append(home) or True), \
                patch.object(codex_remote, "stop_host") as stop_host:
            self.assertTrue(codex.hibernate(self.root))
        self.assertEqual(drained, [codex_remote.home_for(self.root)])
        self.assertNotEqual(drained[0].parent, repair._home("codex").parent)
        stop_host.assert_not_called()                  # graceful only: a turn in flight is never cut
        with patch.object(codex_remote, "alive", return_value=True), \
                patch.object(codex_remote, "drain", return_value=False):
            self.assertFalse(codex.hibernate(self.root), "a host that won't drain keeps its console awake")

    def test_a_provider_that_refuses_keeps_the_console_awake(self):
        prov = providers.of(self.root)
        with ExitStack() as stack:
            self.quiet(stack)
            stack.enter_context(patch.object(type(prov), "hibernate", return_value=False))
            self.assertFalse(hibernate.hibernate(self.root))
        self.assertTrue(console.running(self.name))
        self.assertIsNone(hibernate.asleep(self.root))

    def test_claude_code_has_nothing_to_let_go(self):
        self.assertTrue(providers.get("claude").hibernate(self.root))



class HibernateColdStartTest(HibernateBase):
    """From cold, colony starts with most projects asleep (R142). The person, 2026-11-01: "Colony could start in first
    load full hybernate except for projects last active in the 24 hours colony was last running"."""
    def setUp(self):
        super().setUp()
        from colony import recovery
        self.recovery = recovery
        recovery._looked.clear()
        self.old = Path(self.tmp.name) / "ferns"
        self.old.mkdir()
        board.track(self.old)
        for n in board.open_notes(self.old):          # whatever tracking left: nothing waits to be handed over
            board.append(self.old, "notes.jsonl", {"type": "delivered", "of": n["id"], "at": board.now()})
        talk = Path(self.tmp.name) / "conv-ferns.jsonl"
        talk.write_text(json.dumps({"type": "user", "message": {"content": "hi"}}) + "\n")
        console.remember(self.old, "conv-2", str(talk))
        self.oldname = console.session_name(self.old)

    def ran_before(self, ran, boot="b1"):
        """colony's record as it last ran: both consoles running, stamped `ran`."""
        board.save_json(board.home() / "boot.json", {"boot": boot, "running": [str(self.root), str(self.old)],
                                                     "back": [], "at": ran})

    def start(self, now, boot, turns, stack):
        """The first look of a watcher just started: `turns` says when each last took a turn."""
        stack.enter_context(patch.object(self.recovery, "_boot", return_value=boot))
        stack.enter_context(patch.object(console, "room", return_value=True))
        stack.enter_context(patch.object(hibernate, "last_turn", side_effect=lambda root, name: turns[Path(root)]))
        return self.recovery.rebooted(now)

    def assert_cold_asleep(self, root, conversation):
        row = hibernate.asleep(root)
        self.assertTrue(row, f"{root.name} starts asleep")
        self.assertTrue(row["cold"])
        self.assertEqual(row["conversation"], conversation, "recorded with the conversation it resumes")
        self.assertFalse(console.running(console.session_name(root)), "never started")

    def test_after_a_restart_the_recent_one_comes_back_and_the_older_one_sleeps(self):
        now = time.time()
        self.ran_before(now - 600)
        console.stop(self.root)                                   # the machine went down: every console with it
        with ExitStack() as stack:
            did = self.start(now, "b2", {self.root: now - 600 - 3600, self.old: now - 600 - 2 * 86400}, stack)
        self.assertIn("brought back plants", did)
        self.assertTrue(console.running(self.name), "active in the day before colony last ran: back running")
        self.assertIsNone(hibernate.asleep(self.root))
        self.assert_cold_asleep(self.old, "conv-2")
        rec = json.loads((board.home() / "boot.json").read_text())
        self.assertNotIn(str(self.old), rec["back"] + rec["running"])
        snap = console.snapshot(self.old)                          # the board shows it asleep
        self.assertEqual(snap["state"], "off")
        self.assertTrue(snap["asleep"])
        self.assertIn("Asleep since colony started", snap["lines"][0])
        self.assertIn("next message wakes it", snap["lines"][0])

    def test_after_a_week_off_one_active_an_hour_before_the_stop_comes_back(self):
        now = time.time()
        ran = now - 7 * 86400
        self.ran_before(ran)
        console.stop(self.root)
        with ExitStack() as stack:
            self.start(now, "b2", {self.root: ran - 3600, self.old: ran - 2 * 86400}, stack)
        self.assertTrue(console.running(self.name), "measured from when colony stopped, not from now")
        self.assert_cold_asleep(self.old, "conv-2")

    def test_a_wake_set_keeps_it_awake(self):
        now = time.time()
        self.ran_before(now - 600)
        console.stop(self.root)
        wakes.make(self.old, "check the build", within="2h")
        with ExitStack() as stack:
            self.start(now, "b2", {self.root: now - 3 * 86400, self.old: now - 3 * 86400}, stack)
            self.assertIsNone(hibernate.asleep(self.old), "a wake of its own: it comes back")
            self.assertTrue(hibernate.asleep(self.root), "the other, idle and with nothing set, sleeps")
            self.recovery.rebooted(now + self.recovery.EVERY_BACK + 1)
        self.assertTrue(console.running(self.oldname))

    def test_a_start_after_colony_stop_is_cold_too(self):
        now = time.time()
        self.ran_before(now - 120)
        console.stop(self.root)                                   # `colony stop`, the machine still up
        with ExitStack() as stack:
            self.start(now, "b1", {self.root: now - 3600, self.old: now - 2 * 86400}, stack)
        self.assertTrue(console.running(self.name))
        self.assert_cold_asleep(self.old, "conv-2")

    def test_the_first_word_to_a_cold_asleep_project_wakes_it_into_its_own_conversation(self):
        now = time.time()
        self.ran_before(now - 600)
        console.stop(self.root)
        with ExitStack() as stack:
            self.start(now, "b2", {self.root: now - 3600, self.old: now - 2 * 86400}, stack)
        self.assert_cold_asleep(self.old, "conv-2")
        prov = providers.of(self.old)
        got = {}

        def command(label, s, resume=None, root=None):
            got["resume"] = resume
            return "sleep 60"
        with patch.object(console, "COMMAND", None), patch.object(type(prov), "command", side_effect=command):
            console.command(self.old.name, self.old)
        self.assertEqual(got["resume"], "conv-2", "it resumes its own conversation")
        with patch.object(console, "ready", return_value=None):
            console.type_into(self.oldname, "[colony] You have a note.")
        self.assertTrue(console.running(self.oldname), "started by the word for it")
        self.assertIsNone(hibernate.asleep(self.old), "awake again")

    def test_a_warm_restart_is_unaffected(self):
        now = time.time()
        self.ran_before(now - 30)
        console.ensure(self.old)                                  # `colony restart`: the consoles kept running
        with ExitStack() as stack:
            self.assertIsNone(self.start(now, "b1", {self.root: now - 9 * 86400, self.old: now - 9 * 86400}, stack))
        self.assertEqual(hibernate.rows(), {}, "nothing is put to sleep")
        self.assertTrue(console.running(self.name))
        self.assertTrue(console.running(self.oldname))
        console.stop(self.old)                                    # one ended on its own meanwhile: still warm
        self.recovery._looked.clear()
        with ExitStack() as stack:
            self.start(now, "b1", {self.root: now - 9 * 86400, self.old: now - 9 * 86400}, stack)
        self.assertEqual(hibernate.rows(), {})
        self.assertFalse(console.running(self.oldname), "and nothing is started")


class HibernateAnyMessageWakesTest(HibernateBase):
    """The person, 2026-11-01: "Sending any message in colony should wake". A project the person paused stays as is."""
    def told(self):
        """`colony tell` from another project's agent: a note signed as it, the nudge typed as it lands."""
        from colony import cli
        typed = []
        real = console.type_into

        def type_into(name, text, *a, **k):
            typed.append(text)
            return real(name, text, *a, **k)
        with patch.object(console, "type_into", side_effect=type_into), patch.object(console, "ready", return_value=None), \
                patch.object(cli, "_teller", return_value="bees"), redirect_stdout(io.StringIO()):
            self.assertEqual(cli.main(["tell", self.root.name, "Try the blue pots"]), 0)
        return typed

    def test_a_note_told_wakes_a_sleeping_project_and_is_delivered(self):
        self.sleep_now()
        typed = self.told()
        self.assertTrue(any("You have a note from bees" in t for t in typed), "told, as for a note")
        self.assertTrue(console.running(self.name), "started again")
        self.assertIsNone(hibernate.asleep(self.root))
        self.assertTrue(any(n["author"] == "agent" and "blue pots" in n["text"] for n in board.open_notes(self.root)))

    def test_a_note_leaves_a_project_the_person_paused(self):
        self.sleep_now()
        board.pause_project(self.root)
        board.tell_projects("Try the blue pots", [str(self.root)])        # their own words, from the board's box
        monitor.Watcher().mail()
        self.assertFalse(console.running(self.name))
        self.assertTrue(hibernate.asleep(self.root))

    def test_every_path_that_sends_a_project_a_message_wakes_it(self):
        from colony import cli, mail
        reg = board.registry()
        reg["settings"]["messaging"] = True
        board.save_registry(reg)

        def tell(source):
            with patch.object(cli, "_teller", return_value=source), redirect_stdout(io.StringIO()):
                self.assertEqual(cli.main(["tell", self.root.name, "Look at the pots"]), 0)

        def watched(send):
            def go():
                send()
                monitor.Watcher().mail()
            return go

        paths = {
            "the Tell projects box": watched(lambda: board.tell_projects("Water the pots", [str(self.root)])),
            "colony tell, from another project": lambda: tell("bees"),
            "colony tell, from a timer": lambda: tell(board.OUTSIDE),
            "colony send (mail)": watched(lambda: mail.send(mail.address(self.root), "hello from next door")),
            "a note from a project page": watched(lambda: board.add_note(self.root, {"page": "pots.html"},
                                                                         "From your page", author="page")),
            "a note from the person": watched(lambda: board.add_note(self.root, None, "Water", author="person")),
            "the cleanup check's note (quiet)": watched(lambda: board.add_note(
                self.root, None, "Cleanup check: x", author="colony", quiet=True, kind="cleanup")),
        }
        for path, send in paths.items():
            with self.subTest(path):
                self.sleep_now()
                send()
                self.assertTrue(console.running(self.name), f"{path}: started again")
                self.assertIsNone(hibernate.asleep(self.root), f"{path}: awake")
                for n in board.open_notes(self.root):
                    board.append(self.root, "notes.jsonl", {"type": "delivered", "of": n["id"], "at": board.now()})
                mail.delivered(self.root, [m for m in mail.inbox(self.root) if not m["delivered_at"]])

    def test_a_quiet_note_woken_for_is_then_told(self):
        self.sleep_now()
        note = board.add_note(self.root, None, "Cleanup check: x", author="colony", quiet=True, kind="cleanup")
        watcher = monitor.Watcher()
        watcher.mail()
        self.assertTrue(console.running(self.name))
        typed = []
        with ExitStack() as stack:
            self.quiet(stack)
            stack.enter_context(patch.object(console, "age", return_value=3600))
            stack.enter_context(patch.object(console, "type_into",
                                             side_effect=lambda name, text, *a, **k: typed.append(text) or True))
            watcher.mail()
        self.assertEqual(typed, ["[colony] You have an update from Colony."])
        self.assertIn(note["id"], watcher.nudged)


class RelayTest(HoursBase):
    """R174: colony's relay before an app a project serves, and the bar it adds to the person's pages alone. The app is
    a stand-in; so is the person's login, which Tailscale Serve would name."""
    server = DailyPageTest.server
    get = ReadAloudTest.get
    ME = "me@example.com"
    PAGE = (b"<!doctype html><html><head><meta name='viewport' content='width=device-width,initial-scale=1'><title>Jobs</title>"
            b"</head><body><main><h1 class='title'>The jobs</h1>"
            b"<p>Two waiting.</p><button id='save'>Save</button></main></body></html>")

    def app(self):
        """The app: a page, one in chunks, one compressed whatever it is asked, some data, a page with a strict policy,
        and a socket that upgrades and echoes. What each request asked for is kept."""
        test, seen = self, []
        import gzip

        class App(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def do_GET(self):
                seen.append((self.path, self.headers.get("Accept-Encoding"), self.headers.get("Connection")))
                if self.path == "/ws":
                    self.send_response(101)
                    self.send_header("Upgrade", "websocket")
                    self.send_header("Connection", "Upgrade")
                    self.end_headers()
                    self.wfile.write(b"echo:" + self.rfile.readline())
                    self.wfile.flush()
                    self.close_connection = True
                    return
                kinds = {"/": ("text/html; charset=utf-8", test.PAGE, {}),
                         "/strict": ("text/html", test.PAGE, {"Content-Security-Policy": "default-src 'none'; script-src 'nonce-abc' 'strict-dynamic'"}),
                         "/gz": ("text/html", gzip.compress(test.PAGE), {"Content-Encoding": "gzip"}),
                         "/data.json": ("application/json", b'{"jobs": 2}', {})}
                if self.path == "/chunked":
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html")
                    self.send_header("Transfer-Encoding", "chunked")
                    self.end_headers()
                    for part in (test.PAGE[:20], test.PAGE[20:70], test.PAGE[70:]):
                        self.wfile.write(b"%x\r\n%s\r\n" % (len(part), part))
                    self.wfile.write(b"0\r\n\r\n")
                    return
                if self.path not in kinds:
                    self.send_response(404)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                kind, data, more = kinds[self.path]
                self.send_response(200)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(data)))
                for k, v in more.items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(data)
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), App)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        return httpd.server_address[1], seen

    def relay(self, app_port, board_port, origin="https://colony.tail1.ts.net"):
        """The relay before the app, on a loop of its own: its port."""
        import asyncio
        from colony import relay
        loop, ready = asyncio.new_event_loop(), threading.Event()
        r, got = relay.Relay(self.ME, board_port, origin), {}

        async def start():
            srv = await asyncio.start_server(lambda a, b: r.handle(a, b, relay.Route(app_port, "n=plants")), "127.0.0.1", 0)
            got["port"] = srv.sockets[0].getsockname()[1]
            ready.set()
        threading.Thread(target=lambda: (loop.run_until_complete(start()), loop.run_forever()), daemon=True).start()
        ready.wait(5)

        def end():
            loop.call_soon_threadsafe(loop.stop)
            time.sleep(0.1)
            loop.close()
        self.addCleanup(end)
        return got["port"]

    def fetch(self, port, path, who=None, accept="text/html,*/*", encoding="gzip, br"):
        """A request through the relay as Tailscale Serve would send it: the status line, headers and body as bytes."""
        head = f"GET {path} HTTP/1.1\r\nHost: colony.tail1.ts.net:8443\r\nAccept: {accept}\r\nAccept-Encoding: {encoding}\r\n"
        head += (f"Tailscale-User-Login: {who}\r\n" if who else "") + "Connection: keep-alive\r\n\r\n"
        with socket.create_connection(("127.0.0.1", port), timeout=10) as s:
            s.sendall(head.encode())
            data = b""
            while chunk := s.recv(65536):
                data += chunk
        top, _, rest = data.partition(b"\r\n\r\n")
        lines = top.decode("latin-1").split("\r\n")
        return lines[0], {k.strip().lower(): v.strip() for k, _, v in (x.partition(":") for x in lines[1:])}, rest

    def test_the_person_alone_gets_the_bar_and_everything_else_passes_as_it_was(self):
        from colony import relay, tailscale
        app, seen = self.app()
        with patch.object(tailscale, "url", side_effect=lambda https: "https://colony.tail1.ts.net/" if https == 443 else ""):
            port = self.relay(app, self.server())
            first, head, page = self.fetch(port, "/", who=self.ME)
            self.assertTrue(first.endswith("200 OK"), first)
            tag = re.search(rb'<script src="/__colony/bar.js" defer nonce="([^"]+)"></script>', page)
            self.assertTrue(tag, page)
            self.assertTrue(page.startswith(b"<!doctype html><html><head>" + tag.group(0) + b"<meta "), "right after <head>")
            self.assertEqual(page.replace(tag.group(0), b""), self.PAGE, "and the page otherwise as it was")
            self.assertNotIn("content-length", head, "its length changed: the page ends with the connection")
            self.assertEqual((head["cache-control"], head["vary"]), ("private", "Tailscale-User-Login"),
                             "never kept by a cache for anyone else")
            self.assertEqual(seen[-1], ("/", "identity", "close"), "the app asked for its page plain, one request a connection")
            for who in ("other@example.com", None):              # a person a device is shared with; a public visitor
                first, head, page = self.fetch(port, "/", who=who)
                self.assertEqual(page, self.PAGE, f"{who}: the page untouched")
                self.assertEqual(head["content-length"], str(len(self.PAGE)))
                self.assertEqual(seen[-1][1], "gzip, br", "and the app asked as the visitor asked")
            self.assertEqual(self.fetch(port, "/data.json", who=self.ME, accept="application/json")[2], b'{"jobs": 2}', "data untouched")
            with socket.create_connection(("127.0.0.1", port), timeout=10) as s:   # a piece of a page, fetched by the page
                s.sendall(b"GET / HTTP/1.1\r\nHost: x\r\nAccept: text/html\r\nSec-Fetch-Dest: empty\r\n"
                          b"Tailscale-User-Login: " + self.ME.encode() + b"\r\n\r\n")
                got = b""
                while chunk := s.recv(65536):
                    got += chunk
            self.assertNotIn(b"__colony", got, "only a page load gets the bar, never a piece a page fetches")
            import gzip
            self.assertEqual(gzip.decompress(self.fetch(port, "/gz", who=self.ME)[2]), self.PAGE,
                             "a page compressed anyway is passed on as it came, not broken")
            _, _, page = self.fetch(port, "/chunked", who=self.ME)
            self.assertIn(b'<script src="/__colony/bar.js"', page, "a page in chunks gets it too")
            self.assertTrue(page.endswith(b"</html>"), "unwrapped from its chunks: " + page[-40:].decode())
            _, head, page = self.fetch(port, "/strict", who=self.ME)
            nonce = re.search(rb'nonce="([^"]+)"', page).group(1).decode()
            self.assertEqual(head["content-security-policy"],
                             f"default-src 'none'; script-src 'nonce-abc' 'strict-dynamic' 'nonce-{nonce}'; connect-src 'self'; "
                             "media-src 'self'; frame-src https://colony.tail1.ts.net",
                             "a strict policy lets the bar's own script, sound and box in, and nothing more")
            # the bar's script and sound, from the board, for the person alone
            first, head, js = self.fetch(port, "/__colony/bar.js", who=self.ME, accept="*/*")
            self.assertIn(b'BOARD = "https://colony.tail1.ts.net"', js, "an app's box is the board's own")
            self.assertIn(b"const READ = true, POINT = true", js)
            self.assertIn("404", self.fetch(port, "/__colony/bar.js", who="other@example.com")[0], "no one else gets it")
            self.assertIn("404", self.fetch(port, "/__colony/notes", who=self.ME)[0], "nor any of the board but the bar's own")
            # a live connection (a dev server's reload socket) passes through both ways
            with socket.create_connection(("127.0.0.1", port), timeout=10) as s:
                s.sendall(b"GET /ws HTTP/1.1\r\nHost: x\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                          b"Tailscale-User-Login: " + self.ME.encode() + b"\r\n\r\n")
                got = b""
                while b"\r\n\r\n" not in got:
                    got += s.recv(4096)
                self.assertIn(b"101", got.split(b"\r\n")[0])
                s.sendall(b"hello\n")
                echo = got.partition(b"\r\n\r\n")[2]
                while not echo.endswith(b"\n"):
                    echo += s.recv(4096)
                self.assertEqual(echo, b"echo:hello\n")
        self.assertEqual(relay.place(b"<p>a fragment</p>", b"<s>", True), b"<s><p>a fragment</p>", "no page tags: first")
        self.assertIsNone(relay.place(b"<!doctype html><html>", b"<s>", False), "more of the page could still say")
        self.assertEqual(relay.widen("script-src 'self' 'unsafe-inline'", "n", "https://b"), "script-src 'self' 'unsafe-inline'",
                         "'self' already lets it in; a nonce added would turn the page's own inline scripts off")
        self.assertEqual(relay.widen("default-src 'self'", "n", "https://b"),
                         "default-src 'self'; script-src 'self'; connect-src 'self'; media-src 'self'; frame-src 'self' https://b",
                         "a fallback is given a directive of its own, so widening it widens nothing else")

    def test_the_board_sends_each_served_address_through_the_relay_while_it_runs_and_straight_otherwise(self):
        from colony import relay, serving, tailscale
        now = {}
        with patch.object(tailscale, "status", return_value={"installed": True, "running": True, "name": "colony.tail1.ts.net", "ip": ""}), \
                patch.object(tailscale, "certs", return_value=True), patch.object(tailscale, "served", side_effect=lambda: dict(now)), \
                patch.object(tailscale, "serve", side_effect=lambda https, local: now.update({https: local})), \
                patch.object(serving, "_taken", return_value=False):
            with patch.object(relay, "ensure", return_value=None):
                serving.add(self.root, 8766)
            self.assertEqual(now[8443], 8766)
            with patch.object(relay, "ensure", return_value={"ports": [8443 + relay.OFFSET]}) as up:
                serving.restore(8791)
            up.assert_called_once()
            self.assertEqual(now[8443], 18443, "through the relay")
            with patch.object(relay, "ensure", return_value=None):
                serving.restore(8791)
            self.assertEqual(now[8443], 8766, "the relay not running: straight to the app")
            board.set_setting("dev_bar", "off")
            with patch.object(relay, "ensure") as up, patch.object(relay, "stop", return_value=None) as down:
                serving.restore(8791)
            up.assert_not_called()
            down.assert_called_once()
            self.assertEqual(now[8443], 8766, "Point and say off: no relay, the apps straight")

    def test_a_project_switched_off_has_its_apps_reached_straight_and_no_aim_on_its_pages(self):
        """The person, Nov 19: Point and say a choice for each project, on unless they turn it off."""
        from colony import relay, serving, tailscale
        other = self.root.parent / "ferns"
        other.mkdir()
        board.track(other)
        now = {}
        with patch.object(tailscale, "status", return_value={"installed": True, "running": True, "name": "colony.tail1.ts.net", "ip": ""}), \
                patch.object(tailscale, "certs", return_value=True), patch.object(tailscale, "served", side_effect=lambda: dict(now)), \
                patch.object(tailscale, "serve", side_effect=lambda https, local: now.update({https: local})), \
                patch.object(serving, "_taken", return_value=False):
            with patch.object(relay, "ensure", return_value=None):
                serving.add(self.root, 8766)
                serving.add(other, 8767)
            self.assertEqual((now[8443], now[8444]), (8766, 8767))
            self.assertTrue(board.bar_on(self.root) and board.bar_on(other), "on unless turned off")
            board.project_settings(other, {"dev_bar": "off"})
            self.assertFalse(board.bar_on(other))
            self.assertTrue(board.bar_on(self.root), "one project's switch is its own")
            near = {"ports": [8443 + relay.OFFSET, 8444 + relay.OFFSET]}
            with patch.object(relay, "ensure", return_value=near):
                serving.restore(8791)
            self.assertEqual((now[8443], now[8444]), (18443, 8767), "the one switched off: its app straight")
            board.project_settings(self.root, {"dev_bar": "off"})
            with patch.object(relay, "ensure") as up, patch.object(relay, "stop", return_value=None) as down:
                serving.restore(8791)
            up.assert_not_called()
            down.assert_called_once()
            self.assertEqual((now[8443], now[8444]), (8766, 8767), "none on: no relay at all")
            board.project_settings(other, {"dev_bar": "on"})
            self.assertNotIn("dev_bar", board.project_settings(other)[1], "on is as colony starts it: nothing kept")
            with patch.object(relay, "ensure", return_value=near):
                serving.restore(8791)
            self.assertEqual((now[8443], now[8444]), (8766, 18444))
        port = self.server()
        self.assertIn("const READ = true, POINT = false", self.get(port, "/read-aloud.js?n=plants")[2])
        self.assertIn("POINT = true", self.get(port, "/read-aloud.js?n=ferns")[2])
        with self.assertRaises(urllib.error.HTTPError) as no:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/point?n=plants")
        self.assertEqual(no.exception.code, 404, "no box for a project switched off")
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/project/settings?p=0") as r:
            panel = r.read().decode()
        self.assertIn("<input type='checkbox' name='dev_bar' value='on'><input type='hidden' name='dev_bar' value='off'> Point and say", panel)

    def test_the_box_is_the_boards_own_framed_by_the_projects_apps_and_its_note_is_the_persons(self):
        from colony import serving
        port = self.server()
        with patch.object(serving, "served", return_value=[("https://colony.tail1.ts.net:8443/", 8766)]):
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/point?n=plants") as r:
                self.assertEqual(r.headers["Content-Security-Policy"], "frame-ancestors https://colony.tail1.ts.net:8443")
                self.assertIn("What to change", r.read().decode())
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/?p=0") as r:
            self.assertEqual(r.headers["Content-Security-Policy"], "frame-ancestors 'self'", "board pages: framed by the board alone")
        what = {"page": "https://colony.tail1.ts.net:8443/jobs", "selector": "main > h1.title", "role": "h1", "name": "",
                "text": "The jobs", "under": "", "html": "<h1 class='title'>The jobs</h1>", "box": [16, 40, 358, 36], "screen": [390, 844]}
        form = urllib.parse.urlencode({"n": "plants", "words": "make it blue", "what": json.dumps(what),
                                       "from": "https://colony.tail1.ts.net:8443"}).encode()
        with self.assertRaises(urllib.error.HTTPError) as no:
            urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:{port}/point/send", data=form,
                                                          headers={"Origin": "https://colony.tail1.ts.net:8443"}))
        self.assertEqual(no.exception.code, 403, "posted by the app's own page: refused")
        post = lambda form: urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:{port}/point/send", data=form,
                                                                          headers={"Origin": f"http://127.0.0.1:{port}"}))
        typed = []
        with patch.object(board.console, "ensure", side_effect=lambda root, **kw: Path(root).name), \
                patch.object(board.console, "paste_into", side_effect=lambda n, m, **kw: typed.append((n, m)) or True):
            with post(form) as r:
                self.assertEqual(r.status, 204)
            [(where, said)] = typed
            self.assertEqual(where, "plants", "into the page's own project's console: its Chat, as the person's message")
            self.assertTrue(said.startswith("make it blue\n\n⌖ Pointed at on https://colony.tail1.ts.net:8443/jobs, as the page "
                                            "described it (a guide to finding it, not my words): The jobs\n- selector: main > h1.title"), said)
            self.assertEqual([n for n in board.notes(self.root) if "make it blue" in n["text"]], [], "a message, not a note")
            from colony import chat, context
            with patch.object(context, "session", return_value={"provider": "claude", "path": str(self.root / "t.jsonl")}), \
                    patch.object(chat, "events", return_value=[("you", said, "2026-11-19T21:00:00Z")]):
                feed = board.chat_feed("0", self.root)
            self.assertIn("<div class='msg you'>make it blue<details class='pointed'><summary>⌖ What you pointed at</summary>⌖ Pointed at on", feed,
                          "in Chat: their words, what they pointed at folded under them")
            other = self.root.parent / "ferns"
            other.mkdir(exist_ok=True)
            board.track(other)
            with post(urllib.parse.urlencode({"n": "plants", "to": "ferns", "words": "and the ferns too", "what": json.dumps(what)}).encode()) as r:
                self.assertEqual(r.status, 204)
            self.assertEqual(typed[-1][0], "ferns", "to the project chosen in the box")
            with self.assertRaises(urllib.error.HTTPError) as no:
                post(urllib.parse.urlencode({"n": "plants", "to": "nowhere", "words": "x", "what": "{}"}).encode())
            self.assertEqual(no.exception.code, 404)
        with patch.object(board.console, "ensure", return_value="s"), patch.object(board.console, "paste_into", return_value=False):
            with post(form) as r:
                self.assertEqual(r.status, 202, "its console couldn't take it: kept as a note")
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/point?n=plants") as r:
            page = r.read().decode()
        self.assertIn("<option value='plants' selected>plants</option>", page, "the page's own project first chosen")
        self.assertIn("<option value='ferns'>ferns</option>", page)
        note = [n for n in board.notes(self.root) if "make it blue" in n["text"]][-1]
        self.assertEqual(note["author"], "person")
        self.assertTrue(note["text"].startswith("The person pointed at a thing on https://colony.tail1.ts.net:8443/jobs and wrote:\nmake it blue"))
        self.assertIn("- selector: main > h1.title", note["text"])
        self.assertIn("- at 16, 40, 358, 36 (left, top, width, height) on a 390×844 screen", note["text"])

    @unittest.skipUnless(os.environ.get('COLONY_BROWSER_TEST') == '1', 'isolated Chrome/Playwright mounts are needed')
    def test_on_a_phone_a_tap_on_aim_then_on_a_thing_and_a_few_words_reach_the_agent_with_it(self):
        from colony import serving, tailscale
        app, _ = self.app()
        board_port = self.server()
        (self.root / "notes").mkdir(exist_ok=True)
        (self.root / "notes" / "story.html").write_text(self.PAGE.decode())
        with patch.object(tailscale, "url", side_effect=lambda https: f"http://127.0.0.1:{board_port}/"):
            port = self.relay(app, board_port, origin=f"http://127.0.0.1:{board_port}")
            with patch.object(serving, "served", return_value=[(f"http://127.0.0.1:{port}/", app)]):
                script = r"""
const {chromium} = require('/opt/colony-test-playwright');
(async () => {
  const browser = await chromium.launch({executablePath: '/opt/colony-test-chrome/chrome', headless: true, args: ['--no-sandbox', '--disable-dev-shm-usage']});
  const [app, board, me] = process.argv.slice(1);
  const assert = (ok, why) => { if (!ok) throw new Error(why); };
  const page = await (await browser.newContext({viewport: {width: 390, height: 844}, isMobile: true, hasTouch: true,
                                                extraHTTPHeaders: {'Tailscale-User-Login': me}})).newPage();
  let clicked = 0;
  await page.goto(app + '/');
  await page.evaluate(() => document.querySelector('#save').addEventListener('click', () => { window.saved = (window.saved || 0) + 1; }));
  const aim = page.locator('button.aim');
  await page.locator('button[aria-label^="Bring the bar back"]').tap({timeout: 5000});      // it starts tucked
  await aim.waitFor({timeout: 5000});
  const box = await aim.boundingBox();
  assert(box.x + box.width <= 390 && box.width >= 44, 'the aim sits on the screen, thumb-sized: ' + JSON.stringify(box));
  await aim.tap();
  assert(await page.locator('.hint').isVisible(), 'it says what to do');
  await page.locator('#save').tap();
  assert(!(await page.evaluate(() => window.saved)), "the app's own button is held while pointing");
  const frame = page.frameLocator('.box iframe');
  await frame.locator('textarea').waitFor({timeout: 5000});
  await frame.locator('.what').filter({hasText: 'Save'}).waitFor({timeout: 5000});
  await frame.locator('textarea').fill('make it blue');
  assert(await frame.locator('select[name=to]').inputValue() === 'plants', 'to the page\'s own project, unless another is chosen');
  await frame.locator('button.send').tap();
  await page.locator('.box.open').waitFor({state: 'detached', timeout: 5000})
    .catch(() => { throw new Error('sent: the box closes'); });
  await page.locator('#save').tap();
  assert(await page.evaluate(() => window.saved) === 1, 'and the app is the app again');
  // a page file: its box is in the page, and what is sent goes by the page's own address
  const file = await (await browser.newContext({viewport: {width: 390, height: 844}, isMobile: true, hasTouch: true})).newPage();
  await file.goto(board + '/open?n=plants&f=notes/story.html');
  await file.locator('button[aria-label^="Bring the bar back"]').tap();
  await file.locator('button.aim').tap();
  await file.locator('h1.title').tap();
  await file.locator('.box textarea').fill('bigger');
  await file.locator('.box button.send').tap();
  await file.locator('.box.open').waitFor({state: 'detached', timeout: 5000})
    .catch(() => { throw new Error('sent from the page file: its box closes'); });
  await browser.close();
})().catch(e => { console.error(e); process.exit(1); });
"""
                typed = []
                with patch.object(board.console, "ensure", side_effect=lambda root, **kw: Path(root).name), \
                        patch.object(board.console, "paste_into", side_effect=lambda n, m, **kw: typed.append((n, m)) or True):
                    result = subprocess.run(['node', '-e', script, f'http://127.0.0.1:{port}', f'http://127.0.0.1:{board_port}', self.ME],
                                            capture_output=True, text=True, timeout=120)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        texts = [n["text"] for n in board.notes(self.root)]
        mine = [m for n, m in typed if "make it blue" in m]
        self.assertTrue(mine and mine[-1].startswith(f"make it blue\n\n⌖ Pointed at on http://127.0.0.1:{port}/,"), typed)
        self.assertEqual([n for n, m in typed if "make it blue" in m], ["plants"], "into its Chat, as the person's message")
        self.assertIn("#save", mine[-1])
        page_note = [t for t in texts if "bigger" in t]
        self.assertTrue(page_note and page_note[-1].startswith("From your page notes/story.html"), texts)
        self.assertIn("h1.title", page_note[-1])


class ThumbTest(HoursBase):
    """R175: the phone's thumb button on the board, its Apps sheet of every project's live addresses, and ⌖ on the
    board's own pages, whose note goes to colony's agent."""
    server = DailyPageTest.server
    get = ReadAloudTest.get

    def served(self, other):
        """Two projects serving three addresses on this machine's tailnet name, and one serving none."""
        from colony import serving
        rows = {"plants": [("https://colony.tail1.ts.net:8443/", 8766), ("https://colony.tail1.ts.net:8444/", 8767)],
                "ferns": [("https://colony.tail1.ts.net:8445/", 8768)]}
        return patch.object(serving, "served", side_effect=lambda root: rows.get(Path(root).name, []))

    def ferns(self):
        other = self.root.parent / "ferns"
        other.mkdir()
        board.track(other)
        board.project_settings(other, {"color": "plum"})
        (self.root.parent / "moss").mkdir()
        board.track(self.root.parent / "moss")
        return other

    def test_the_apps_sheet_lists_every_served_address_of_every_project_through_the_opener_and_nothing_else(self):
        from colony import serving
        self.ferns()
        with self.served(None), patch.object(serving, "_name", "colony.tail1.ts.net"):
            got = board.apps_sheet(board.registry())
        links = re.findall(r"<a class='app' href='([^']+)' target='_blank' rel='noopener'", got)
        self.assertEqual(len(links), 3, got)
        for port in (8443, 8444, 8445):
            self.assertEqual(sum(f"u=https%3A%2F%2Fcolony.tail1.ts.net%3A{port}%2F" in x for x in links), 1, links)
        self.assertTrue(all(x.startswith("/open?n=") for x in links), "each through the opener")
        self.assertEqual([re.search(r"n=(\w+)", html.unescape(x)).group(1) for x in links], ["plants", "plants", "ferns"])
        self.assertNotIn("moss", got, "a project that serves nothing has no tile")
        self.assertEqual(got.count("class='appport'"), 2, "a port named only where a project serves several")
        self.assertIn("--tc:#", got)
        with patch.object(serving, "served", return_value=[]):
            self.assertIn("No project serves an app yet", board.apps_sheet(board.registry()))

    def test_an_app_has_the_name_its_project_gave_and_the_person_may_rename_it_for_their_eyes(self):
        from colony import serving
        serving._save({str(self.root.resolve()): [{"port": 8766, "https": 8443, "name": "Studio"}, {"port": 8767, "https": 8444}]})
        sheet = lambda: board.apps_sheet(board.registry())
        def post(at, path, **form):
            try:
                with urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:{at}{path}",
                                                                   data=urllib.parse.urlencode(form).encode())) as r:
                    return r.status, r.read().decode()
            except urllib.error.HTTPError as err:
                return err.code, err.read().decode()
        self.post = post
        with patch.object(serving.tailscale, "url", side_effect=lambda h: f"https://colony.tail1.ts.net:{h}/"):
            got = sheet()
            self.assertIn(">S</span><span class='appname'>Studio</span><span class='appport'>plants</span>", got,
                          "named by its project, and whose it is under it")
            self.assertIn("<span class='appname'>plants</span><span class='appport'>:8444</span>", got, "unnamed: as before")
            port = self.server()
            self.assertEqual(self.post(port, "/apps/name", p="0", port="8766", name="  My   shop ")[0], 204)
            got = sheet()
            self.assertIn(">M</span><span class='appname'>My shop</span><span class='appport'>plants</span>", got, "theirs wins")
            self.assertIn("data-own='Studio' data-theirs='My shop'", got, "Rename shows the project's under theirs")
            with patch.object(serving, "ready", return_value=None), patch.object(serving.tailscale, "served", return_value={}), \
                    patch.object(serving.tailscale, "serve", return_value=""):
                serving.add(self.root, 8766, name="Studio 2")              # served again, renamed by its project
                serving.add(self.root, 8767)
            self.assertEqual(serving.names(self.root), {8766: ("Studio 2", "My shop"), 8767: ("", "")},
                             "the person's name outlasts the project's serving it again")
            self.assertEqual(self.post(port, "/apps/name", p="0", port="8766", name="")[0], 204)
            self.assertIn("<span class='appname'>Studio 2</span>", sheet(), "emptied: the project's again")
            self.assertEqual(self.post(port, "/apps/name", p="0", port="9999", name="x")[0], 404)
            self.assertEqual(self.post(port, "/apps/name", p="7", port="8766", name="x")[0], 404)
        js = self.get(self.server(), "/inbox")[2]
        self.assertIn("class='thumbname quiet' hidden>Rename</button>", js)
        self.assertIn("fetch('/apps/name'", js)

    def test_every_page_carries_the_button_with_aim_only_where_colony_is_a_project_here(self):
        port = self.server()
        page = self.get(port, "/inbox")[2]
        self.assertIn("const AIM = \"\";", page, "colony not a project here: Apps alone")
        with patch.object(board, "colony_project", return_value=self.root):
            page = self.get(port, "/?p=0")[2]
            self.assertIn('const AIM = "/read-aloud.js?n=plants&home=1";', page)
            board.project_settings(self.root, {"dev_bar": "off"})
            self.assertIn("const AIM = \"\";", self.get(port, "/?p=0")[2], "its Point and say off: no ⌖")
            board.project_settings(self.root, {"dev_bar": "on"})
            board.set_setting("dev_mode", "off")
            self.assertIn("const AIM = \"\";", self.get(port, "/?p=0")[2], "dev mode off: pointing at the board is a developer's")
            board.set_setting("dev_mode", "on")
            self.assertIn('const AIM = "/read-aloud.js?n=plants&home=1";', self.get(port, "/?p=0")[2])
            board.project_settings(self.root, {"dev_bar": "off"})
        self.assertIn("are off", self.get(port, "/read-aloud.js?n=plants&home=1")[2], "the project's switch off: nothing")
        board.project_settings(self.root, {"dev_bar": "on"})
        js = self.get(port, "/read-aloud.js?n=plants&home=1")[2]
        self.assertIn("const HOME = true;", js)
        self.assertIn("const READ = false, POINT = true", js, "no reading on the board's own pages: its player reads there")
        self.assertIn("const HOME = false;", self.get(port, "/read-aloud.js?n=plants")[2])
        status, kind, body = self.get(port, "/apps")
        self.assertEqual((status, kind), (200, "text/html; charset=utf-8"))

    @unittest.skipUnless(os.environ.get('COLONY_BROWSER_TEST') == '1', 'isolated Chrome/Playwright mounts are needed')
    def test_on_a_phone_the_button_keeps_clear_fans_out_opens_the_apps_tucks_and_points_at_the_board(self):
        from colony import serving
        self.ferns()
        board.append(self.root, "gates.jsonl", {"type": "gate", "id": "g1", "at": board.now(), "question": "Keep the old export?"})
        port = self.server()
        script = r"""
const {chromium} = require('/opt/colony-test-playwright');
(async () => {
  const browser = await chromium.launch({executablePath: '/opt/colony-test-chrome/chrome', headless: true, args: ['--no-sandbox', '--disable-dev-shm-usage']});
  const [base, shots] = process.argv.slice(1);
  const assert = (ok, why) => { if (!ok) throw new Error(why); };
  const page = await (await browser.newContext({viewport: {width: 390, height: 844}, isMobile: true, hasTouch: true})).newPage();
  const apart = (a, b) => !a || !b || a.x + a.width <= b.x || b.x + b.width <= a.x || a.y + a.height <= b.y || b.y + b.height <= a.y;
  const thumb = page.locator('#thumb .thumbbtn');
  for (const path of ['/inbox', '/?p=0', '/?p=0&view=chat']) {
    await page.goto(base + path);
    await thumb.waitFor({timeout: 5000});
    await page.waitForTimeout(300);
    const me = await thumb.boundingBox();
    assert(me.width >= 44 && me.x >= 0 && me.y + me.height <= 844, path + ': on the screen, thumb-sized: ' + JSON.stringify(me));
    // at the right edge, where lines end: at the left it hid the start of a chat's Needs you
    assert(me.x + me.width >= 390 - 16 && me.x > 300, path + ': at the right edge: ' + JSON.stringify(me));
    if (path.endsWith('chat')) assert(await page.locator('.chat details.needs > summary').isVisible(), 'the chat has a Needs you to keep clear of');
    for (const s of ['#composer', '#composer button', '.tabs', '#cplayer .cppill', '#cplayer .cpfollowidle', '.chat details.needs'])
      for (const el of await page.locator(s).all())
        // (the pill steps aside, unseen, for a field or button under it)
        if (await el.isVisible() && !(await el.evaluate((x) => !!x.closest('.cpaside'))))
          assert(apart(me, await el.boundingBox()), path + ': clear of ' + s + ' ' + JSON.stringify([me, await el.boundingBox()]));
  }
  await page.screenshot({path: shots + '/rest.png'});
  // opened, it is clear of the button, which rises above it
  await page.locator('.chat details.needs > summary').tap();
  await page.waitForTimeout(300);
  assert(apart(await thumb.boundingBox(), await page.locator('.chat details.needs').boundingBox()), 'clear of Needs you opened');
  await page.screenshot({path: shots + '/needs-open.png'});
  await page.locator('.chat details.needs > summary').tap();
  await page.waitForTimeout(300);
  await thumb.tap();
  const go = page.locator('#thumb .thumbgo');
  assert(await go.count() === 2 && await go.nth(0).isVisible(), 'it fans out');
  assert((await go.allTextContents()).join('|') === 'Point at a thing|Apps', 'labelled: ' + (await go.allTextContents()));
  await page.screenshot({path: shots + '/fan.png'});
  await go.filter({hasText: 'Apps'}).tap();
  const sheet = page.locator('.thumbsheet');
  await sheet.locator('a.app').first().waitFor({timeout: 5000});
  assert(await sheet.locator('a.app').count() === 3, 'every served address');
  assert((await sheet.locator('a.app').first().getAttribute('href')).startsWith('/open?n=plants&u='), 'through the opener');
  await page.screenshot({path: shots + '/apps.png'});
  // Rename: the person's own name for an app, over the one its project gave (the person, Nov 20)
  await sheet.locator('.thumbname').tap();
  const names = sheet.locator('.appnames input');
  assert(await names.count() === 3, 'a name for each app');
  assert(await names.first().getAttribute('placeholder') === 'plants', 'its project\'s name shows in it, empty');
  await names.first().fill('My shop');
  await page.screenshot({path: shots + '/rename.png'});
  await sheet.locator('.thumbname').tap();
  await sheet.locator('a.app .appname', {hasText: 'My shop'}).waitFor({timeout: 5000}).catch(() => { throw new Error('Done: shown by its new name'); });
  assert(await sheet.locator('.thumbname').textContent() === 'Rename' && !(await sheet.locator('.appnames').count()), 'back to the apps');
  await page.screenshot({path: shots + '/renamed.png'});
  await page.locator('.thumbshade').tap({position: {x: 200, y: 80}});
  assert(!(await sheet.isVisible()), 'the shade closes it');
  await page.evaluate(() => { document.querySelector('main').style.minHeight = '3000px'; });
  await page.mouse.move(200, 400); await page.mouse.wheel(0, 120);                 // the person's own scroll
  await page.waitForTimeout(250);
  assert(await page.locator('#thumb.tucked').count() === 1, 'tucked while scrolling');
  await page.screenshot({path: shots + '/tucked.png'});
  await page.locator('#thumb:not(.tucked)').waitFor({timeout: 3000}).catch(() => { throw new Error('back when scrolling stops'); });
  // ⌖ on the board's own page: its note goes to colony's agent
  await thumb.tap();
  await go.filter({hasText: 'Point at a thing'}).tap();
  await page.locator('.hint').waitFor({timeout: 5000});
  await page.locator('#composer textarea').tap();
  await page.locator('.box textarea').fill('make it calmer');
  const to = page.locator('.box .to select');
  assert(await to.inputValue() === 'plants', 'colony\'s own, first: ' + await to.inputValue());
  assert((await to.locator('option').allTextContents()).includes('ferns'), 'every project to choose from');
  await to.selectOption('ferns');
  await page.screenshot({path: shots + '/aim.png'});
  await page.locator('.box button.send').tap();
  await page.locator('.box.open').waitFor({state: 'detached', timeout: 5000}).catch(() => { throw new Error('sent: the box closes'); });
  // a desktop has no thumb button
  const wide = await (await browser.newContext({viewport: {width: 1200, height: 900}})).newPage();
  await wide.goto(base + '/inbox');
  assert(!(await wide.locator('#thumb').isVisible()), 'phone width only');
  await browser.close();
})().catch(e => { console.error(e); process.exit(1); });
"""
        shots = os.environ.get("COLONY_SHOTS") or tempfile.mkdtemp()
        serving._save({str(self.root.resolve()): [{"port": 8766, "https": 8443}, {"port": 8767, "https": 8444}]})
        with self.served(None), patch.object(serving, "_name", "colony.tail1.ts.net"), \
                patch.object(board, "colony_project", return_value=self.root):
            typed = []
            with patch.object(board.console, "ensure", side_effect=lambda root, **kw: Path(root).name), \
                    patch.object(board.console, "paste_into", side_effect=lambda n, m, **kw: typed.append((n, m)) or True):
                result = subprocess.run(['node', '-e', script, f'http://127.0.0.1:{port}', shots], capture_output=True, text=True, timeout=120)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        [(where, said)] = [(n, m) for n, m in typed if "make it calmer" in m]
        self.assertEqual(where, "ferns", "to the project chosen")
        self.assertTrue(said.startswith(f"make it calmer\n\n⌖ Pointed at on http://127.0.0.1:{port}/?n=plants&view=chat,"), said)
        self.assertIn("textarea", said)
        self.assertEqual(serving.names(self.root)[8766], ("", "My shop"))


    @unittest.skipUnless(os.environ.get('COLONY_BROWSER_TEST') == '1', 'isolated Chrome/Playwright mounts are needed')
    def test_on_a_phone_a_message_waiting_to_go_in_says_why_and_take_back_puts_it_in_the_box(self):
        from colony import outbox
        outbox.put(self.root, "Ship the export today", "its console is asking you something. Answer that, and this goes in.")
        port = self.server()
        script = r"""
const {chromium} = require('/opt/colony-test-playwright');
(async () => {
  const browser = await chromium.launch({executablePath: '/opt/colony-test-chrome/chrome', headless: true, args: ['--no-sandbox', '--disable-dev-shm-usage']});
  const [base, shots] = process.argv.slice(1);
  const assert = (ok, why) => { if (!ok) throw new Error(why); };
  const page = await (await browser.newContext({viewport: {width: 390, height: 844}, isMobile: true, hasTouch: true})).newPage();
  const log = [];
  page.on('console', (m) => log.push('console: ' + m.text())); page.on('pageerror', (e) => log.push('error: ' + e.message));
  page.on('response', (r) => { if (r.url().includes('/chat/unsend')) log.push('unsend: ' + r.status()); });
  await page.goto(base + '/?p=0&view=chat');
  const w = page.locator('.chat .msg.waiting');
  await w.waitFor({timeout: 5000});
  assert((await w.innerText()).includes('Waiting to go in: its console is asking you something'), 'says why: ' + await w.innerText());
  await page.screenshot({path: shots + '/waiting.png'});
  await w.locator('.wback').tap();
  await page.waitForFunction(() => document.querySelector('#composer textarea, .chat form textarea').value.includes('Ship the export today'), null, {timeout: 5000})
    .catch(() => { throw new Error('back in the box: ' + log.join(' | ')); });
  await page.waitForTimeout(1800);
  assert(await page.locator('.chat .msg.waiting').count() === 0, 'no longer waiting, after a refresh too');
  await page.screenshot({path: shots + '/taken-back.png'});
  await browser.close();
})().catch(e => { console.error(e); process.exit(1); });
"""
        shots = os.environ.get("COLONY_SHOTS") or tempfile.mkdtemp()
        result = subprocess.run(['node', '-e', script, f'http://127.0.0.1:{port}', shots], capture_output=True, text=True, timeout=120)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(outbox.waiting(self.root), [], "taken out of the line, so it never goes")

    @unittest.skipUnless(os.environ.get('COLONY_BROWSER_TEST') == '1', 'isolated Chrome/Playwright mounts are needed')
    def test_on_a_phone_at_a_long_chats_end_the_last_replys_row_is_clear_of_the_button(self):
        # at the right edge it stands above the player's pill, a button higher than the room the chat's end kept for
        # the player: the last reply's time and context, at the right of its row, were left under it
        rows = []
        for i in range(12):
            rows.append({"type": "user", "timestamp": f"2026-10-24T10:{i:02d}:00.000Z", "message": {"role": "user", "content": f"Question {i}?"}})
            rows.append({"type": "assistant", "timestamp": f"2026-10-24T10:{i:02d}:30.000Z", "message": {
                "role": "assistant", "content": [{"type": "text", "text": f"Answer {i}, long enough to take a line or two of the chat on a phone."}],
                "usage": ContextLineTest.usage(40_000 + i * 1000)}})
        ContextLineTest.session(self, "claude", rows)
        board.append(self.root, "gates.jsonl", {"type": "gate", "id": "g1", "at": board.now(), "question": "Keep the old export?"})
        port = self.server()
        script = r"""
const {chromium} = require('/opt/colony-test-playwright');
(async () => {
  const browser = await chromium.launch({executablePath: '/opt/colony-test-chrome/chrome', headless: true, args: ['--no-sandbox', '--disable-dev-shm-usage']});
  const [base, shots] = process.argv.slice(1);
  const assert = (ok, why) => { if (!ok) throw new Error(why); };
  const apart = (a, b) => !a || !b || a.x + a.width <= b.x || b.x + b.width <= a.x || a.y + a.height <= b.y || b.y + b.height <= a.y;
  for (const needs of [true, false]) {
    const page = await (await browser.newContext({viewport: {width: 390, height: 844}, isMobile: true, hasTouch: true})).newPage();
    await page.goto(base + '/?p=0&view=chat');
    await page.locator('.turnacts .ctx').last().waitFor({timeout: 8000});
    if (!needs) await page.evaluate(() => document.querySelector('.chat details.needs').remove());
    await page.evaluate(() => scrollTo(0, document.documentElement.scrollHeight));
    await page.waitForTimeout(1600);                                            // tucked while it scrolled, and back
    await page.evaluate(() => scrollTo(0, document.documentElement.scrollHeight));
    await page.waitForTimeout(400);
    const me = await page.locator('#thumb .thumbbtn').boundingBox(), last = page.locator('.turnacts').last();
    assert(me && me.x > 300, needs + ': at the right edge: ' + JSON.stringify(me));
    for (const s of ['.ctx', '.stamp', 'button'])
      for (const el of await last.locator(s).all())
        assert(apart(me, await el.boundingBox()), needs + ': the last row\'s ' + s + ' clear of it: ' + JSON.stringify([me, await el.boundingBox()]));
    await page.screenshot({path: shots + '/long-end-' + (needs ? 'needs' : 'plain') + '.png'});
  }
  await browser.close();
})().catch(e => { console.error(e); process.exit(1); });
"""
        shots = os.environ.get("COLONY_SHOTS") or tempfile.mkdtemp()
        result = subprocess.run(['node', '-e', script, f'http://127.0.0.1:{port}', shots], capture_output=True, text=True, timeout=120)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


    @unittest.skipUnless(os.environ.get('COLONY_BROWSER_TEST') == '1', 'isolated Chrome/Playwright mounts are needed')
    def test_on_a_phone_left_alone_the_button_stays_put(self):
        # the person, Nov 19: idle, it hid off the edge and came back about once a second
        rows = []
        for i in range(12):
            rows.append({"type": "user", "timestamp": f"2026-10-24T10:{i:02d}:00.000Z", "message": {"role": "user", "content": f"Question {i}?"}})
            rows.append({"type": "assistant", "timestamp": f"2026-10-24T10:{i:02d}:30.000Z", "message": {
                "role": "assistant", "content": [{"type": "text", "text": f"Answer {i}, long enough to take a line or two of the chat on a phone."}],
                "usage": ContextLineTest.usage(40_000 + i * 1000)}})
        ContextLineTest.session(self, "claude", rows)
        board.append(self.root, "gates.jsonl", {"type": "gate", "id": "g1", "at": board.now(), "question": "Keep the old export?"})
        port = self.server()
        script = r"""
const {chromium} = require('/opt/colony-test-playwright');
(async () => {
  const browser = await chromium.launch({executablePath: '/opt/colony-test-chrome/chrome', headless: true, args: ['--no-sandbox', '--disable-dev-shm-usage']});
  const [base] = process.argv.slice(1);
  const problems = [];
  for (const [where, path] of [['overview', '/?p=0'], ['chat', '/?p=0&view=chat']])
    for (const needs of [true, false])
      for (const end of [false, true]) {
        const page = await (await browser.newContext({viewport: {width: 390, height: 844}, isMobile: true, hasTouch: true})).newPage();
        await page.goto(base + path); await page.waitForTimeout(1500);
        if (!needs) await page.evaluate(() => document.querySelectorAll('.chat details.needs, details.needs').forEach((x) => x.remove()));
        if (end) await page.evaluate(() => scrollTo(0, document.documentElement.scrollHeight));
        await page.waitForTimeout(2000);                                       // settled after its own scroll
        await page.evaluate(() => { window.seen = [];
          const t = document.getElementById('thumb'), root = document.documentElement;
          addEventListener('scroll', () => seen.push('scroll y=' + Math.round(scrollY) + ' h=' + root.scrollHeight), {passive: true});
          new MutationObserver(() => seen.push('thumb ' + t.className)).observe(t, {attributes: true, attributeFilter: ['class']});
          const room = () => '--thumbup ' + root.style.getPropertyValue('--thumbup') + ' --room ' + root.style.getPropertyValue('--room');
          let was = room();                                                    // a change of the room kept, not the same set again
          new MutationObserver(() => { const now = room(); if (now !== was) seen.push(now); was = now; })
            .observe(root, {attributes: true, attributeFilter: ['style']});
          const pill = document.querySelector('#cplayer');
          if (pill) new MutationObserver(() => seen.push('player ' + (pill.querySelector('.cppill') || {}).className + ' ' + pill.className))
            .observe(pill, {attributes: true, subtree: true, attributeFilter: ['class']}); });
        await page.waitForTimeout(3000);
        await page.evaluate(() => { scrollBy(0, -40);                         // a scroll the page makes, not the person's
          for (let k = 0; k < 5; k++) dispatchEvent(new Event('scroll')); });   // and scroll events that move nothing
        await page.waitForTimeout(3000);
        const seen = (await page.evaluate(() => window.seen)).filter((x) => !x.startsWith('scroll'));
        if (seen.length) problems.push(where + (needs ? ' with Needs you' : '') + (end ? ' at its end' : ' at its top') + ': ' + JSON.stringify(seen.slice(0, 12)) + (seen.length > 12 ? ' … ' + seen.length : ''));
        await page.context().close();
      }
  await browser.close();
  if (problems.length) { console.error('left alone, it moved:\n' + problems.join('\n')); process.exit(1); }
})().catch(e => { console.error(e); process.exit(1); });
"""
        result = subprocess.run(['node', '-e', script, f'http://127.0.0.1:{port}'], capture_output=True, text=True, timeout=180)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

class ContextLineTest(HoursBase):
    """R176: under each of the agent's replies in Chat, what its turn left in context, as its own program counted it:
    arithmetic on the transcript, nothing spent, small in the row its copy, reply and play buttons are already in."""
    server = DailyPageTest.server

    def session(self, provider, rows, sid="s1"):
        from colony import context
        path = Path(self.tmp.name) / f"{provider}.jsonl"
        path.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
        mark = context.file(self.root, "context-session.json")
        mark.parent.mkdir(parents=True, exist_ok=True)
        mark.write_text(json.dumps({"provider": provider, "id": sid, "path": str(path)}))
        return context.session(self.root)

    @staticmethod
    def usage(used):
        return {"input_tokens": 3, "cache_read_input_tokens": used - 1003, "cache_creation_input_tokens": 600, "output_tokens": 400}

    def claude(self, day="2026-11-19"):
        said = lambda t, text, used, **more: {"type": "assistant", "timestamp": f"{day}T{t}.000Z", **more, "message": {
            "role": "assistant", "content": [{"type": "text", "text": text}], "usage": self.usage(used)}}
        asked = lambda t, text: {"type": "user", "timestamp": f"{day}T{t}.000Z", "message": {"role": "user", "content": text}}
        return self.session("claude", [
            asked("10:00:00", "How is the export?"),
            said("10:00:05", "Looking.", 41_000),
            said("10:00:09", "A helper's own words.", 900_000, isSidechain=True),     # a helper's request: not this conversation's
            said("10:00:20", "It is fine: the dates were in the wrong zone, and the totals now match the bank's.", 42_310),
            asked("10:05:00", "Ship it"),
            said("10:05:30", "Shipped, and the board restarted.", 57_900)])

    def rows(self, feed):
        return re.findall(r"<div class='turnacts'>.*?</div>", feed)

    def test_each_reply_shows_its_turns_last_count_the_same_as_the_status_lines_and_colonys_own(self):
        from colony import context
        s = self.claude()
        first, second = self.rows(board.chat_feed("0", self.root))
        self.assertIn("<span class='ctx' title='In context as this turn ended: 42,310 tokens'>42k context</span>", first,
                      "the turn's last request, not its first, and never a helper's")
        self.assertIn(">58k context</span><span class='stamp'", second, "beside the reply's time, in the row already there")
        self.assertIn("<button class='listen'", second)
        # the console's own count: Claude Code hands its status line the same request's usage
        context.usage(self.root, {"session_id": "s1", "context_window": {
            "current_usage": self.usage(57_900), "context_window_size": 1_000_000}})
        self.assertEqual(context.read(context.file(self.root, "context-usage.json"))["tokens"], 57_900)
        self.assertEqual(context.transcript(s)["tokens"], 57_900, "and colony's own reading of the conversation")
        self.assertIn("title='In context as this turn ended: 57,900 tokens of a 1,000,000 window'>58k context",
                      board.chat_feed("0", self.root), "the window where the status line gave it")
        self.session("claude", [], sid="s2")
        self.assertNotIn("class='ctx'", board.chat_feed("0", self.root), "nothing recorded: nothing shown")

    def test_a_codex_conversation_shows_its_own_token_count_with_its_window(self):
        from colony import context
        t = lambda s: f"2026-11-19T10:00:{s:02d}.000Z"
        count = lambda s, n: {"timestamp": t(s), "type": "event_msg", "payload": {"type": "token_count", "info": {
            "last_token_usage": {"input_tokens": n - 500, "output_tokens": 500, "total_tokens": n}, "model_context_window": 258_400}}}
        s = self.session("codex", [
            {"timestamp": t(0), "type": "session_meta", "payload": {"cwd": str(self.root)}},
            {"timestamp": t(1), "type": "response_item", "payload": {"type": "message", "role": "user", "content": [
                {"type": "input_text", "text": "How is the export?"}]}},
            count(5, 30_500),
            {"timestamp": t(6), "type": "response_item", "payload": {"type": "message", "role": "assistant", "content": [
                {"type": "output_text", "text": "It is fine."}]}},
            count(7, 31_200),
            {"timestamp": t(8), "type": "event_msg", "payload": {"type": "token_count", "info": None, "rate_limits": {}}}])
        self.assertEqual(s["provider"], "codex")
        [row] = self.rows(board.chat_feed("0", self.root))
        self.assertIn("title='In context as this turn ended: 31,200 tokens of a 258,400 window'>31k context", row,
                      "a usage-limit reading alone is no request")
        self.assertEqual(context.transcript(s)["tokens"], 31_200, "colony's own reading of it")

    def test_turns_take_the_requests_between_their_starts(self):
        from colony import chat
        turns = [{"at": "2026-11-19T10:00:00Z"}, {"at": "2026-11-19T10:05:00Z"}, {"at": "q2"}]
        marks = [("2026-11-19T09:59:00Z", 5, None), ("2026-11-19T10:01:00Z", 10, None), ("2026-11-19T10:04:00Z", 12, None),
                 ("2026-11-19T10:06:00Z", 20, 99)]
        self.assertEqual(chat.turn_contexts(turns, marks), {0: (12, None), 1: (20, 99)},
                         "one before the first turn shown belongs to an earlier one; a queued turn has had none")

    @unittest.skipUnless(os.environ.get('COLONY_BROWSER_TEST') == '1', 'isolated Chrome/Playwright mounts are needed')
    def test_on_a_phone_the_figure_keeps_each_replys_row_to_one_line(self):
        self.claude(day="2026-10-24")                          # another day: the longest time a row shows
        port = self.server()
        script = r"""
const {chromium} = require('/opt/colony-test-playwright');
(async () => {
  const browser = await chromium.launch({executablePath: '/opt/colony-test-chrome/chrome', headless: true, args: ['--no-sandbox', '--disable-dev-shm-usage']});
  const [base, shots] = process.argv.slice(1);
  const assert = (ok, why) => { if (!ok) throw new Error(why); };
  for (const width of [320, 390]) {
    const page = await (await browser.newContext({viewport: {width, height: 844}, isMobile: true, hasTouch: true})).newPage();
    await page.goto(base + '/?p=0&view=chat');
    await page.locator('.turnacts .ctx').last().waitFor({timeout: 8000});
    const rows = await page.locator('.turnacts').evaluateAll((rs) => rs.map((r) => {
      const box = r.getBoundingClientRect(), b = r.querySelector('button').getBoundingClientRect();
      const c = r.querySelector('.ctx').getBoundingClientRect(), s = r.querySelector('.stamp').getBoundingClientRect();
      return {h: box.height, b: b.height, top: [b.top, c.top, s.top], right: box.right, ends: [c.right, s.right],
              gap: s.left - c.right, text: r.querySelector('.ctx').textContent + ' ' + r.querySelector('.stamp').textContent};
    }));
    // the same rows without the figure: what one line of them was before it
    const bare = await page.locator('.turnacts').evaluateAll((rs) => rs.map((r) => { const c = r.querySelector('.ctx'); c.style.display = 'none'; const h = r.getBoundingClientRect().height; c.style.display = ''; return h; }));
    assert(rows.length === 2, width + ': two replies ' + JSON.stringify(rows));
    rows.forEach((r, i) => {
      assert(r.h <= bare[i] + 0.5 && Math.abs(r.top[1] - r.top[2]) < 1, width + ': one line, as before: ' + JSON.stringify([r, bare[i]]));
      assert(r.gap >= 4 && Math.max(...r.ends) <= r.right + 0.5 && Math.max(...r.ends) <= width, width + ': clear of the time, on the screen: ' + JSON.stringify(r));
    });
    assert(rows[1].text.startsWith('58k context Oct 24'), width + ': ' + rows[1].text);
    await page.locator('.turnacts').last().scrollIntoViewIfNeeded();
    await page.screenshot({path: shots + '/chat-' + width + '.png'});
  }
  await browser.close();
})().catch(e => { console.error(e); process.exit(1); });
"""
        shots = os.environ.get("COLONY_SHOTS") or tempfile.mkdtemp()
        result = subprocess.run(['node', '-e', script, f'http://127.0.0.1:{port}', shots], capture_output=True, text=True, timeout=120)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
