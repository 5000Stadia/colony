"""The person's message on the top model (R169, part 7): for the turn that answers it, or (conversation_model quiet)
while they talk, back to the usual model once quiet or the scarce week has no room; switched through Claude Code's
session-only picker, never its saving keys. By default (conversation_model marked, R213) only a message the person
marked for it; one they left for the agent's next turn (colony/parked.py, R214) goes in with a marked one too."""
import json
import os
import subprocess
import tempfile
import time
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from colony import board, console, conversing, outbox, parked, pool, providers, selection, tokens, usage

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

    def __init__(self, on="Opus 5.5", warm=False, opens=True, box="", turn_on_type=False, drops_s=False,
                 after_escape=""):
        self.on, self.warm, self.opens = on, warm, opens
        self.state, self.box, self.cursor = "box", box, 0
        self.said, self.keys, self.saved = [], [], False
        self.turn_on_type = turn_on_type              # a task's notice begins a turn as /model is typed
        self.drops_s = drops_s                        # the picker closes under it: its `s` lands in the box
        self.after_escape = after_escape              # what the box holds once the picker is put away
        self.working = self.interrupted = False

    def run(self, args, **kw):
        out = ""
        if args[:2] == ["tmux", "capture-pane"]:
            out = self.screen()
        elif args[:2] == ["tmux", "send-keys"] and "-X" not in args:
            if "-l" in args:
                self.box += args[-1]
                self.working = self.working or self.turn_on_type
            else:
                self.key(args[-1])
        return subprocess.CompletedProcess(args, 0, out, "")

    def key(self, k):
        self.keys.append(k)
        if self.state == "box":
            if k == "Escape" and self.working:
                self.interrupted = True               # what must never happen: the turn is cut off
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
            elif k == "s" and self.drops_s:
                self.state, self.box = "box", "s"
            elif k == "s":
                self.state = "ask" if self.warm else self.set()
            elif k == "Enter" or k.isdigit():
                self.saved = True                     # the person's default, written: what must never happen
                self.state = "box"
            elif k == "Escape":
                self.state, self.box = "box", self.after_escape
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
            live = "✻ Thinking… (esc to interrupt)\n" if self.working else ""
            # a slash command typed: its menu over the box, the row Enter would run marked like the box's own line
            # (as Claude Code 2.1.333 draws it: copied from a real console's screen, 2026-11-30)
            menu = ("  ❯ /model                Switch model (currently Opus 5.5)\n"
                    "    /auto-mode-setup      Teach auto mode about your environment\n"
                    "    /effort               Set the model's effort level\n"
                    if self.box.startswith("/") else "")
            under = "  ⏵⏵ bypass permissions on (shift+tab to cycle)\n" if menu else "  ? for shortcuts\n"
            return talk + live + menu + "─" * 40 + f"\n❯ {self.box}\n" + "─" * 40 + "\n" + under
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

    def test_no_picker_takes_its_word_back_out_and_presses_no_escape(self):
        fake = Picker(opens=False)
        self.assertFalse(self.drive(fake, "Fable 5.2"))
        self.assertEqual(fake.keys, ["Enter", "C-u"], "no picker or question on screen: no Escape")
        self.assertEqual(fake.box, "", "/model is not left in the box")

    def test_a_model_not_listed_escapes_without_choosing(self):
        fake = Picker()
        self.assertFalse(self.drive(fake, "Fable 9"))
        self.assertEqual(fake.state, "box")
        self.assertFalse(fake.saved)
        self.assertNotIn("s", fake.keys)
        self.assertEqual(fake.on, "Opus 5.5")
        self.assertEqual(fake.keys.count("Escape"), 1, "once the picker is gone, no more")

    def test_the_command_menu_over_the_box_reads_as_no_turn(self):
        fake = Picker(box="/model")
        claude = providers.ClaudeCode()
        self.assertIn("❯ /model                Switch model", fake.screen())
        self.assertEqual(claude.classify(fake.screen()), "idle")
        self.assertEqual(claude.draft(fake.screen()), "/model")
        fake.working = True
        self.assertEqual(claude.classify(fake.screen()), "working")

    def test_a_turn_begun_as_it_types_takes_its_word_out_and_presses_nothing_else(self):
        fake = Picker(turn_on_type=True)
        self.assertFalse(self.drive(fake, "Fable 5.2"))
        self.assertEqual(fake.keys, ["C-u"], "no Enter to queue /model, no Escape to interrupt")
        self.assertEqual(fake.box, "")
        self.assertFalse(fake.interrupted)
        self.assertEqual(fake.on, "Opus 5.5")

    def test_a_box_not_holding_just_its_word_is_left_alone(self):
        fake = Picker(box="half typed ")
        self.assertFalse(self.drive(fake, "Fable 5.2"))
        self.assertEqual(fake.keys, [])
        self.assertEqual(fake.box, "half typed /model")

    def test_an_s_left_in_the_box_by_a_picker_gone_is_taken_out(self):
        fake = Picker(drops_s=True)
        self.assertFalse(self.drive(fake, "Fable 5.2"))
        self.assertEqual(fake.box, "")
        self.assertEqual(fake.keys[fake.keys.index("s"):], ["s", "C-u"], "no Escape once the picker is gone")
        self.assertFalse(fake.saved)

    def test_a_lone_s_colony_did_not_type_is_not_touched(self):
        fake = Picker(after_escape="s")
        self.assertFalse(self.drive(fake, "Fable 9"))
        self.assertNotIn("s", fake.keys)
        self.assertEqual(fake.box, "s")
        self.assertNotIn("C-u", fake.keys)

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
                (conversing, "SIZE", 1070.0),      # the figures below are set against this size, whatever a week holds now
                (selection, "main", lambda root=None: {"model": OPUS})):
            p = patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)
        # most of what follows is "turn", every message of the person's (R169); "marked", the default since R213, has
        # its own tests below, and sets itself
        board.set_setting("conversation_model", "turn")

    def marked(self):
        board.set_setting("conversation_model", "marked")
        self.assertEqual(conversing.mode(), "marked")

    def said(self, ago, root=None):
        board.append(root or self.root, "messages.jsonl", {"type": "message", "at": stamp(self.now - ago), "text": "hi"})

    def on_fable(self, name="proj", at=None):
        with conversing._changing() as have:
            have.setdefault("consoles", {})[name] = {"model": FABLE, "at": at or self.now - 60}

    def quiet(self):
        board.set_setting("conversation_model", "quiet")
        self.assertEqual(conversing.mode(), "quiet")

    def turning(self, name="proj"):
        self.screens[name] = "✻ Thinking… (esc to interrupt)\n" + IDLE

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

    def test_a_week_cut_back_counts_from_the_cut(self):
        # Nov 28: Claude's week fell from 59% to 10%, its reset unchanged, and Fable's own week reset with it
        resets, cut = self.week[1], round(self.now - 3600)
        usage.folder().mkdir(parents=True, exist_ok=True)
        (usage.folder() / "weeks.jsonl").write_text("".join(json.dumps(x) + "\n" for x in (
            {"p": "claude", "at": cut - 1800, "used": 59, "resets_at": resets},
            {"p": "claude", "at": cut, "used": 10, "resets_at": resets},
            {"p": "claude", "at": cut + 600, "used": 12, "resets_at": resets})))
        self.assertEqual(pool.began("claude", self.now), (cut, 10))
        with patch.object(tokens, "dollars", lambda key, since, now=None, model=None: 1400.0 if since < cut else 4.0):
            self.assertTrue(conversing.room(self.now))
            self.assertEqual(pool.began("claude", cut - 60), (resets - pool.WEEK, 0), "before the cut: the week's start")

    def test_a_lone_misread_drop_is_no_cut(self):
        # Dec 6: one reading of Claude's week came as 0% between 43% and 44%; taken as a cut, the week's worth fell to $77
        resets, blip = self.week[1], round(self.now - 7200)
        usage.folder().mkdir(parents=True, exist_ok=True)
        rows = [{"p": "claude", "at": blip - 70, "used": 43, "resets_at": resets},
                {"p": "claude", "at": blip, "used": 0, "resets_at": resets},
                {"p": "claude", "at": blip + 846, "used": 44, "resets_at": resets}]
        (usage.folder() / "weeks.jsonl").write_text("".join(json.dumps(x) + "\n" for x in rows))
        self.assertEqual(pool.began("claude", self.now), (resets - pool.WEEK, 0), "back where it was: a misreading")
        (usage.folder() / "weeks.jsonl").write_text("".join(json.dumps(x) + "\n" for x in rows[:2]))
        self.assertEqual(pool.began("claude", blip + 600), (resets - pool.WEEK, 0), "unanswered minutes: not yet a cut")
        self.assertEqual(pool.began("claude", blip + pool.SETTLE), (blip, 0), "unanswered for an hour: a cut")

    def test_a_misread_drop_leaves_the_early_mark(self):
        resets = self.week[1]
        with patch.object(pool, "week", lambda key: (45, resets)):
            pool.mark_early("claude", now=self.now - 600)
        usage.folder().mkdir(parents=True, exist_ok=True)
        (usage.folder() / "weeks.jsonl").write_text("".join(json.dumps(x) + "\n" for x in (
            {"p": "claude", "at": round(self.now - 120), "used": 45, "resets_at": resets},
            {"p": "claude", "at": round(self.now - 60), "used": 0, "resets_at": resets})))
        with patch.object(pool, "week", lambda key: (0, resets)):
            self.assertTrue(pool.early("claude", self.now), "a moment's 0% is no reset")
            self.assertTrue(pool.early("claude", self.now), "and leaves the mark in place")
            self.assertFalse(pool.early("claude", self.now + pool.SETTLE), "an hour of it is")

    # --- at delivery

    def test_delivery_switches_an_idle_console_first(self):
        self.assertTrue(conversing.delivering("proj", self.now))
        self.assertEqual(self.switched, [("proj", "Fable 5.2")])
        self.assertEqual(conversing.current("proj"), FABLE)
        self.assertFalse(conversing.delivering("proj", self.now + 5), "on it already")
        self.assertEqual(len(self.switched), 1)

    def test_delivery_leaves_a_working_console_and_in_quiet_a_busy_one(self):
        self.screens["proj"] = "✻ Thinking… (esc to interrupt)\n" + IDLE
        self.assertFalse(conversing.delivering("proj", self.now))
        self.screens["proj"] = IDLE
        self.busy = "1 shell still at work"
        self.quiet()
        self.assertFalse(conversing.delivering("proj", self.now))
        self.assertEqual(self.switched, [])

    def test_in_turn_the_message_has_it_though_work_runs_out_of_sight(self):
        self.busy = "2 helpers still at work"
        self.assertTrue(conversing.delivering("proj", self.now))
        self.assertEqual(self.switched, [("proj", "Fable 5.2")])

    @contextmanager
    def pasting(self, typed, order):
        def run(args, **kw):
            if args[:3] == ["tmux", "send-keys", "-t"] and "-l" in args:
                typed.append(args[-1])
                order.append("typed")
            return subprocess.CompletedProcess(args, 0, "", "")
        with patch.object(console.subprocess, "run", run), patch.object(console, "_woken", lambda n, w, person=False: w), \
                patch.object(console, "ready", lambda name, wait=0: ""), patch.object(console, "asking", lambda name: False), \
                patch.object(console, "_make_way", lambda name: ""), patch.object(console, "_record_input", lambda *a: None), \
                patch.object(console, "_sent", lambda name, text: True), patch.object(console, "unscroll", lambda name: None), \
                patch.object(console, "provider", lambda name: providers.ClaudeCode()), patch("time.sleep", lambda s: None):
            yield

    def test_the_message_goes_though_the_switch_fails_or_breaks(self):
        typed, order = [], []

        def session_model(name, label):
            order.append("switch")
            return False
        self.session_model = session_model
        with self.pasting(typed, order):
            self.assertTrue(console.paste_into("proj", "hello"))
            self.assertEqual(order, ["switch", "typed"])
            with patch.object(conversing, "delivering", side_effect=RuntimeError("broken")):
                self.assertTrue(console.paste_into("proj", "two\nlines"))
        self.assertEqual(typed, ["hello"])            # the second went as a paste, not typed keys
        self.assertIsNone(conversing.current("proj"))

    def test_the_delivery_switches_under_the_typing_lock_it_pastes_under(self):
        # the watcher can't switch it back between the switch and the paste: its lock is taken throughout
        free = []

        def session_model(name, label):
            with console._typing(name, wait=0) as mine:
                free.append(bool(mine))
            return True
        self.session_model = session_model
        with self.pasting([], []):
            self.assertTrue(console.paste_into("proj", "two\nlines"))       # pasted whole
            self.assertEqual(free, [False])
            conversing.tick(self.now + 1)               # as the message is answered: no switch back
            self.assertTrue(console.paste_into("proj", "again"), "on it already")
            self.assertEqual(free, [False])
            conversing._forget("proj")
            self.assertTrue(console.paste_into("proj", "hello"))           # typed: the other path
            self.assertEqual(free, [False, False])
        self.assertEqual(conversing.current("proj"), FABLE)

    def test_the_switch_is_kept_before_its_lock_is_let_go(self):
        # a delivery waiting on the watcher's picker decides on what it left: back on its usual model
        seen, real = [], console._typing

        @contextmanager
        def typing(name, wait=10):
            with real(name, wait) as mine:
                yield mine
                seen.append(conversing.current(name))
        self.on_fable()
        with patch.object(console, "_typing", typing):
            conversing.tick(self.now)
        self.assertEqual(self.switched, [("proj", "Opus 5.5")])
        self.assertEqual(seen, [None])

    # --- the watcher, one turn (the default)

    def test_marked_is_the_default_and_turn_and_quiet_the_ways_back(self):
        self.assertEqual(board.DEFAULT_SETTINGS["conversation_model"], "marked")
        reg = board.registry()
        reg["settings"].pop("conversation_model", None)
        board.save_registry(reg)
        self.assertEqual(conversing.mode(), "marked", "unset: marked")
        with self.assertRaises(KeyError):
            board.set_setting("conversation_model", "forever")
        self.quiet()
        board.set_setting("conversation_model", "turn")
        self.assertEqual(conversing.mode(), "turn")
        self.marked()

    # --- marked: only a message the person marked for it (R213)

    def test_in_marked_an_unmarked_message_never_switches_and_a_marked_one_does(self):
        self.marked()
        self.assertFalse(conversing.delivering("proj", self.now))
        self.assertEqual(self.switched, [])
        self.assertTrue(conversing.talking(self.root, self.now + 60), "it still counts as said")
        self.assertTrue(conversing.delivering("proj", self.now + 1, marked=True))
        self.assertEqual(self.switched, [("proj", "Fable 5.2")])
        self.assertEqual(conversing.current("proj"), FABLE)

    def test_in_turn_and_quiet_the_mark_changes_nothing(self):
        self.assertTrue(conversing.delivering("proj", self.now), "turn: every message, marked or not")
        conversing._forget("proj")
        self.assertTrue(conversing.delivering("proj", self.now + 1, marked=True))
        conversing._forget("proj")
        self.quiet()
        self.assertTrue(conversing.delivering("proj", self.now + 2))
        self.assertEqual(len(self.switched), 3)

    def test_in_marked_the_mark_goes_in_with_the_message_typed_or_pasted(self):
        self.marked()
        typed, order = [], []
        with self.pasting(typed, order):
            self.assertTrue(console.paste_into("proj", "just look"))
            self.assertTrue(console.paste_into("proj", "two\nlines"))
            self.assertTrue(console.type_into("proj", "on their behalf", _purpose="person"))
            self.assertEqual(self.switched, [], "none marked: none switched")
            self.assertTrue(console.paste_into("proj", "think hard", top=True))       # typed: one line
        self.assertEqual(self.switched, [("proj", "Fable 5.2")])
        conversing._forget("proj")
        with self.pasting(typed, order):
            self.assertTrue(console.paste_into("proj", "think\nharder", top=True))  # pasted whole
        self.assertEqual(self.switched, [("proj", "Fable 5.2")] * 2)

    def test_in_marked_it_goes_back_once_its_turn_is_answered_as_in_turn(self):
        self.marked()
        self.assertTrue(conversing.delivering("proj", self.now, marked=True))
        self.turning()
        conversing.tick(self.now + 60)
        self.assertEqual(len(self.switched), 1, "not while its turn runs")
        self.screens["proj"] = IDLE
        conversing.tick(self.now + 90)
        self.assertEqual(self.switched, [("proj", "Fable 5.2"), ("proj", "Opus 5.5")])
        self.said(-100)                                # the watcher never puts it on in marked, however recent
        conversing.tick(self.now + 120)
        self.assertEqual(len(self.switched), 2)

    def test_in_marked_an_unmarked_message_after_the_answer_goes_back_first(self):
        # on it for an earlier marked message, answered, the watcher not yet round: this one is answered on the usual
        self.marked()
        self.on_fable(at=self.now - 120)
        self.assertFalse(conversing.delivering("proj", self.now))
        self.assertEqual(self.switched, [("proj", "Opus 5.5")])
        self.assertIsNone(conversing.current("proj"))

    def test_in_marked_an_unmarked_message_right_after_a_marked_one_leaves_its_turn_alone(self):
        self.marked()
        self.assertTrue(conversing.delivering("proj", self.now, marked=True))
        self.assertFalse(conversing.delivering("proj", self.now + 5), "the marked one's turn is still beginning")
        self.assertEqual(self.switched, [("proj", "Fable 5.2")])
        self.assertEqual(conversing.current("proj"), FABLE)

    def test_back_as_its_answering_turn_ends_with_work_still_out_of_sight(self):
        # a lead with helpers at work was never idle, so it stayed on the top model for hours (R169, Nov 30)
        self.assertTrue(conversing.delivering("proj", self.now))
        self.turning()
        self.busy = "2 helpers at work"
        conversing.tick(self.now + 60)
        self.assertEqual(self.switched, [("proj", "Fable 5.2")], "not while its turn runs")
        self.screens["proj"] = IDLE
        conversing.tick(self.now + 90)
        self.assertEqual(self.switched, [("proj", "Fable 5.2"), ("proj", "Opus 5.5")])
        self.assertIsNone(conversing.current("proj"))
        self.turning()                                 # a helper's notice begins a turn: on the usual model
        conversing.tick(self.now + 120)
        self.screens["proj"] = IDLE
        conversing.tick(self.now + 150)
        self.assertEqual(len(self.switched), 2)

    def test_not_back_within_the_settle_time_of_a_delivery(self):
        # the message has been pasted, but its turn hasn't shown on the screen yet
        self.assertTrue(conversing.delivering("proj", self.now))
        conversing.tick(self.now + 5)
        conversing.tick(self.now + conversing.SETTLE - 1)
        self.assertEqual(self.switched, [("proj", "Fable 5.2")])
        conversing.tick(self.now + conversing.SETTLE + 1)      # from the switch's own moment, a little after
        self.assertEqual(self.switched[-1], ("proj", "Opus 5.5"))

    def test_the_settle_time_counts_from_a_switch_later_than_the_message(self):
        # a slow picker: the console went on it well after the message was handed over
        self.said(100)
        self.on_fable(at=self.now)
        conversing.tick(self.now + conversing.SETTLE - 1)
        self.assertEqual(self.switched, [])
        conversing.tick(self.now + conversing.SETTLE)
        self.assertEqual(self.switched, [("proj", "Opus 5.5")])

    def test_a_message_handed_over_after_the_pass_began_stops_the_switch_back(self):
        self.on_fable()
        self.assertFalse(conversing.delivering("proj", self.now + 61), "on it already: no switch")
        late = lambda r, n: conversing.answered(r, n, self.now + 60)
        self.assertFalse(conversing.switch(self.root, "proj", None, self.now + 60, ready=late))
        self.assertEqual(self.switched, [])
        conversing.tick(self.now + 61 + conversing.SETTLE)
        self.assertEqual(self.switched, [("proj", "Opus 5.5")], "not a failed switch: no wait")

    def test_only_a_picker_that_failed_waits_before_it_is_tried_again(self):
        self.on_fable()
        with console._typing("proj"):                  # someone else typing there
            conversing.tick(self.now)
        self.assertEqual(self.switched, [])
        rest = iter([True, False])                     # at rest as the pass looks, not under the lock
        with patch.object(conversing, "at_rest", lambda r, n: next(rest)):
            conversing.tick(self.now + 1)
        self.assertEqual(self.switched, [])
        self.assertNotIn("proj", conversing._failed)
        conversing.tick(self.now + 2)
        self.assertEqual(self.switched, [("proj", "Opus 5.5")])

    def test_never_onto_it_by_the_watcher(self):
        self.projects = list(self.roots)
        self.said(60)
        self.said(60, self.roots[1])
        conversing.tick(self.now)
        conversing.tick(self.now + 1)
        self.assertEqual(self.switched, [])
        self.assertTrue(conversing.delivering("proj", self.now + 2), "only the person's message puts it on")
        self.assertEqual(self.switched, [("proj", "Fable 5.2")])

    def test_a_second_message_while_on_it_does_not_switch_again(self):
        self.assertTrue(conversing.delivering("proj", self.now))
        self.assertFalse(conversing.delivering("proj", self.now + 10))
        self.assertEqual(self.switched, [("proj", "Fable 5.2")])
        conversing.tick(self.now + 25)                 # its settle time runs from the second
        self.assertEqual(len(self.switched), 1)
        conversing.tick(self.now + 30)
        self.assertEqual(self.switched, [("proj", "Fable 5.2"), ("proj", "Opus 5.5")])

    def test_one_back_a_pass(self):
        self.projects = list(self.roots)
        self.on_fable()
        self.on_fable("other")
        conversing.tick(self.now)
        self.assertEqual(len(self.switched), 1)
        conversing.tick(self.now + 1)
        self.assertEqual(sorted(self.switched), [("other", "Opus 5.5"), ("proj", "Opus 5.5")])

    # --- the watcher, while they talk (conversation_model quiet)

    def test_quiet_keeps_it_on_while_work_runs_out_of_sight(self):
        self.quiet()
        self.assertTrue(conversing.delivering("proj", self.now))
        self.busy = "1 shell still at work"
        conversing.tick(self.now + 60)
        conversing.tick(self.now + 21 * 60)
        self.assertEqual(self.switched, [("proj", "Fable 5.2")])
        self.busy = None
        conversing.tick(self.now + 22 * 60)
        self.assertEqual(self.switched[-1], ("proj", "Opus 5.5"))

    def test_back_on_its_usual_model_once_quiet(self):
        self.quiet()
        self.said(10 * 60)
        self.on_fable()
        conversing.tick(self.now)
        self.assertEqual(self.switched, [])
        conversing.tick(self.now + 11 * 60)
        self.assertEqual(self.switched, [("proj", "Opus 5.5")])
        self.assertIsNone(conversing.current("proj"))

    def test_back_once_the_room_runs_out(self):
        self.quiet()
        self.said(60)
        self.on_fable()
        self.dollars = 1000.0
        conversing.tick(self.now)
        self.assertEqual(self.switched, [("proj", "Opus 5.5")])

    def test_onto_it_while_open_and_one_a_pass(self):
        self.quiet()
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
        self.quiet()
        self.said(19 * 60)
        conversing.tick(self.now)
        self.assertEqual(self.switched, [])
        self.assertTrue(conversing.delivering("proj", self.now))
        self.assertEqual(self.switched, [("proj", "Fable 5.2")])

    # --- either way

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


