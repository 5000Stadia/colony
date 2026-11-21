"""The person's conversation on the top model (R169, part 7): open while they talk, back to the usual model once quiet
or the scarce week has no room; switched through Claude Code's session-only picker, never its saving keys."""
import json
import os
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from colony import board, console, conversing, pool, providers, selection, tokens, usage

FABLE, OPUS = "claude-fable-5-2", "claude-opus-5-5"
MODELS = [(OPUS, "Opus 5.5"), (FABLE, "Fable 5.2"), ("claude-sonnet-5-5", "Sonnet 5.5"), ("claude-haiku-5-5", "Haiku 5.5")]
IDLE = "● Done.\n  1. A numbered list of its own\n" + "─" * 40 + "\n❯ \n" + "─" * 40 + "\n  ? for shortcuts\n"


def stamp(t):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))


class Picker:
    """Claude Code's console as far as /model goes, as seen by hand on 2.1.330: its box, the picker, and the question
    it asks while the conversation is cached for the current model."""
    ROWS = [("Default (recommended)", "Opus 5.5 · Best for everyday, complex tasks"), ("Opus 5.5", "For complex work"),
            ("Fable 5.2", "For your toughest challenges"), ("Sonnet 5.5", "Efficient for routine work"),
            ("Haiku 5.5", "Fastest for quick answers")]

    def __init__(self, on="Opus 5.5", warm=False, opens=True):
        self.on, self.warm, self.opens = on, warm, opens
        self.state, self.box, self.cursor = "box", "", 0
        self.said, self.keys, self.saved = [], [], False

    def run(self, args, **kw):
        out = ""
        if args[:2] == ["tmux", "capture-pane"]:
            out = self.screen()
        elif args[:2] == ["tmux", "send-keys"] and "-X" not in args:
            if "-l" in args:
                self.box += args[-1]
            else:
                self.key(args[-1])
        return subprocess.CompletedProcess(args, 0, out, "")

    def key(self, k):
        self.keys.append(k)
        if self.state == "box":
            if k == "Enter" and self.box == "/model" and self.opens:
                self.state, self.box = "picker", ""
                self.cursor = next(i for i, r in enumerate(self.ROWS) if i and r[0] == self.on)
            elif k == "C-u":
                self.box = ""
        elif self.state == "picker":
            if k == "Up":
                self.cursor = max(0, self.cursor - 1)
            elif k == "Down":
                self.cursor = min(len(self.ROWS) - 1, self.cursor + 1)
            elif k == "s":
                self.state = "ask" if self.warm else self.set()
            elif k == "Enter" or k.isdigit():
                self.saved = True                     # the person's default, written: what must never happen
                self.state = "box"
            elif k == "Escape":
                self.state = "box"
        elif self.state == "ask":
            if k == "Enter":
                self.state = self.set()
            elif k == "Escape":
                self.state = "picker"

    def set(self):
        self.on = self.ROWS[self.cursor][0]
        self.said.append(f"  ⎿  Set model to {self.on} for this session only")
        return "box"

    def screen(self):
        talk = "● Done.\n  1. A numbered list of its own\n" + "\n".join(self.said) + "\n"
        if self.state == "box":
            return talk + "─" * 40 + f"\n❯ {self.box}\n" + "─" * 40 + "\n  ? for shortcuts\n"
        if self.state == "ask":
            target = self.ROWS[self.cursor][0]
            return talk + (" Switch model?\n This conversation is cached for the current model.\n\n"
                           f" ❯ 1. Yes, switch to {target}\n   2. No, go back\n\n Enter to confirm · Esc to cancel\n")
        rows = []
        for i, (label, what) in enumerate(self.ROWS):
            name = label + (" ✔" if i and label == self.on else "")
            rows.append(f"  {'❯' if i == self.cursor else ' '} {i + 1}.  {name:<22} {what}")
        return talk + (" Select model\n Switch between Claude models.\n\n" + "\n".join(rows)
                       + "\n    ▸   More models\n\n  ◉ xHigh effort ←/→ to adjust\n\n"
                       "  s to use this session only · Enter to save · Esc to cancel\n")


class PickerTest(unittest.TestCase):
    def drive(self, fake, label):
        draft = lambda name: fake.box if fake.state == "box" else None
        with patch("subprocess.run", fake.run), patch("time.sleep", lambda s: None), \
                patch.object(console, "draft", draft):
            return providers.ClaudeCode().session_model("c", label)

    def test_down_to_its_row_and_s_for_this_session_only(self):
        fake = Picker(on="Opus 5.5")
        self.assertTrue(self.drive(fake, "Fable 5.2"))
        self.assertEqual(fake.on, "Fable 5.2")
        self.assertEqual([k for k in fake.keys if k in ("Up", "Down")], ["Down"])
        self.assertFalse(fake.saved)
        self.assertEqual(fake.keys.count("Enter"), 1, "the one Enter runs /model; none in the picker")

    def test_up_to_the_row_named_after_its_number_not_the_default_row(self):
        fake = Picker(on="Haiku 5.5")
        self.assertTrue(self.drive(fake, "Opus 5.5"))
        self.assertEqual(fake.on, "Opus 5.5")
        self.assertEqual([k for k in fake.keys if k in ("Up", "Down")], ["Up"] * 3)
        self.assertFalse(fake.saved)

    def test_a_warm_cache_asks_first_and_its_yes_is_the_only_enter_after(self):
        fake = Picker(on="Opus 5.5", warm=True)
        self.assertTrue(self.drive(fake, "Fable 5.2"))
        self.assertEqual(fake.on, "Fable 5.2")
        self.assertFalse(fake.saved)
        self.assertEqual(fake.keys[fake.keys.index("s"):], ["s", "Enter"])

    def test_no_picker_escapes_and_takes_its_word_back_out(self):
        fake = Picker(opens=False)
        self.assertFalse(self.drive(fake, "Fable 5.2"))
        self.assertIn("Escape", fake.keys)
        self.assertEqual(fake.box, "", "/model is not left in the box")
        self.assertNotIn("s", fake.keys)

    def test_a_model_not_listed_escapes_without_choosing(self):
        fake = Picker()
        self.assertFalse(self.drive(fake, "Fable 9"))
        self.assertEqual(fake.state, "box")
        self.assertFalse(fake.saved)
        self.assertNotIn("s", fake.keys)
        self.assertEqual(fake.on, "Opus 5.5")

    def test_already_on_it_escapes(self):
        fake = Picker(on="Fable 5.2")
        self.assertTrue(self.drive(fake, "Fable 5.2"))
        self.assertNotIn("s", fake.keys)
        self.assertEqual(fake.state, "box")

    def test_other_programs_have_no_session_model(self):
        self.assertFalse(providers.Codex().session_model("c", "GPT"))


class ConversingTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        env = patch.dict(os.environ, COLONY_BOARD_HOME=self.tmp.name)
        env.start()
        self.addCleanup(env.stop)
        conversing._failed.clear()
        self.now = time.time()
        self.roots = [Path(self.tmp.name) / "proj", Path(self.tmp.name) / "other"]
        for r in self.roots:
            (r / ".board").mkdir(parents=True)
        self.root = self.roots[0]
        self.projects = [self.root]
        self.prov = {r: providers.PROVIDERS["claude"] for r in self.roots}
        self.screens = {"proj": IDLE, "other": IDLE}
        self.paused, self.busy, self.spent, self.dollars = set(), None, {}, 100.0
        self.week = (50, self.now + 3.5 * 86400)
        self.switched = []
        self.result = True

        def session_model(name, label):
            self.switched.append((name, label))
            return self.result
        self.session_model = session_model
        for target, name, value in (
                (providers.PROVIDERS["claude"], "session_model", lambda name, label: self.session_model(name, label)),
                (board, "projects", lambda: list(self.projects)),
                (console, "session_name", lambda root: Path(root).name),
                (console, "_input_root", lambda name: next((str(r) for r in self.projects if r.name == name), None)),
                (providers, "of", lambda root: self.prov[Path(root)]),
                (providers, "available", lambda p: MODELS if isinstance(p, providers.ClaudeCode) else []),
                (console, "running", lambda name: True),
                (console, "running_program", lambda name: providers.key(self.prov[self.root.parent / name])),
                (console, "switching", lambda root, name=None: None),
                (console, "held", lambda name: name in self.paused),
                (console, "screen", lambda name: self.screens[name]),
                (console, "draft", lambda name: "" if "❯ \n" in self.screens[name] else "words"),
                (console, "busy", lambda root, name=None: self.busy),
                (usage, "scarce", lambda key: {FABLE: "Fable 5.2"} if key == "claude" else {}),
                (usage, "spent", lambda key, clock=None: self.spent),
                (pool, "week", lambda key: self.week),
                (tokens, "dollars", lambda key, since, now=None, model=None: self.dollars),
                (selection, "main", lambda root=None: {"model": OPUS})):
            p = patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)

    def said(self, ago, root=None):
        board.append(root or self.root, "messages.jsonl", {"type": "message", "at": stamp(self.now - ago), "text": "hi"})

    def on_fable(self, name="proj", at=None):
        with conversing._changing() as have:
            have.setdefault("consoles", {})[name] = {"model": FABLE, "at": at or self.now - 60}

    # --- the conversation

    def test_a_conversation_is_open_until_twenty_quiet_minutes(self):
        self.assertFalse(conversing.talking(self.root, self.now))
        self.said(19 * 60)
        self.assertTrue(conversing.talking(self.root, self.now))
        self.assertFalse(conversing.talking(self.root, self.now + 2 * 60))
        self.assertEqual(conversing.want(self.root, self.now), FABLE)
        self.assertIsNone(conversing.want(self.root, self.now + 2 * 60))

    def test_a_delivery_counts_though_its_message_is_kept_only_after(self):
        self.assertIsNone(conversing.want(self.root, self.now))
        self.assertEqual(conversing.want(self.root, self.now, delivering=True), FABLE)
        conversing.delivering("proj", self.now)
        self.assertTrue(conversing.talking(self.root, self.now + 60), "a reply kept in no Messages still counts")

    # --- the room in the scarce week

    def test_no_room_when_spent_or_unread(self):
        self.assertTrue(conversing.room(self.now))
        self.spent = {FABLE: self.now + 86400}
        self.assertFalse(conversing.room(self.now))
        self.spent = {}
        self.week = (None, None)
        self.assertFalse(conversing.room(self.now))

    def test_room_up_to_the_line_with_the_top_roles_share_kept(self):
        # half the week left: 36% of $1,070 over half a week is $192.60 kept; the line is 95% of $1,070, $1,016.50
        self.dollars = 800.0
        self.assertTrue(conversing.room(self.now))
        self.dollars = 830.0
        self.assertFalse(conversing.room(self.now))

    def test_the_share_kept_shrinks_as_the_week_runs_out(self):
        self.dollars = 900.0
        self.assertFalse(conversing.room(self.now))
        self.week = (90, self.now + 0.5 * 86400)
        self.assertTrue(conversing.room(self.now))

    def test_a_run_out_measures_what_the_week_held(self):
        self.dollars = 1500.0
        self.assertFalse(conversing.room(self.now))
        usage.mark_spent("claude", "Fable", self.now + 86400, self.now)
        self.assertEqual(usage.own_weeks()["claude"]["fable"]["dollars"], 1500.0)
        self.assertEqual(usage.held("claude", FABLE, "Fable 5.2"), 1500.0)
        self.dollars = 1100.0                          # under what that week held, with its share kept
        self.assertTrue(conversing.room(self.now))
        usage.mark_spent("claude", "Fable", self.now + 86400, self.now + 10)
        self.assertEqual(usage.own_weeks()["claude"]["fable"]["dollars"], 1500.0, "seen again while spent: kept")

    # --- at delivery

    def test_delivery_switches_an_idle_console_first(self):
        self.assertTrue(conversing.delivering("proj", self.now))
        self.assertEqual(self.switched, [("proj", "Fable 5.2")])
        self.assertEqual(conversing.current("proj"), FABLE)
        self.assertFalse(conversing.delivering("proj", self.now + 5), "on it already")
        self.assertEqual(len(self.switched), 1)

    def test_delivery_leaves_a_busy_or_working_console(self):
        self.busy = "1 shell still at work"
        self.assertFalse(conversing.delivering("proj", self.now))
        self.busy = None
        self.screens["proj"] = "✻ Thinking… (esc to interrupt)\n" + IDLE
        self.assertFalse(conversing.delivering("proj", self.now))
        self.assertEqual(self.switched, [])

    def test_the_message_goes_though_the_switch_fails_or_breaks(self):
        typed, order = [], []

        def run(args, **kw):
            if args[:3] == ["tmux", "send-keys", "-t"] and "-l" in args:
                typed.append(args[-1])
                order.append("typed")
            return subprocess.CompletedProcess(args, 0, "", "")

        def session_model(name, label):
            order.append("switch")
            return False
        self.session_model = session_model
        with patch.object(console.subprocess, "run", run), patch.object(console, "_woken", lambda n, w, person=False: w), \
                patch.object(console, "ready", lambda name, wait=0: ""), patch.object(console, "asking", lambda name: False), \
                patch.object(console, "_make_way", lambda name: ""), patch.object(console, "_record_input", lambda *a: None), \
                patch.object(console, "_sent", lambda name, text: True), patch.object(console, "unscroll", lambda name: None), \
                patch.object(console, "provider", lambda name: providers.ClaudeCode()), patch("time.sleep", lambda s: None):
            self.assertTrue(console.paste_into("proj", "hello"))
            self.assertEqual(order, ["switch", "typed"])
            with patch.object(conversing, "delivering", side_effect=RuntimeError("broken")):
                self.assertTrue(console.paste_into("proj", "two\nlines"))
        self.assertEqual(typed, ["hello"])            # the second went as a paste, not typed keys
        self.assertIsNone(conversing.current("proj"))

    # --- the watcher

    def test_back_on_its_usual_model_once_quiet(self):
        self.said(10 * 60)
        self.on_fable()
        conversing.tick(self.now)
        self.assertEqual(self.switched, [])
        conversing.tick(self.now + 11 * 60)
        self.assertEqual(self.switched, [("proj", "Opus 5.5")])
        self.assertIsNone(conversing.current("proj"))

    def test_back_once_the_room_runs_out(self):
        self.said(60)
        self.on_fable()
        self.dollars = 1000.0
        conversing.tick(self.now)
        self.assertEqual(self.switched, [("proj", "Opus 5.5")])

    def test_onto_it_while_open_and_one_a_pass(self):
        self.projects = list(self.roots)
        self.said(60)
        self.said(60, self.roots[1])
        conversing.tick(self.now)
        self.assertEqual(len(self.switched), 1)
        conversing.tick(self.now + 1)
        self.assertEqual(sorted(self.switched), [("other", "Fable 5.2"), ("proj", "Fable 5.2")])
        conversing.tick(self.now + 2)
        self.assertEqual(len(self.switched), 2)

    def test_not_onto_it_late_in_the_window(self):
        # Nov 21, live: a console busy answering for 19 minutes went onto it with a minute left, then ran its own
        # work on it; the person's next message switches it as it goes in
        self.said(19 * 60)
        conversing.tick(self.now)
        self.assertEqual(self.switched, [])
        self.assertTrue(conversing.delivering("proj", self.now))
        self.assertEqual(self.switched, [("proj", "Fable 5.2")])

    def test_a_restarted_console_is_on_its_launch_model(self):
        self.on_fable(at=self.now - 600)
        console._started_path().write_text(json.dumps({"proj": {"fingerprint": "x", "at": self.now - 60}}))
        self.assertIsNone(conversing.current("proj"))
        conversing.tick(self.now)
        self.assertEqual(self.switched, [], "quiet and on its launch model: nothing to do")

    def test_codex_and_paused_consoles_are_never_touched(self):
        self.on_fable()
        self.paused = {"proj"}
        conversing.tick(self.now)
        self.assertEqual(self.switched, [])
        self.paused = set()
        self.prov[self.root] = providers.PROVIDERS["codex"]
        self.said(60)
        conversing.tick(self.now)
        self.assertFalse(conversing.delivering("proj", self.now))
        self.assertEqual(self.switched, [])

    def test_a_console_started_on_it_by_turbo_is_not_switched_onto_it_again(self):
        # turbo's pick for the main agent can be the scarce model itself, while its own week has room (Nov 21)
        with patch.object(selection, "main", lambda root=None: {"model": FABLE}):
            self.assertFalse(conversing.delivering("proj", self.now), "already on it from its start")
            self.said(60)
            conversing.tick(self.now)
            self.assertEqual(self.switched, [])
            self.on_fable()                            # switched before turbo's pick came: quiet now
            conversing.tick(self.now + 21 * 60)
            self.assertEqual(self.switched, [], "its usual model is the one it is on: no switch")
            self.assertIsNone(conversing.current("proj"), "and no record of a switch left")

    def test_a_failed_switch_waits_before_it_is_tried_again(self):
        self.on_fable()
        self.result = False
        conversing.tick(self.now)
        conversing.tick(self.now + 10)
        self.assertEqual(len(self.switched), 1)
        conversing.tick(self.now + conversing.RETRY + 1)
        self.assertEqual(len(self.switched), 2)


if __name__ == "__main__":
    unittest.main()