class MarkedQueueTest(unittest.TestCase):
    """A marked message that waits in line for a busy console keeps its mark until it goes in, and carries what was
    held for the strongest model then, each held one leaving only once it went in (R213)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        env = patch.dict(os.environ, COLONY_BOARD_HOME=self.tmp.name)
        env.start()
        self.addCleanup(env.stop)
        self.root = Path(self.tmp.name) / "proj"
        (self.root / ".board").mkdir(parents=True)
        self.pasted, self.recorded, self.takes = [], [], True
        for target, name, value in (
                (console, "session_name", lambda root: "proj"),
                (console, "live", lambda root: True),
                (console, "paste_into", lambda name, text, answer=False, wait=0, top=False:
                    self.pasted.append((text, top)) or self.takes),
                (console, "asking", lambda name: False), (console, "draft", lambda name: ""),
                (board, "sent_on", lambda src, text, copied=(), words="", began=None, fwd=None: self.recorded.append(text))):
            p = patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)

    def test_a_queued_message_keeps_its_mark_and_an_unmarked_one_has_none(self):
        outbox.put(self.root, "plain", "busy")
        outbox.put(self.root, "deep", "busy", top=True)
        self.assertEqual([r.get("top", False) for r in outbox.waiting(self.root)], [False, True])
        outbox.deliver(self.root)
        self.assertEqual(self.pasted, [("plain", False), ("deep", True)])

    def test_a_queued_marked_message_carries_the_held_ones_only_once_it_goes_in(self):
        a = parked.add(self.root, "First thought", now=1000)
        b = parked.add(self.root, "Second\nthought", now=2000)
        outbox.put(self.root, "Now this.", "busy", top=True)
        self.takes = False
        outbox.deliver(self.root)
        self.assertEqual([m["id"] for m in parked.waiting(self.root)], [a, b], "refused: still held")
        self.takes = True
        outbox.deliver(self.root)
        text, top = self.pasted[-1]
        self.assertTrue(top)
        self.assertEqual(text, f"(Left earlier, at {parked.when(1000)}, for your next turn:)\nFirst thought\n\n"
                               f"(Left earlier, at {parked.when(2000)}, for your next turn:)\nSecond\nthought\n\n"
                               "(Sent now:)\nNow this.")
        self.assertEqual(parked.waiting(self.root), [])
        self.assertEqual(self.recorded, [text], "kept in its Messages as it went in")
        self.assertEqual([e.get("by") for e in board.read(self.root, parked.FILE) if e["type"] == "taken"], ["message"] * 2)

    def test_an_unmarked_queued_message_leaves_the_held_ones_waiting(self):
        parked.add(self.root, "Held")
        outbox.put(self.root, "Plain", "busy")
        outbox.deliver(self.root)
        self.assertEqual(self.pasted, [("Plain", False)])
        self.assertEqual([m["text"] for m in parked.waiting(self.root)], ["Held"])


if __name__ == "__main__":
    unittest.main()
