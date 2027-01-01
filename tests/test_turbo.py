"""Turbo: a program's weekly pace, and what turbo does for its projects while the week runs behind it."""
import io
import json
import os
import threading
from contextlib import redirect_stdout
import time
import unittest
import urllib.parse
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from colony import (bench, board, console, consult, context, hand, intelligence, jobs, mail, monitor, notices, outbox, pool,
                    providers, reminders, selection, supply, supports, throttle, tokens, turbo, usage, work)
from tests.test_board import ROADMAP, BoardBase

DAY, HOUR = turbo.DAY, turbo.HOUR
REAL_STALE = console.stale
REAL_AUTO, REAL_BACKGROUND = consult.auto, turbo.background


def reading(used, day, now, at_ago=0):
    """A weekly reading `day` days into its window, taken `at_ago` seconds before now."""
    return {"at": now - at_ago, "windows": {"weekly": {"used": used, "resets_at": now + turbo.WEEK - day * DAY}}}


class PaceTest(unittest.TestCase):
    now = 1_800_000_000.0

    def test_no_turbo_in_the_first_48_hours(self):
        for elapsed in (0, 0.5, 1, 2 - 1 / DAY):
            p = turbo.pace(reading(0, elapsed, self.now), self.now, on=True)
            self.assertFalse(p["on"])
            self.assertAlmostEqual(p["expected"], elapsed / 7 * 100)
            self.assertIn("first two days", p["why"])
        self.assertTrue(turbo.pace(reading(0, 2, self.now), self.now)["on"])

    def test_the_threshold_falls_each_day_and_catching_up_turns_it_off(self):
        for elapsed, threshold in ((2, 12), (3, 9), (4, 6), (5, 3)):
            with self.subTest(day=elapsed + 1):
                exp = turbo.expected(self.now + (7 - elapsed) * DAY, self.now)
                for used, was, on in ((exp - threshold, False, True),
                                      (exp - threshold + 0.1, False, False),
                                      (exp - threshold + 0.1, True, True),
                                      (exp - 0.1, True, True), (exp, True, False)):
                    got = turbo.pace(reading(used, elapsed, self.now), self.now, on=was)
                    self.assertEqual((got["day"], got["threshold"], got["on"]), (elapsed + 1, threshold, on))

    def test_far_ahead_says_ahead_of_pace_with_the_gap(self):
        exp = turbo.expected(self.now + 3 * DAY, self.now)                    # day 4 of 7
        why = lambda used: turbo.pace(reading(used, 4, self.now), self.now)["why"]
        self.assertEqual(why(exp + 40), f"{40:.0f} points ahead of pace", "Codex at 99% with 46% expected read 'on pace'")
        self.assertEqual(why(exp + 5), "5 points ahead of pace")
        self.assertEqual(why(exp + 4.9), "on pace", "within 5 points either side is on pace")
        self.assertEqual(why(exp), "on pace")
        self.assertEqual(why(exp - 3), "less than 6 points behind pace")

    def test_a_week_cut_back_partway_is_judged_from_the_cut(self):
        """Dec 9: Claude's week, reset Monday evening with Friday's reset unchanged, read 11 points behind at 57% when,
        from the reset, it was 16 ahead and on course to run out a day early."""
        resets = self.now + 53 * HOUR
        cut = (resets - 90 * HOUR, 0)                                          # 37 hours ago, from 0%
        now57 = {"at": self.now, "windows": {"weekly": {"used": 57, "resets_at": resets}}}
        whole = turbo.pace(now57, self.now)
        self.assertTrue(whole["on"] and round(whole["expected"]) == 68, "judged from a week back, it reads behind")
        p = turbo.pace(now57, self.now, began=cut)
        self.assertEqual(round(p["expected"]), 41)
        self.assertEqual((p["day"], p["threshold"]), (3, 12))
        self.assertFalse(p["on"])
        self.assertEqual(p["why"], "16 points ahead of pace")
        early = turbo.pace(reading(0, 7 - 80 / 24, resets - 80 * HOUR), resets - 80 * HOUR, began=cut)
        self.assertAlmostEqual(early["expected"], 100 * 10 / 90)
        self.assertFalse(early["on"], "it waits in proportion: 10h in, no action yet")
        later = turbo.pace(reading(0, 7 - 60 / 24, resets - 60 * HOUR), resets - 60 * HOUR, began=cut)
        self.assertTrue(later["on"], "30h into a 90h week, it judges")
        self.assertEqual(turbo.expected(resets, self.now, began=(resets - 9 * DAY, 0)), turbo.expected(resets, self.now),
                         "a start before this week's is this week's")

    def test_expected_use_reaches_100_percent_at_reset(self):
        resets = self.now + 2 * DAY
        self.assertAlmostEqual(turbo.expected(resets, resets - HOUR), 100 * 167 / 168)
        self.assertAlmostEqual(turbo.expected(resets, resets - 60), 100 * (turbo.WEEK - 60) / turbo.WEEK)
        self.assertEqual(turbo.expected(resets, resets), 100)
        self.assertAlmostEqual(turbo.expected(resets, resets - 2 * DAY), 100 * 5 / 7)
        line = [turbo.expected(resets, resets - h * HOUR) for h in range(48, 0, -1)]
        self.assertEqual(line, sorted(line), "rising through the final two days to the target")
        six_left = reading(0, 7 - 0.25, self.now)                             # six hours before the reset
        exp = turbo.pace(six_left, self.now)["expected"]
        self.assertAlmostEqual(exp, 100 * (turbo.WEEK - 6 * HOUR) / turbo.WEEK)
        self.assertTrue(turbo.pace(dict(six_left, windows={"weekly": dict(six_left["windows"]["weekly"], used=exp - 6)}),
                                   self.now)["on"], "behind in the final hours: on")

    def test_a_missing_or_old_reading_keeps_it_off(self):
        for r in (None, {"at": self.now, "windows": {}}, {"windows": {"weekly": {"used": 1, "resets_at": self.now + DAY}}},
                  {"at": self.now, "windows": {"5-hour": {"used": 1, "resets_at": self.now + HOUR}}},
                  {"at": self.now, "windows": {"weekly": {"used": 1, "resets_at": None}}}):
            self.assertFalse(turbo.pace(r, self.now, on=True)["on"], r)
        old = turbo.pace(reading(0, 4, self.now, at_ago=turbo.STALE + 1), self.now, on=True)
        self.assertFalse(old["on"], "an old reading: off, even mid-turbo")
        self.assertIn("no usage reading in the last 12 hours", old["why"])
        self.assertTrue(turbo.pace(reading(0, 4, self.now, at_ago=11 * HOUR), self.now)["on"],
                        "a reading from last night still counts: Claude's ages while no console of its runs")
        self.assertTrue(turbo.pace(reading(0, 4, self.now, at_ago=turbo.STALE - 60), self.now)["on"])
        self.assertFalse(turbo.pace(reading(0, 7.5, self.now), self.now, on=True)["on"],
                         "the week turned over since the reading: off until a fresh one")

    def test_the_note_comes_at_once_then_daily_and_every_six_hours_in_the_final_two_days(self):
        far, near = self.now + 4 * DAY, self.now + 2 * DAY
        self.assertTrue(turbo.due(None, self.now, far), "at once")
        self.assertFalse(turbo.due(self.now - 23 * HOUR, self.now, far))
        self.assertTrue(turbo.due(self.now - DAY, self.now, far), "then daily")
        self.assertFalse(turbo.due(self.now - 5 * HOUR, self.now, near))
        self.assertTrue(turbo.due(self.now - 6 * HOUR, self.now, near), "every six hours in the final two days")
        self.assertFalse(turbo.due(self.now - 6 * HOUR, self.now, near + HOUR), "two days and an hour out: still daily")

    def test_a_last_stretch_aims_toward_100_percent_at_the_reset_by_its_recent_rate(self):
        self.assertEqual(turbo.margin(DAY), 2.5)
        self.assertAlmostEqual(turbo.margin(HOUR), 2.5 / 24)
        self.assertEqual(turbo.margin(60), 0.1, "never quite nothing: readings are whole points")
        hour_left = reading(95, 7 - 1 / 24, self.now)
        self.assertFalse(turbo.pace(hour_left, self.now)["on"], "the old band: 95% an hour out is within 5 of 99")
        p = turbo.pace(hour_left, self.now, per_hour=1)
        self.assertTrue(p["on"], "on course for 96% by the reset: 4 points the week would lose")
        self.assertEqual((p["forecast"], p["hold"], p["stretch"]), (96, False, True))
        self.assertTrue(turbo.pace(reading(99, 7 - 10 / 1440, self.now), self.now, per_hour=3)["on"],
                        "ten minutes out at 99%: half a point still to use")
        five_left = lambda used: reading(used, 7 - 5 / 24, self.now)
        off = turbo.pace(five_left(97), self.now, per_hour=0.6)
        self.assertFalse(off["on"], "on course for 100%: nothing to add")
        self.assertEqual(off["why"], "on course for 100% by its reset")
        on = turbo.pace(five_left(97), self.now, on=True, per_hour=0.6)
        self.assertTrue(on["on"] and not on["hold"], "once on in the last stretch, on to the reset")
        fast = turbo.pace(five_left(90), self.now, on=True, per_hour=4)
        self.assertTrue(fast["on"] and fast["hold"], "it would run out hours early: on, but waking no new work")
        self.assertEqual(fast["why"], "it would run out before its reset")
        edge = turbo.pace(reading(99, 7 - 20 / 1440, self.now), self.now, on=True, per_hour=6)
        self.assertFalse(edge["hold"], "running out within the last 15 minutes is the aim, not a risk")
        self.assertNotIn("forecast", turbo.pace(five_left(90), self.now, per_hour=None), "no rate: the band as before")
        self.assertNotIn("forecast", turbo.pace(reading(50, 5, self.now), self.now, per_hour=1), "two days out: the band")

    def test_in_the_last_stretch_an_idle_project_hears_every_hour(self):
        resets = self.now + 20 * HOUR
        self.assertFalse(turbo.due(self.now - 50 * 60, self.now, resets))
        self.assertTrue(turbo.due(self.now - HOUR, self.now, resets))
        text = turbo.note("Claude Code", resets, deeper=True, stretch=True)
        for words in ("last stretch", "start your next approved items now", "each in its own worktree",
                      "a project kept to one item at a time stays so", "carries on as ordinary work after the reset"):
            self.assertIn(words, text)
        self.assertNotIn("upkeep", text, "one project a week is offered the small job, not each")
        self.assertIn("one small upkeep job instead", turbo.note("Claude Code", resets, deeper=True, stretch=True, upkeep=True))
        self.assertNotIn("last stretch", turbo.note("Claude Code", resets, deeper=False, research="x", stretch=True),
                         "a project that ticked only research starts no items")

    def test_stronger_models_raise_the_balance_two_positions_never_past_intelligence(self):
        self.assertEqual([turbo.raised(b) for b in range(7)], [0, 0, 0, 1, 2, 3, 4])
        self.assertEqual(turbo.raised("3"), 1)
        with self.assertRaises(ValueError):
            turbo.raised(7)


class TurboBase(BoardBase):
    def setUp(self):
        super().setUp()
        # these tests drive stronger models as a project that ticked them; untouched, they are off (rule u767c5a27,
        # TurboTest.test_stronger_models_are_off_unless_the_person_ticks_them)
        for d in (board.TURBO, board.PROJECT_PACE):
            p = patch.dict(d, {"turbo_models": True})
            p.start()
            self.addCleanup(p.stop)
        env = patch.dict(os.environ, {"CODEX_HOME": str(Path(self.tmp.name) / "codex")})   # no one's real Codex readings
        env.start()
        self.addCleanup(env.stop)
        board.track(self.root)
        self.now = time.time()
        self.resets = self.now + 3 * DAY                                     # day 4 of the week
        self.readings = {}
        self.read_at(self.now)
        self.patch(usage, "reading", lambda key: self.readings.get(key))
        self.state, self.keys = {"state": "idle", "lines": []}, []
        self.patch(console, "snapshot", lambda root, lines=6, name=None: dict(self.state))
        self.patch(console, "drafting", lambda name: False)
        self.patch(console, "attached", lambda name: False)
        self.patch(console, "stale", lambda root, name=None, label=None: None)
        self.patch(console, "type_into", lambda name, text: self.keys.append(text) or True)
        self.patch(console, "press", lambda name, keys: self.keys.append(keys))
        # Research advice: never a real model here; the consultant pick is fixed, and it runs inline unless a test says so.
        self.consulted = []
        self.answer = {"text": "Seed libraries keep germination records by variety: a week reading them could set R3's "
                               "reminder defaults from data rather than guesses.", "cost": 0.42, "usage": {}, "error": None}

        def ask(brief, model, effort, project, price=None):
            self.consulted.append(dict(brief=brief, model=model, effort=effort, project=project))
            return dict(self.answer)
        for p in providers.PROVIDERS.values():
            self.patch(p, "consult", ask)
        self.patch(consult, "auto", lambda key: ("claude-opus-5-5", "max", "the ceiling, at its best effort"))
        self.patch(turbo, "background", lambda fn, *args: fn(*args))
        self.addCleanup(turbo._advising.clear)

    def patch(self, obj, name, value):
        p = patch.object(obj, name, value)
        p.start()
        self.addCleanup(p.stop)

    def read_at(self, t, used=20):
        """Claude Code's weekly reading, taken at t, in this test's week (far behind at 20%)."""
        self.readings["claude"] = {"at": t, "windows": {"weekly": {"used": used, "resets_at": self.resets}}}

    def turbo_notes(self):
        return [n for n in board.notes(self.root) if n["author"] == "colony" and "spare capacity" in n["text"]]

    def advice_notes(self):
        return [n for n in board.notes(self.root) if n["author"] == "suggestion" and n.get("kind") == "advice"]

    def mine(self):
        return ((turbo.load().get("claude") or {}).get("projects") or {}).get(str(self.root), {})



class TurboTest(TurboBase):
    def test_stronger_models_are_off_unless_the_person_ticks_them(self):
        # Dec 17, the person's word: a week's room is used by more of the approved work, never by dearer models
        for d in (board.TURBO, board.PROJECT_PACE):
            patch.dict(d, {"turbo_models": False}).start()
        self.addCleanup(patch.stopall)
        self.assertFalse(turbo.options(self.root)["turbo_models"])
        self.assertNotIn("models", turbo.wanted(self.root), "queued work: going deeper, no stronger models")
        self.assertIn(("claude", "on"), turbo.tick(self.now))
        self.assertEqual(self.mine().get("boost") or {}, {}, "no seat raised")
        board.project_settings(self.root, {"turbo_models": "on"})
        self.assertTrue(turbo.wanted(self.root).get("models"), "theirs to tick")

    def test_only_projects_with_queued_work_or_research_are_turned_up(self):
        self.assertTrue(turbo.queued(self.root))
        self.assertEqual(turbo.wanted(self.root), {"models": True, "deeper": True})
        (self.root / "ROADMAP.md").write_text("# Roadmap\n\n## M1 — v1\n\n- [x] R1 add plants\n- [?] R2 water log\n\n"
                                              "### Later\n\n- [ ] R7 frost alerts\n\n## M2 — Later polish\n\n- [ ] R5 themes\n\n"
                                              "## Ideas\n\n- [ ] R8 a plant swap\n\n## Later\n\n- [ ] R3 reminders\n- [~] R4 sharing\n")
        self.assertFalse(turbo.queued(self.root), "done, for the person's eye, Later, or under no version: nothing queued")
        self.assertEqual(turbo.wanted(self.root), {})
        with patch.object(board, "roadmap", lambda root: {"milestones": [{"id": "M1", "title": "v1", "items": [
                {"id": "R6", "state": "todo", "owner": "/elsewhere/the-lead", "after": [], "milestone": "M1"}]}]}):
            self.assertFalse(turbo.queued(self.root), "another member's item isn't this agent's queued work")
        (self.root / "ROADMAP.md").write_text(ROADMAP)
        from colony import lead
        me = str(self.root.resolve())
        group = dict(id="g1", canonical=me, members=[me], lead=me, generation=0, owners={}, assignments={},
                     checkpoints=[{"id": "M1-R1", "state": "active", "items": ["R1"]}], active_checkpoint="M1-R1",
                     goals={}, paused=False)
        with patch.object(lead, "read_group", lambda root: dict(group)):
            self.assertFalse(turbo.queued(self.root), "a version under way: only its items are agreed, and R1 is done")
            group["checkpoints"][0]["items"] = ["R2"]
            self.assertTrue(turbo.queued(self.root))
            (self.root / "ROADMAP.md").write_text("# Roadmap\n\n## Going live\n\n- [~] R2 water log\n")
            self.assertTrue(turbo.queued(self.root), "a version names its items: under no M-number, still agreed")
            group["checkpoints"][0]["items"] = ["R1"]
            self.assertFalse(turbo.queued(self.root), "nor does the heading admit an item the version leaves out")
        (self.root / "ROADMAP.md").write_text(ROADMAP.replace("- [~] R2", "- [x] R2").replace("- [ ] R3", "- [x] R3"))
        board.project_settings(self.root, {"turbo_research": "on"})
        self.assertEqual(turbo.wanted(self.root), {}, "research ticked, but no topic: nothing to do")
        board.project_settings(self.root, {"turbo_topic": "companion planting"})
        self.assertEqual(turbo.wanted(self.root), {"models": True, "research": "companion planting"})
        (self.root / "ROADMAP.md").write_text(ROADMAP)
        for k in ("turbo_models", "turbo_deeper", "turbo_research"):
            board.project_settings(self.root, {k: "off"})
        self.assertEqual(turbo.wanted(self.root), {}, "every box unticked: turned off")
        self.assertEqual(turbo.tick(self.now), [("claude", "on")])
        self.assertEqual(self.turbo_notes(), [])
        self.assertEqual(self.consulted, [], "nothing turned up: no research advice either")

    def test_a_project_led_on_another_program_is_turned_up_where_its_builds_go(self):
        from colony import hand, pool
        codex = providers.get("codex")
        self.patch(providers, "of", lambda root: codex)                       # its agent runs on Codex
        self.patch(hand, "caught", lambda prov, root=None: True)
        goes = {"program": "codex"}
        self.patch(pool, "choose", lambda root, tier, now=None: dict(goes))
        self.assertEqual(turbo.tick(self.now), [("claude", "on")], "its builds stay on Codex: Claude's turbo leaves it be")
        self.assertEqual(self.turbo_notes(), [])
        goes["program"] = "claude"
        self.read_at(self.now + 60)
        self.assertIn((self.root, "noted"), turbo.tick(self.now + 60))
        [n] = self.turbo_notes()
        self.assertIn("Claude Code has spare capacity this week", n["text"])
        self.assertIn("You stay on Codex; the builds you start go to Claude Code now", n["text"])
        self.assertNotIn("boost", self.mine(), "its agent runs on Codex: no stronger Claude models for its seats")
        self.assertIn("(on Codex, its builds here): going deeper", turbo.report(self.now + 60))
        self.assertIn("Turbo is on for Claude Code", turbo.project_line(self.root))

    def test_a_pending_cross_provider_note_is_withdrawn_when_builds_return_home(self):
        from colony import hand, pool
        self.patch(providers, "of", lambda root: providers.get("claude"))
        self.patch(hand, "caught", lambda prov, root=None: True)
        self.readings["codex"] = self.readings.pop("claude")
        goes = {"program": "codex"}
        self.patch(pool, "choose", lambda root, tier, now=None: dict(goes))
        with patch.object(console, "type_into", return_value=False):
            self.assertIn((self.root, "noted"), turbo.tick(self.now))
        [note] = self.turbo_notes()
        self.assertTrue(turbo.unheard(self.root, note["id"]))

        goes["program"] = "claude"
        turbo.tick(self.now + 60)
        self.assertTrue(turbo.load()["codex"]["on"], "the provider itself is still in turbo")
        self.assertFalse(turbo.unheard(self.root, note["id"]))
        self.assertNotIn(note["id"], [row["id"] for row in board.open_notes(self.root)])

        goes["program"] = "codex"
        self.assertIn((self.root, "noted"), turbo.tick(self.now + 120))
        self.assertEqual(self.keys, [turbo.NUDGE])

    def test_a_codex_led_project_with_queued_work_counts_for_claudes_week_where_its_builds_go(self):
        # R202, Nov 27: Claude's last day at 95% with turbo on, and the projects with work queued led on Codex, whose
        # helper starts colony couldn't catch; now it does, with nothing patched to say so
        from colony import pool
        codex = providers.get("codex")
        self.patch(providers, "of", lambda root: codex)
        goes = {"program": "codex"}
        self.patch(pool, "choose", lambda root, tier, now=None: dict(goes))
        self.assertFalse(turbo.builds_here(self.root, "claude", self.now), "its builds stay on Codex")
        goes["program"] = "claude"
        self.assertTrue(turbo.builds_here(self.root, "claude", self.now))
        self.assertIn((self.root, True), turbo.turned([self.root], "claude", self.now), "counted for Claude's week")
        self.assertIn((self.root, "noted"), turbo.tick(self.now))
        [n] = self.turbo_notes()
        self.assertIn("You stay on Codex; the builds you start go to Claude Code now", n["text"])

    def test_an_idle_project_hears_at_once_then_daily_then_every_six_hours(self):
        board.project_settings(self.root, {"turbo_research": "on", "turbo_topic": "companion planting"})
        self.assertIn((self.root, "noted"), turbo.tick(self.now))
        [n] = self.turbo_notes()
        self.assertTrue(n.get("quiet"), "quiet: only turbo, at a moment it checked, ever types it in")
        for words in ("Claude Code has spare capacity this week, until it resets", "Finish or continue your current item first",
                      "never instead of it", "changes no item's scope", "each committing only its own paths",
                      "Nothing outside the agreed scope; Later still waits for the person", "companion planting",
                      "read-only helper", "under research/", "Safety: Internet sources",
                      "If there's nothing worth doing, run `colony turbo --nothing` and stop."):
            self.assertIn(words, n["text"])
        self.assertEqual(self.keys, [turbo.NUDGE], "turbo wakes it, there and then")
        monitor.Watcher().mail()
        self.assertEqual(self.keys, [turbo.NUDGE], "and nothing types it in later")
        self.read_at(self.now + 2 * HOUR)
        turbo.tick(self.now + 2 * HOUR)
        self.assertEqual(len(self.turbo_notes()), 1, "not again within the day")
        self.read_at(self.now + DAY)
        turbo.tick(self.now + DAY)
        self.assertEqual(len(self.turbo_notes()), 1, "the last one hasn't reached it yet: none piles up behind it")
        self.assertEqual(self.keys, [turbo.NUDGE], "nor is it woken again for it")
        board.delivered(self.root, [n])
        turbo.tick(self.now + DAY)
        self.assertEqual(len(self.turbo_notes()), 2, "a day on, once more")
        for t, count in ((self.now + DAY + 5 * HOUR, 2), (self.now + DAY + 6 * HOUR, 3)):
            board.delivered(self.root, self.turbo_notes())
            self.read_at(t)
            turbo.tick(t)
            self.assertEqual(len(self.turbo_notes()), count, "in the final two days, every six hours")

    def test_a_note_that_never_reached_its_project_is_withdrawn_when_turbo_ends(self):
        turbo.tick(self.now)
        [n] = self.turbo_notes()
        self.read_at(self.now + 60, used=80)                                    # caught up
        self.assertEqual(turbo.tick(self.now + 60), [("claude", "off")])
        self.assertTrue(next(x for x in board.notes(self.root) if x["id"] == n["id"])["addressed_at"])
        self.assertNotIn(n["id"], [x["id"] for x in board.open_notes(self.root)], "it never wakes anyone after turbo")

    def test_a_project_that_heard_turbo_is_told_to_return_to_its_usual_posture_when_it_ends(self):
        from colony import usage
        turbo.tick(self.now)
        [n] = self.turbo_notes()
        board.delivered(self.root, [n])                                         # it heard, and went wild
        self.read_at(self.now + 60, used=99)                                    # it maxed: the safe pause holds it
        usage.folder().mkdir(parents=True, exist_ok=True)
        (usage.folder() / "paused.json").write_text(json.dumps({str(self.root): {
            "provider": "claude", "window": "weekly", "resets_at": self.now + 120}}))
        self.assertEqual(turbo.tick(self.now + 60), [("claude", "off")])
        [calm] = [x for x in board.open_notes(self.root) if x.get("kind") == "turbo-end"]
        self.assertTrue(calm.get("quiet"), "it wakes nothing: it reaches the agent on its next turn")
        self.assertIn("usual posture", calm["text"])
        self.assertIn("supersedes turbo's note", calm["text"])
        turbo.tick(self.now + 90)
        self.assertEqual(len([x for x in board.notes(self.root) if x.get("kind") == "turbo-end"]), 1, "told once")
        self.read_at(self.now + 180, used=0)                                    # the week resets: it wakes
        with patch("time.time", return_value=self.now + 180):
            usage.check()
        [back] = [x for x in board.open_notes(self.root) if x.get("kind") == "resume"]
        self.assertIn("turbo is over, and its note says how to go on", back["text"])

    def test_a_week_the_person_resets_once_used_up_turns_its_projects_up_now_hourly(self):
        # Nov 24: Codex's week was marked for the person's reset and every build went there, but its own projects,
        # far ahead of pace with two days to go, were not turned up
        self.read_at(self.now, used=85)                                       # 30 points ahead of pace, day 4
        pool.mark_early("claude", now=self.now)
        self.assertEqual(turbo.tick(self.now)[0], ("claude", "on"))
        self.assertIn("turbo on, its week to be used up for the person's reset", turbo.line("claude", self.now))
        [n] = self.turbo_notes()
        self.assertIn("until the person resets it, as soon as it is used up", n["text"])
        self.assertIn("start your next approved items now", n["text"])
        board.delivered(self.root, [n])
        self.read_at(self.now + HOUR, used=87)
        turbo.tick(self.now + HOUR)
        self.assertEqual(len(self.turbo_notes()), 2, "an hour on, idle again: told again, three days from its reset")
        self.resets = self.now + 2 * HOUR + turbo.WEEK                        # a new week begins
        self.read_at(self.now + 2 * HOUR, used=2)
        self.assertEqual(turbo.tick(self.now + 2 * HOUR), [("claude", "off")])
        self.assertFalse(pool.early("claude", self.now + 2 * HOUR))

    def test_a_last_stretch_runs_to_the_reset_and_what_it_started_carries_on(self):
        self.resets = self.now + 10 * HOUR
        self.read_at(self.now, used=90)
        self.patch(turbo, "rate", lambda key, now: 0.5)                       # on course for 95%
        self.assertEqual(turbo.tick(self.now)[0], ("claude", "on"))
        [n] = self.turbo_notes()
        self.assertIn("start your next approved items now", n["text"])
        self.assertIn("one small upkeep job instead", n["text"])
        self.assertEqual(turbo.load()["claude"]["upkeep"], str(self.root), "the one project offered it this week")
        board.delivered(self.root, [n])
        self.read_at(self.now + HOUR, used=92)
        turbo.tick(self.now + HOUR)
        self.assertEqual(len(self.turbo_notes()), 2, "an hour on, idle again: told again")
        board.delivered(self.root, self.turbo_notes())
        self.patch(turbo, "rate", lambda key, now: 10)                        # it would run out hours early
        self.read_at(self.now + 2 * HOUR, used=93)
        turbo.tick(self.now + 2 * HOUR)
        self.assertEqual(len(self.turbo_notes()), 2, "holding: no new work woken")
        self.assertTrue(turbo.load()["claude"]["on"], "but turbo stays on: what runs, runs")
        self.patch(turbo, "rate", lambda key, now: 0.2)                       # the hold works: its recent rate falls
        self.read_at(self.now + 4 * HOUR, used=94)
        turbo.tick(self.now + 4 * HOUR)
        self.assertTrue(turbo.load()["claude"]["hold"], "once on course to run out, it holds to the reset")
        self.assertEqual(len(self.turbo_notes()), 2, "still no new work woken")
        self.patch(turbo, "rate", lambda key, now: 1)
        self.read_at(self.resets + 60, used=99)
        self.assertEqual(turbo.tick(self.resets + 60), [("claude", "off")])
        [end] = [x for x in board.open_notes(self.root) if x.get("kind") == "turbo-end"]
        self.assertIn("week has turned over", end["text"])
        self.assertIn("carry each on at its agreed depth", end["text"])
        self.assertNotIn("usual posture", end["text"], "at a reset the usage isn't gone: a new week begins")

    def test_a_note_still_waiting_is_let_go_once_the_person_is_needed_or_its_console_stops(self):
        started = []
        self.patch(console, "ensure", lambda root, name=None, label=None: started.append(root))
        with patch.object(console, "type_into", lambda name, text: False):    # someone began typing just then
            turbo.tick(self.now)
        [n] = self.turbo_notes()
        gate = board.add_gate(self.root, "Which pot for the water log?", item="R2")   # its only startable item
        board.record_ask(self.root, "turn-2", "Shall I start on reminders?")   # its turn ends asking the person
        monitor.Watcher().mail()
        self.assertEqual(self.keys, [], "a quiet note: nothing types it in over their question")
        self.read_at(self.now + 60)
        turbo.tick(self.now + 60)
        self.assertTrue(next(x for x in board.notes(self.root) if x["id"] == n["id"])["addressed_at"], "let go")
        board.answer_asks(self.root, "test")
        board.clear_gate(self.root, gate["id"])
        self.read_at(self.now + 120)
        turbo.tick(self.now + 120)
        [m] = [x for x in self.turbo_notes() if not x["addressed_at"]]
        self.assertEqual(self.keys, [turbo.NUDGE], "it hears once nothing waits on the person")
        self.state = {"state": "off", "lines": []}                               # say it never got there, and stopped
        self.read_at(self.now + 180)
        turbo.tick(self.now + 180)
        self.assertTrue(next(x for x in board.notes(self.root) if x["id"] == m["id"])["addressed_at"])
        monitor.Watcher().mail()
        self.assertEqual(started, [], "a stopped console stays stopped")

    def test_a_waking_that_met_a_draft_is_tried_again_once_the_box_is_clear_and_only_once(self):
        with patch.object(console, "type_into", lambda name, text: False):    # a draft was there
            turbo.tick(self.now)
        self.assertEqual((len(self.turbo_notes()), self.keys), (1, []))
        self.read_at(self.now + 60)
        turbo.tick(self.now + 60)
        self.assertEqual(self.keys, [turbo.NUDGE], "the box is clear: woken now")
        self.read_at(self.now + 120)
        turbo.tick(self.now + 120)
        self.assertEqual(self.keys, [turbo.NUDGE], "once, even if its hooks never hand the note over")
        self.assertEqual(len(self.turbo_notes()), 1)

    def test_an_agent_that_finds_nothing_worth_doing_hears_no_more_until_its_roadmap_changes_shape(self):
        turbo.tick(self.now)
        [n] = self.turbo_notes()
        board.delivered(self.root, [n])
        r = self.cli("turbo", "--nothing")                                    # its answer, run in its own folder
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(next(x for x in board.notes(self.root) if x["id"] == n["id"])["addressed_at"], "the note is answered")
        (self.root / "ROADMAP.md").write_text(ROADMAP.replace("A tool for my plants.", "A tool for my plants and herbs.")
                                              .replace("- [ ] R3 reminders", "- [ ] R3 reminders\n  by first frost dates"))
        for t in (self.now + DAY, self.now + DAY + 6 * HOUR, self.now + DAY + 12 * HOUR):  # daily, then every six hours
            self.read_at(t)
            turbo.tick(t)
        self.assertEqual(len(self.turbo_notes()), 1, "no note while its roadmap keeps its shape, rewording aside")
        self.assertEqual(self.keys, [turbo.NUDGE], "nor is it woken")
        self.assertIn("plants: stronger models, going deeper; it found nothing worth doing (", turbo.report(self.now + DAY))
        self.assertIn("its agent found nothing worth doing, so no note until its roadmap changes", turbo.project_line(self.root))
        (self.root / "ROADMAP.md").write_text(ROADMAP + "- [ ] R4 seed swaps\n")
        self.read_at(self.now + DAY + 18 * HOUR)
        turbo.tick(self.now + DAY + 18 * HOUR)
        self.assertEqual(len(self.turbo_notes()), 2, "its roadmap changed shape: it hears again")
        self.assertEqual(self.keys, [turbo.NUDGE, turbo.NUDGE])
        board.delivered(self.root, self.turbo_notes())
        turbo.nothing(self.root)
        self.read_at(self.now + 2 * DAY)
        turbo.tick(self.now + 2 * DAY)
        self.assertEqual(len(self.turbo_notes()), 2, "nothing again, for the new shape")
        board.project_settings(self.root, {"turbo_research": "on", "turbo_topic": "companion planting"})
        self.read_at(self.now + 2 * DAY + 6 * HOUR)
        turbo.tick(self.now + 2 * DAY + 6 * HOUR)
        self.assertEqual(len(self.turbo_notes()), 3, "a research topic the person typed is new work: it hears it")
        self.assertIn("companion planting", self.turbo_notes()[-1]["text"])

    def test_it_never_interrupts_work_in_progress(self):
        started = []
        self.patch(console, "ensure", lambda root, name=None, label=None: started.append(root))
        for snap, drafting, attached, why in (({"state": "working"}, False, False, "working"),
                                              ({"state": "idle"}, True, False, "a draft in its box"),
                                              ({"state": "idle"}, False, True, "someone has it open"),
                                              ({"state": "idle", "scrolled": True}, False, False, "scrolled up: can't tell"),
                                              ({"state": "needs you"}, False, False, "a question on its screen"),
                                              ({"state": "off"}, False, False, "not running: turbo starts nothing")):
            self.state = dict(snap, lines=[])
            with patch.object(console, "drafting", lambda n: drafting), patch.object(console, "attached", lambda n: attached), \
                    patch.object(providers.get("claude"), "choice", lambda screen: None, create=True), \
                    patch.object(console, "screen", lambda name: ""), redirect_stdout(io.StringIO()):
                turbo.tick(self.now)
                monitor.Watcher().mail()
            self.assertEqual(self.turbo_notes(), [], why)
            self.assertEqual(self.keys, [], why)
        self.assertEqual(started, [], "nothing was started for turbo")
        self.state = {"state": "idle", "lines": []}
        turbo.tick(self.now)
        self.assertEqual(len(self.turbo_notes()), 1, "idle and untouched: now")
        self.assertEqual(self.keys, [turbo.NUDGE])

    def test_it_never_wakes_a_project_whose_approved_work_all_waits_on_the_person(self):
        from colony import continuation, lead, progress

        def nothing(why):
            done = turbo.tick(self.now)
            self.assertFalse([x for x in done if x[0] == self.root], why)
            self.assertEqual(self.turbo_notes(), [], why)
            self.assertNotIn("boost", self.mine(), f"{why}: no model change either")
            self.assertEqual(self.consulted, [], f"{why}: nor research advice")
            monitor.Watcher().mail()
            self.assertEqual(self.keys, [], why)
        gate = board.add_gate(self.root, "Which pot for the water log?", item="R2")   # R2: its one startable item
        nothing("an open gate on its only startable work")
        board.record_ask(self.root, "turn-1", "Shall I start on reminders?")
        nothing("a question to the person, and nothing else free")
        board.answer_asks(self.root, "test")
        (self.root / "ROADMAP.md").write_text(ROADMAP.replace("- [x] R1", "- [?] R1"))
        nothing("an item waiting for their eye, and nothing else free")
        board.clear_gate(self.root, gate["id"])
        (self.root / "ROADMAP.md").write_text(ROADMAP)
        usage.folder().mkdir(parents=True, exist_ok=True)
        (usage.folder() / "paused.json").write_text(json.dumps({str(self.root): {"provider": "claude", "window": "weekly"}}))
        nothing("paused at a usage limit")
        (usage.folder() / "paused.json").write_text("{}")
        me = str(self.root.resolve())
        group = dict(id="g1", canonical=me, members=[me], lead=me, generation=0, owners={}, assignments={},
                     checkpoints=[], goals={}, paused=False)
        with patch.object(lead, "read_group", lambda root: dict(group)), patch.object(continuation, "status", lambda root: {}):
            for hold in ("person paused", "version waiting for human review", "lead handoff", "context refresh",
                         "helper assignment delivered", "waiting for an assigned helper or predecessor"):
                with patch.object(progress, "hold", lambda root, member: hold):
                    nothing(hold)
            with patch.object(progress, "hold", lambda root, member: "no bounded version selected"):
                with patch.object(continuation, "status", lambda root: {"manual_stop": True}):
                    nothing("the person stopped its continuation")
                group["checkpoints"] = [{"id": "M1", "state": "accepted", "items": ["R1"]}]
                nothing("a finished version alone does not authorize starting the next")
                self.assertIn("R2 in progress without an active checkpoint", turbo.held(self.root))
                with patch.object(continuation, "status", return_value={"native_stop": True}):
                    self.assertEqual(turbo.held(self.root), "its continuation is stopped")
                group["checkpoints"].append({"id": "M2", "state": "planned", "items": ["R2"]})
                self.assertEqual(turbo.held(self.root), "no bounded version selected")
                group["checkpoints"] = []
                self.assertIn((self.root, "noted"), turbo.tick(self.now),
                              "a project not working in versions: no version is its everyday state")
        self.assertEqual(self.keys, [turbo.NUDGE], "nothing in their hands: now it hears")

    def test_a_wait_on_the_person_holds_only_its_own_item(self):
        # R227: one wait on the person left the whole project at rest; most of ~300 idle hours, Nov 15 - Dec 5
        (self.root / "ROADMAP.md").write_text(ROADMAP.replace("- [x] R1", "- [?] R1"))     # R1 at their try; R2 free
        board.record_ask(self.root, "turn-1", "Shall I start on reminders?")
        self.assertIsNone(turbo.held(self.root), "R2 is held by neither")
        self.assertIn((self.root, "noted"), turbo.tick(self.now))
        [n] = self.turbo_notes()
        self.assertIn('Waiting on the person: your question "Shall I start on reminders?"; R1 at their try. '
                      "Build nothing that rests on those.", n["text"])
        self.assertEqual(self.keys, [turbo.NUDGE], "turned up, and woken for it")
        self.assertTrue(board.asks(self.root), "the question stays on their list")
        gate = board.add_gate(self.root, "Which pot for the water log?", item="R2")
        self.assertEqual(turbo.held(self.root), "waiting on the person", "R2 behind its gate, R1 at their try: none free")
        board.clear_gate(self.root, gate["id"])
        self.assertIsNone(turbo.held(self.root))
        board.said(self.root, "About that question: let me think.")
        self.assertEqual(turbo.held(self.root), "waiting on the person", "they're talking it over with it: theirs")
        (self.root / ".board" / "said.jsonl").unlink()
        found = (["Allow this command?"], ["Yes", "No"], None)
        with patch.object(providers.get("claude"), "choice", lambda screen: found, create=True), \
                patch.object(console, "screen", lambda name: ""):
            self.assertEqual(turbo.held(self.root, {"state": "needs you", "lines": []}), "waiting on the person",
                             "a choice drawn on its screen holds everything: typing in would answer it")

    def test_a_gate_on_one_checkpoint_item_leaves_independent_approved_work_free(self):
        from colony import lead, progress
        me = str(self.root.resolve())
        helper = self.root.parent / "helper"
        helper.mkdir()
        group = dict(id="g1", canonical=me, members=[me, str(helper)], lead=me,
                     generation=0, owners={}, assignments={}, goals={}, paused=False, active_checkpoint="M1",
                     checkpoints=[{"id": "M1", "state": "active", "items": ["R1", "R2"]}])
        plan = self.root / "ROADMAP.md"
        independent = "## M1 — Build · menu\n- [ ] R1 First piece\n- [ ] R2 Independent piece\n"
        plan.write_text(independent)
        board.add_gate(self.root, "Which version of the first piece?", item="R1")
        with patch.object(lead, "read_group", return_value=group):
            self.assertEqual(progress.hold(self.root, self.root), "blocking decision")
            self.assertEqual(turbo.free(self.root, board.waiting_items(self.root)), ["R2"])
            broad = board.add_gate(self.root, "Should this checkpoint start?")
            self.assertEqual(turbo.held(self.root), "blocking decision")
            board.clear_gate(self.root, broad["id"])
            remote = board.add_gate(helper, "Which version of the second piece?", item="R2")
            self.assertEqual(turbo.held(self.root), "blocking decision")
            board.clear_gate(helper, remote["id"])
            plan.write_text(independent.replace("Independent piece", "Independent piece (after R1)"))
            self.assertEqual(turbo.held(self.root), "waiting on the person")
            plan.write_text(independent)
            self.assertIn((self.root, "noted"), turbo.tick(self.now))
        [note] = self.turbo_notes()
        self.assertIn("on R1", note["text"])
        self.assertEqual(self.keys, [turbo.NUDGE])

    def test_when_unsure_it_does_nothing(self):
        for r, why in ((None, "no reading"), ({"at": self.now, "windows": {}}, "no weekly window"),
                       (reading(10, 4, self.now, at_ago=turbo.STALE + 60), "an old reading")):
            self.readings["claude"] = r
            self.assertEqual(turbo.tick(self.now), [], why)
        self.assertEqual(self.turbo_notes(), [])
        self.assertIn("turbo off (no usage reading in the last 12 hours)", turbo.line("claude", self.now))
        w = monitor.Watcher()
        w.usage_checked = 0
        with patch.object(turbo, "tick", side_effect=RuntimeError("a surprise")):
            w.usage()                                                           # turbo's trouble stops nothing else
        self.assertIn("RuntimeError: a surprise", turbo.report(self.now))

    def test_one_projects_trouble_never_stops_turbo_for_the_rest(self):
        other = Path(self.tmp.name) / "seeds"
        other.mkdir()
        (other / "ROADMAP.md").write_text(ROADMAP)
        board.track(other)
        real = turbo.options
        with patch.object(turbo, "options", lambda root: (_ for _ in ()).throw(OSError("unreadable")) if root == self.root
                          else real(root)):
            done = turbo.tick(self.now)
        self.assertIn((other, "noted"), done)
        self.assertNotIn((self.root, "noted"), done)
        self.assertIn("OSError: unreadable", turbo.report(self.now))

    def test_turbo_off_leaves_selection_instructions_and_consoles_untouched(self):
        name = console.ensure(self.root)

        def everything():
            files = {str(p): p.read_bytes() for p in self.root.rglob("*") if p.is_file() and ".git" not in p.parts}
            with patch.object(console, "COMMAND", None):                       # the real command, read, not run
                command, fingerprint = console.command("plants", self.root), console.fingerprint(self.root)
            return dict(files=files, consoles=(board.home() / "consoles.json").read_bytes(),
                        ledger=(board.home() / "model-selection.json").read_bytes(), command=command,
                        fingerprint=fingerprint, main=selection.main(self.root), tiers=bench.effective(self.root),
                        plan=bench.plan_text(self.root), running=console.running(name))
        before = everything()
        for setup, why in ((lambda: self.readings.clear(), "no reading"),
                           (lambda: self.read_at(self.now - turbo.STALE - 60), "an old reading"),
                           (lambda: self.read_at(self.now, used=70), "on pace"),
                           (lambda: self.readings.update(claude=reading(0, 1, self.now)), "first two days"),
                           (lambda: (self.read_at(self.now), board.set_setting("turbo_by", "claude=off")), "off in Settings")):
            setup()
            turbo.tick(self.now)
            monitor.Watcher().mail()
            self.assertEqual(everything(), before, why)
            self.assertEqual(self.keys, [], why)
            self.assertEqual(self.consulted, [], why)
        board.set_setting("turbo_by", "claude=on")
        turbo.tick(self.now)
        self.assertEqual(len(self.turbo_notes()), 1, "on, it only adds: a note, and research advice beside it")
        self.assertEqual(len(self.advice_notes()), 1)
        instructions = (self.root / "CLAUDE.md").read_text() + bench.plan_text(self.root)
        checkout = Path(board.__file__).resolve().parent.parent
        instructions = instructions.replace(f"{checkout}/", "")    # the deployed guide names its checkout
        for words in ("urbo", "spare capacity"):
            self.assertNotIn(words, instructions, "nothing of turbo is ever written into instructions")

    def test_the_settings_parse(self):
        merged, own = board.project_settings(self.root)
        self.assertEqual({k: merged[k] for k in board.TURBO}, board.TURBO, "stronger models and deeper work ticked; research not")
        board.project_settings(self.root, {"turbo_models": "off", "turbo_research": "yes", "turbo_topic": "  companion\n planting "})
        own = board.project_settings(self.root)[1]
        self.assertEqual({k: own[k] for k in board.TURBO if k in own},
                         {"turbo_models": False, "turbo_research": True, "turbo_topic": "companion planting"})
        board.project_settings(self.root, {"turbo_models": "on", "turbo_research": "", "turbo_topic": ""})
        self.assertFalse(any(k in board.project_settings(self.root)[1] for k in board.TURBO), "as colony starts them")
        with self.assertRaises(KeyError):
            board.project_settings(self.root, {"turbo_deeper": "maybe"})
        self.assertEqual(board.registry()["settings"]["turbo_by"], {}, "on for every program unless turned off")
        board.set_setting("turbo_by", "claude=off,codex=on")
        self.assertEqual(board.registry()["settings"]["turbo_by"], {"claude": False, "codex": True})
        with self.assertRaises(KeyError):
            board.set_setting("turbo_by", "gemini=on")
        out = self.cli("settings", "--project", "plants", "turbo_topic", "seed saving").stdout
        self.assertRegex(out, r"turbo_topic +seed saving +set for this project")
        self.assertRegex(out, r"turbo_models +off +default", "the command reads the real default: off")
        self.assertRegex(self.cli("settings").stdout, r"turbo_by +claude=off,codex=on")
        with patch.object(console, "COMMAND", None):
            before = console.command("plants", self.root)
            board.project_settings(self.root, {"provider": "codex"})
            codex = console.command("plants", self.root)
            board.project_settings(self.root, {"turbo_research": "on", "turbo_deeper": "off"})
            self.assertEqual(console.command("plants", self.root), codex, "what turbo means for it never changes how it starts")
            self.assertNotIn("turbo", codex, "not even in the settings Codex is launched with")
            board.project_settings(self.root, {"provider": ""})
            self.assertEqual(console.command("plants", self.root), before)

    def test_the_board_shows_the_pace_and_takes_the_options(self):
        self.assertTrue(turbo.tick(self.now))
        page = board.settings_page(board.registry())
        self.assertIn("Pace: 20% used, 57% at even pace, 62 h behind pace, 72 h left · turbo on until it resets", page)
        self.assertIn("name='turbo_claude' value='on' aria-describedby='turbo-claude-status' checked", page)
        self.assertIn("Turbo: Claude Code: 20% used", board.models_page(board.registry()))
        form = board.project_settings_form(0, {}, root=self.root)
        self.assertIn("name='turbo_models' value='on' checked><input type='hidden' name='turbo_models' value='off'>", form)
        self.assertIn("Turbo is on for Claude Code until it resets", form)
        usage.folder().mkdir(parents=True, exist_ok=True)
        (usage.folder() / "claude.json").write_text(json.dumps(self.readings["claude"]))    # for the command, run apart
        out = self.cli("turbo").stdout
        self.assertIn("Claude Code: 20% used, 57% at even pace, 62 h behind pace, 72 h left · turbo on", out)
        self.assertIn("  plants: going deeper; last note", out, "the command reads the real default: no stronger models")
        self.assertRegex(out, r"; research advice .+ \(turbo-advice-\d{4}-\d{2}-\d{2}\.md\)")
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), board.Handler)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        try:
            port = httpd.server_address[1]
            post = lambda path, fields: urllib.request.urlopen(urllib.request.Request(
                f"http://127.0.0.1:{port}{path}", data=urllib.parse.urlencode(fields).encode()))
            post("/project-settings", [("p", "0"), ("turbo_models", "off"), ("turbo_deeper", "on"), ("turbo_deeper", "off"),
                                       ("turbo_research", "on"), ("turbo_research", "off"), ("turbo_topic", "first frost dates")])
            own = board.project_settings(self.root)[1]
            self.assertEqual({k: own.get(k) for k in board.TURBO},
                             {"turbo_enabled": None, "turbo_models": False, "turbo_deeper": None,
                              "turbo_research": True, "turbo_topic": "first frost dates"},
                             "an unticked box says off; a ticked one at its default keeps nothing of its own")
            board.set_setting("turbo_by", "codex=off")
            board.set_setting("providers", "claude")                         # Codex off: its box isn't shown
            post("/options", [("monitor", "on")])
            self.assertEqual(board.registry()["settings"]["turbo_by"], {"codex": False, "claude": False},
                             "unticked in Settings: off for Claude Code; Codex, not shown, keeps its own")
        finally:
            httpd.shutdown()
            httpd.server_close()


class ReminderTrialTest(TurboBase):
    def setUp(self):
        super().setUp()
        self.resets = self.now + 8 * HOUR
        self.read_at(self.now, 80)
        self.patch(turbo, "rate", lambda key, now: 1)
        (self.root / "ROADMAP.md").write_text("# Plan\n\n## M1 — Plants\n- [x] R1 Pots\n\n## Later\n- [ ] R2 Patio\n")

    def checks(self):
        return [n for n in board.notes(self.root) if n.get("kind") == "turbo-check"]

    def test_one_check_even_if_turbo_restarts_and_only_the_reply_counts(self):
        from colony import cli
        turbo.tick(self.now)
        self.assertFalse(self.checks(), "no trial by default")
        with redirect_stdout(io.StringIO()) as out:
            cli.main(["turbo", "--reminder-trial", "claude"])
        self.assertIn("0 reported starts", out.getvalue())
        turbo.tick(self.now)
        self.assertEqual(self.keys, [turbo.NUDGE])
        self.assertEqual(self.consulted, [])
        self.assertFalse(self.mine().get("boost"))
        [n] = self.checks()
        self.assertTrue(n["quiet"])
        self.assertIn("no approval", n["text"])
        self.assertIn("provider choices", n["text"])
        self.assertIn("1 pending", turbo.report(self.now))
        self.assertEqual(board.deliver(self.root)[0][0]["id"], n["id"])
        self.assertEqual(board.deliver(self.root, session=True), ([], []))
        self.assertIn("1 unresolved", turbo.report(self.now))
        board.append(self.root, "notes.jsonl", dict(type="addressed", of=n["id"], text="started R3", at=board.now()))
        turbo.save({})
        turbo.tick(self.now + 2 * HOUR)
        self.assertEqual(len(self.checks()), 1)
        self.assertEqual(self.keys, [turbo.NUDGE])
        self.assertIn("1 reported starts, 0 empty checks", turbo.report(self.resets + 1))

    def test_empty_reply_and_rejected_input_do_not_keep_waking_the_lead(self):
        reminders.arm("claude")
        with patch.object(console, "type_into", return_value=False):
            turbo.tick(self.now)
        self.assertIn("1 withdrawn", reminders.report(self.now))
        self.assertEqual(board.deliver(self.root)[0], [])
        turbo.tick(self.now + HOUR)
        self.assertEqual(self.keys, [])
        self.resets += turbo.WEEK
        self.read_at(self.now + turbo.WEEK, 80)
        turbo.tick(self.now + turbo.WEEK)
        self.assertEqual(self.keys, [], "the next week was never armed")
        with patch.object(time, "time", return_value=self.now + turbo.WEEK):
            reminders.arm("claude")
            turbo.tick(self.now + turbo.WEEK)
            [n] = board.deliver(self.root)[0]
            board.append(self.root, "notes.jsonl", dict(type="addressed", of=n["id"], text="none", at=board.now()))
            self.assertIn("0 reported starts, 1 empty checks", reminders.report(time.time()))

    def test_no_check_without_actual_spare_capacity_in_the_chosen_final_day(self):
        self.resets += DAY
        self.read_at(self.now, 50)
        reminders.arm("claude")
        pool.mark_early("claude", now=self.now)
        turbo.tick(self.now)
        pool.mark_early("claude", False)
        self.assertFalse(self.checks())
        self.resets -= DAY
        self.read_at(self.now, 80)
        turbo.tick(self.now)
        self.assertFalse(self.checks(), "changed reset")
        reminders.arm("claude")
        with patch.object(turbo, "rate", return_value=None):
            turbo.tick(self.now)
        with patch.object(turbo, "rate", return_value=2.45):
            turbo.tick(self.now)  # still on, but now on course for 99.6%
        self.assertFalse(self.checks())
        self.read_at(self.now - turbo.STALE - 1, 80)
        turbo.tick(self.now)
        self.read_at(self.now, 80)
        with patch.object(pool, "began", return_value=(self.now - 6 * HOUR, 75)):
            turbo.tick(self.now)
        self.assertFalse(self.checks())
        with patch.object(turbo, "rate", return_value=4):
            turbo.tick(self.now)
        turbo.tick(self.now + 60)
        self.assertFalse(self.checks(), "latched hold")

    def test_only_an_idle_unblocked_lead_on_the_selected_provider(self):
        from colony import carryon, progress
        reminders.arm("claude")
        for obj, attr, value in [
            (board, "paused", True), (board, "fenced", True), (carryon, "talking", True),
            (context, "refreshing", True), (usage, "paused", {str(self.root): {"provider": "claude"}}),
            (console, "drafting", True), (console, "attached", True), (throttle, "reason", "wait"),
            (progress, "reviews", [{}]), (progress, "hold", "roadmap work is on hold"),
            (providers, "of", providers.get("codex")), (turbo, "said_nothing", self.now)
        ]:
            with self.subTest(attr=attr), patch.object(obj, attr, return_value=value):
                turbo.tick(self.now)
                self.assertFalse(self.checks())
        for snap in (dict(state="working"), dict(state="off"), dict(state="idle", asleep=True)):
            with patch.object(console, "snapshot", return_value=snap):
                turbo.tick(self.now)
        for setting in ("turbo_enabled", "turbo_deeper", "carry_on"):
            board.project_settings(self.root, {setting: "off"})
            turbo.tick(self.now)
            board.project_settings(self.root, {setting: "on"})
        self.assertFalse(self.checks())
        gate = board.add_gate(self.root, "Which pot?")
        turbo.tick(self.now)
        self.assertFalse(self.checks())
        board.clear_gate(self.root, gate["id"])
        turbo.tick(self.now)
        self.assertEqual(len(self.checks()), 1)
        with patch.object(board, "paused", return_value=True):
            [other] = board.deliver(self.root)[0]
            self.assertEqual(other["anchor"]["gate"], gate["id"])
        self.assertFalse(board.deliver(self.root)[0])
        self.assertIn("1 withdrawn", reminders.report(self.now))

    def test_regular_turbo_work_does_not_get_an_extra_check(self):
        reminders.arm("claude")
        (self.root / "ROADMAP.md").write_text(ROADMAP)
        turbo.tick(self.now)
        self.assertEqual(len(self.turbo_notes()), 1)
        self.assertFalse(self.checks())

    def test_new_limits_and_opt_out_are_checked_again_at_delivery(self):
        reminders.arm("claude")
        board.project_settings(self.root, {"week_pause": "claude=75"})
        turbo.tick(self.now)
        self.assertFalse(self.checks())
        board.project_settings(self.root, {"week_pause": "claude=off"})
        turbo.tick(self.now)
        self.assertEqual(len(self.checks()), 1)
        reminders.arm("off")
        self.assertFalse(board.deliver(self.root)[0])
        self.assertIn("1 withdrawn", reminders.report(self.now))

    def test_only_the_prompt_can_deliver_a_check_and_a_new_helper_cancels_it(self):
        reminders.arm("claude")
        turbo.tick(self.now)
        self.assertEqual(len(self.checks()), 1)
        self.assertFalse(board.open_notes(self.root))
        with patch.object(hand, "running", return_value=[{"program": "codex"}]):
            self.assertFalse(board.deliver(self.root)[0])
        self.assertIn("1 withdrawn", reminders.report(self.now))

    def test_reaching_reset_before_delivery_cancels_it(self):
        reminders.arm("claude")
        turbo.tick(self.now)
        self.assertEqual(len(self.checks()), 1)
        with patch.object(time, "time", return_value=self.resets):
            self.assertFalse(board.deliver(self.root)[0])
        self.assertIn("1 withdrawn", reminders.report(self.resets))
        reminders.arm("off")
        self.assertIn("ended", reminders.report(self.now))
        self.assertFalse(reminders.room(json.loads(reminders.path().read_text()), turbo.load(), self.now))


class NoticeTest(TurboBase):
    def project(self, root=None):
        reg = board.registry()
        return board.render(reg, board.projects(reg).index(root or self.root), "roadmap")

    def form(self, choice, root=None, program="claude"):
        return {"kind": "turbo", "choice": choice, "project": str(root or self.root), "view": "roadmap",
                "episode": notices.turbo_episode(program, turbo.load()[program])}

    def choose(self, choice, root=None):
        return notices.project_post(board.registry(), self.form(choice, root))

    def second_project(self):
        root = self.root.parent / "pots"
        root.mkdir()
        (root / "ROADMAP.md").write_text(ROADMAP)
        board.track(root)
        return root

    def test_the_band_and_overview_follow_turbos_work_and_fine_answers_an_episode(self):
        tag = "id='notice-turbo'"
        reg = board.registry()
        self.assertNotIn(tag, self.project())
        self.assertNotIn("aria-label='Turbo on'", board.sidebar(reg, 0))
        self.assertNotIn("Turbo on:", board.today_html(reg))
        before = board.card_counts(self.root)
        turbo.tick(self.now)
        page = self.project()
        self.assertLess(page.index("class='project-title'"), page.index(tag))
        self.assertLess(page.index(tag), page.index("class='tabs'", page.index(tag)))
        self.assertIn(tag + " open", page)
        self.assertEqual(board.sidebar(reg, 0).count("aria-label='Turbo on'"), 2, "both the chip and All projects")
        self.assertIn("aria-label='Turbo on'", json.loads(board.status_payload(reg, [self.root]))["projects"][0]["pace_marks"])
        from colony import inbox
        self.assertNotIn("Turbo", inbox.html(reg, part="colony"))
        self.assertEqual(board.own_rows(), 0)
        pace = turbo.load()["claude"]
        self.assertEqual(page.count("class='g-row'"), 1)
        self.assertIn("class='g-row' style='--prov:#D97757'><span>Claude Code</span>", page)
        self.assertIn("20% used, 57% at even pace, 62 h behind pace, 72 h left", page)
        self.assertIn(f"20% of its week. 57% would be even pace now. On day {pace['day']}, "
                      f"Turbo starts at {pace['threshold']} points", page)
        self.assertIn("this project is turned up for going deeper.", page,
                      "it says what Turbo did: a note sent, and no stronger models to give")
        self.assertIn("href='/usage#turbo-claude'>Turbo on Usage", page)
        self.assertIn(tag + " open", self.project(), "leaving it unanswered keeps the tile open")
        self.assertEqual(board.card_counts(self.root), before)
        self.assertIn("<b>Turbo on:</b> <a href='/?n=plants&amp;view=overview#notice-turbo'>plants</a> turned up",
                      board.today_html(reg))

        self.choose("fine")
        page = self.project()
        self.assertIn(tag + ">", page)
        self.assertIn("class='notice-tile'", page, "the band can open it by hand")
        for option in ("turbo_models", "turbo_deeper"):
            board.project_settings(self.root, {option: "off"})
        self.assertNotIn(tag, self.project(), "Turbo on for the program alone isn't enough")
        self.assertNotIn("Turbo on:", board.today_html(reg))

        board.project_settings(self.root, {"turbo_deeper": "on"})
        self.read_at(self.now + 60, used=80)
        turbo.tick(self.now + 60)
        self.assertNotIn(tag, self.project(), "catching up ends the band")
        self.read_at(self.now + 120)
        turbo.tick(self.now + 120)
        self.assertIn(tag + " open", self.project(), "a new episode opens the tile again")

    def test_a_project_turbo_is_on_for_but_adds_nothing_to_is_marked_faintly_and_says_why(self):
        rest, line = "aria-label='Turbo on, nothing to add now'", "id='notice-turbo-rest'"

        def marks():
            board._STATUS.clear()
            return json.loads(board.status_payload(board.registry(), [self.root]))["projects"][0]["pace_marks"]
        overview = lambda: board.render(board.registry(), 0, "overview")
        self.assertNotIn(rest, marks(), "Turbo is off: no mark")
        self.assertNotIn(line, overview())
        turbo.tick(self.now)
        self.assertIn("aria-label='Turbo on'", marks())
        self.assertNotIn(rest, marks(), "turned up: the bright mark alone")
        self.assertNotIn(line, overview())
        roadmap = (self.root / "ROADMAP.md").read_text()
        (self.root / "ROADMAP.md").write_text(ROADMAP.replace("- [~] R2", "- [x] R2").replace("- [ ] R3", "- [x] R3"))
        self.assertIn(rest, marks())
        self.assertNotIn("aria-label='Turbo on'", marks())
        self.assertIn("On for Claude Code, nothing to add here now: it has no approved work waiting to start.", overview())
        self.assertNotIn(line, board.render(board.registry(), 0, "chat"), "Chat keeps its room")
        (self.root / "ROADMAP.md").write_text(roadmap)
        state = turbo.load()
        state["claude"]["projects"] = {}
        self.patch(turbo, "load", lambda: state)
        board.pause_project(self.root)
        self.assertIn("nothing to add here now: you paused this project.", overview())
        board.resume_project(self.root)
        self.patch(turbo, "held", lambda root, snap=None: "no bounded version selected")
        self.assertIn("nothing to add here now: its agent hasn&#x27;t set the next version yet.", overview())
        self.patch(turbo, "held", lambda root, snap=None: "paused by plants")
        self.assertIn("nothing to add here now: its agent asked Colony to hold extra prompts for now.", overview())
        self.patch(turbo, "held", lambda root, snap=None: None)
        self.assertIn("nothing to add here now: it is already at work, and Turbo prompts it at its next free moment.", overview())
        board.project_settings(self.root, {"turbo_enabled": "off"})
        self.assertNotIn(rest, marks(), "off for this project: no mark")
        self.assertNotIn(line, overview())

    def test_the_gauge_omits_a_week_without_expected_pace(self):
        turbo.tick(self.now)
        state = turbo.load()
        del state["claude"]["expected"]
        self.patch(turbo, "load", lambda: state)
        page = self.project()
        self.assertIn("id='notice-turbo'", page)
        self.assertNotIn("class='gauge'", page)

    def test_the_band_shows_what_turbo_did_not_what_it_would_do(self):
        tag = "id='notice-turbo'"
        board.pause_project(self.root)
        turbo.tick(self.now)
        self.assertNotIn(tag, self.project(), "paused, it is left be: no band")
        self.assertNotIn("Turbo on:", board.today_html(board.registry()))
        board.resume_project(self.root)
        self.patch(turbo, "picks", lambda root: {"main": {"model": "strong"}})
        self.patch(bench, "write_helpers", lambda root: None)
        self.state = dict(self.state, state="busy")                     # it takes no note while at work
        turbo.tick(self.now + 60)
        self.assertIn("this project is turned up for stronger models.", self.project())
        (self.root / "ROADMAP.md").write_text(ROADMAP.replace("- [~] R2", "- [x] R2").replace("- [ ] R3", "- [x] R3"))
        self.assertFalse(turbo.wanted(self.root))
        self.assertIn("this project is turned up for stronger models.", self.project(),
                      "its stronger models stay for the episode with no queued work left")

    def test_cross_band_uses_the_build_programs_week_until_the_builds_leave(self):
        from colony import hand, pool
        board.project_settings(self.root, {"turbo_research": "on", "turbo_topic": "seeds < pots & beds"})
        self.patch(providers, "of", lambda root: providers.get("codex"))
        self.patch(hand, "caught", lambda prov, root=None: True)
        self.resets = self.now + 10 * HOUR
        self.read_at(self.now, used=84)
        self.patch(turbo, "rate", lambda key, now: 0.4)
        goes = {"program": "claude"}
        self.patch(pool, "choose", lambda root, tier, now=None: dict(goes))
        turbo.tick(self.now)
        page = self.project()
        self.assertIn("Claude Code has used 84% of its week. At its recent rate it is on course for 88%", page)
        self.assertIn("going deeper, research on seeds &lt; pots &amp; beds", page)
        self.assertNotIn("turned up for stronger models", page)
        goes["program"] = "codex"
        turbo.tick(self.now + 60)
        self.assertNotIn("id='notice-turbo'", self.project())

    def test_off_choices_have_live_links_back_and_stop_turbo(self):
        self.readings["codex"] = self.readings["claude"]
        other = self.second_project()
        board.project_settings(other, {"provider": "codex"})
        self.patch(turbo, "picks", lambda root: {"main": {"model": "strong"}})
        self.patch(bench, "write_helpers", lambda root: None)
        turbo.tick(self.now)
        self.assertTrue(turbo.pick(self.root, "claude", "main"))
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), board.Handler)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        base = f"http://127.0.0.1:{httpd.server_address[1]}"

        def visit(path, fields=None):
            body = urllib.parse.urlencode(fields).encode() if fields is not None else None
            with urllib.request.urlopen(base + path, data=body) as response:
                return response.read().decode()

        page = visit("/work-notice", self.form("off-project"))
        self.assertIn("Turbo is off for this project.", page)
        self.assertNotIn("id='notice-turbo'", page)
        self.assertIn("href='/?n=plants&amp;settings=turbo#project-turbo'>Project Settings › Turbo", page)
        settings = visit("/?n=plants&settings=turbo#project-turbo")
        self.assertIn("class='psettings' open", settings)
        self.assertIn("name='turbo_enabled' value='on'><input type='hidden' name='turbo_enabled' value='off'>", settings)
        self.assertEqual(turbo.wanted(self.root), {})
        self.assertIsNone(turbo.pick(self.root, "claude", "main"))
        turbo.tick(self.now + 60)
        self.assertFalse(self.mine())
        self.assertIn("id='notice-turbo'", self.project(other), "the other project stays turned up")

        visit("/project-settings", {"p": 0, "turbo_enabled": "on"})
        self.assertTrue(turbo.wanted(self.root))
        self.assertNotIn("id='notice-turbo'", self.project(), "no band until Turbo turns it up again")
        turbo.tick(self.now + 90)
        page = visit("/work-notice", self.form("off-until"))
        self.assertIn("Turbo is off for Claude Code until", page)
        self.assertIn("href='/settings#turbo-claude'>Settings › Usage › Turbo", page)
        page = visit("/settings#turbo-claude")
        self.assertIn("id='turbo-claude-status'>Off until ", page)
        self.assertIn("Resume automatic Turbo for Claude Code", page)
        turbo.tick(self.now + 120)
        self.assertFalse(turbo.load()["claude"]["on"])
        self.assertTrue(turbo.load()["codex"]["on"])
        self.assertEqual(turbo.off_until("claude", board.registry()["settings"], self.now), self.resets)
        visit("/turbo/resume", {"program": "claude"})
        self.assertIsNone(turbo.off_until("claude", board.registry()["settings"], self.now))
        turbo.tick(self.now + 180)
        page = visit("/work-notice", self.form("off-program"))
        self.assertIn("Turbo is off for Claude Code on every project.", page)
        self.assertIn("href='/settings#turbo-claude'>Settings › Usage › Turbo", page)
        self.assertIn("name='turbo_claude' value='on' aria-describedby='turbo-claude-status'> Allow Turbo for Claude Code",
                      visit("/settings#turbo-claude"))
        turbo.tick(self.now + 240)
        self.assertFalse(turbo.load()["claude"]["on"])
        self.assertTrue(turbo.load()["codex"]["on"])

    def test_off_until_expires_at_the_reset_without_changing_the_program_switch(self):
        turbo.tick(self.now)
        self.choose("off-until")
        reset = self.resets
        # Take a reading that qualifies the new week immediately (for example, a reset delayed in the UI).
        self.resets = reset + 3 * DAY
        self.read_at(reset - 1)
        turbo.tick(reset - 1)
        self.assertFalse(turbo.load()["claude"]["on"])
        self.read_at(reset)
        turbo.tick(reset)
        self.assertTrue(turbo.load()["claude"]["on"])
        self.assertTrue(board.registry()["settings"]["turbo_by"].get("claude", True))

    def test_silences_are_scoped_and_hide_the_tile_without_hiding_the_band(self):
        other = self.second_project()
        turbo.tick(self.now)
        tag = "id='notice-turbo'"
        self.choose("tell-project")
        self.assertIn(tag + ">", self.project())
        self.assertIn(tag + " open", self.project(other))
        self.choose("tell-all")
        self.assertIn(tag + ">", self.project(other))
        settings = board.registry()["settings"]
        self.assertEqual(notices.silences(settings, "turbo", self.now), {str(self.root): self.resets, "": self.resets})
        self.assertEqual(notices.silences(settings, "turbo", self.resets), {})
        self.assertIn("pots</a> turned up", board.today_html(board.registry()))
        page = board.settings_page(board.registry())
        self.assertIn("id='set-notices'", page)
        self.assertIn("Turbo for plants · until", page)
        self.assertIn("Turbo for all projects · until", page)
        self.assertIn("Turn notices back on", page)

        self.choose("never")
        self.assertEqual(notices.silences(board.registry()["settings"], "turbo", self.resets), {"": None})
        self.assertEqual(notices.silences(board.registry()["settings"], "throttle", self.now), {})
        notices.resume("turbo", "")
        self.assertIn(tag + " open", self.project(other))
        self.assertIn(tag + ">", self.project())
        self.choose("each")
        self.assertEqual(notices.silences(board.registry()["settings"], "turbo", self.now), {})
        self.assertIn(tag + ">", self.project(), "Each time answers the current episode too")


class WeeklyPlanTest(TurboBase):
    def setUp(self):
        super().setUp()
        self.patch(providers, "usable", lambda prov: True)
        self.patch(pool, "holds", lambda key, now: 100)
        self.patch(tokens, "price", lambda key, model, counts: counts[0])

    def test_lean_command_uses_the_same_week_and_rejects_conflicting_requests(self):
        from colony import cli
        with redirect_stdout(io.StringIO()):
            cli.main(["turbo", "--lean", "claude"])
            self.assertEqual(pool.lean()["resets_at"], self.resets)
            for args in (["unknown"], ["auto", "--early", "claude"], ["auto", "--nothing"]):
                with self.assertRaises(SystemExit):
                    cli.main(["turbo", "--lean", *args])
                self.assertEqual(pool.lean()["program"], "claude")
            cli.main(["turbo", "--lean", "auto"])
        self.assertIsNone(pool.lean())
        self.assertFalse(pool._early_marks())

    def ledger(self, spent, at):
        hour = int(at - 6.5 * DAY) // HOUR * HOUR
        # Outside sessions cost more than both weeks. They aren't project demand.
        tokens._save(dict(looked=at, hours={
            f"{hour}|claude|{self.root}": [spent, 0, 0, 0],
            f"{hour}|codex|{self.root.parent}": [500, 0, 0, 0],
        }, models={f"{hour}|claude|one": [spent, 0, 0, 0], f"{hour}|codex|two": [500, 0, 0, 0]}))

    def test_heavy_and_light_weeks_and_expiry_only_with_approved_work(self):
        for spent, deadline, blocked, use in (
            (201, 10, False, True), (200, 10, False, False), (20, 1, False, True), (20, 1, True, False)
        ):
            self.ledger(spent, self.now)
            if blocked:
                board.add_gate(self.root, "Proceed?", item="R2")
            with self.subTest(spent=spent, blocked=blocked):
                pool.mark_early("claude", now=self.now, count=3, expires=self.now + deadline * DAY)
                self.assertEqual(pool.early("claude", self.now), use)
                self.assertEqual(turbo.judged("claude", self.now)["early"], use)
                plan = pool.reset_plan("claude", self.now)
                self.assertIn(f"about {round(spent / 2)}% of", plan["why"])
                if use:
                    self.assertEqual(pool.reset_pace("claude", plan, self.now)["points"], 80)
                if not use:
                    self.assertIsNone(pool.reset_pace("claude", plan, self.now))

    def test_no_history_is_a_hold_with_no_turbo_or_reminder_unless_chosen(self):
        pool.mark_early("claude", now=self.now, expires=self.now + DAY)
        plan = pool.reset_plan("claude", self.now)
        self.assertIn("Too little history", plan["why"])
        self.assertFalse(pool.early("claude", self.now))
        self.read_at(self.now, 100)
        pool.remind_early(self.now)
        self.assertFalse(board.notices())
        pool.choose_reset("claude", True, plan["at"], self.now)
        pool.remind_early(self.now)
        self.assertEqual(len(board.notices()), 1)
        pool.choose_reset("claude", False, plan["at"], self.now)
        self.assertFalse(board.notices())
        self.assertEqual(pool.reset_plan("claude", self.now)["remaining"], 1)

    def test_legacy_plan_active_until_renewal_then_one_notice_each_and_no_old_buttons(self):
        self.readings["codex"] = reading(50, 4, self.now)
        old = dict(at=self.now, used=20, resets_at=self.resets, remaining=2, expires=self.now + 14 * DAY)
        board.save_json(pool._early_path(), {"claude": old})
        self.assertTrue(pool.early("claude", self.now))
        pool.weekly_notices(self.now)
        self.assertFalse(board.notices())
        pool.set_lean("claude", self.now)
        later = self.resets
        self.resets += turbo.WEEK
        self.read_at(later, 1)
        self.readings["codex"] = reading(1, 0, later)
        self.ledger(150, later)
        pool.remind_early(later)
        pool.weekly_notices(later)
        notices = board.notices()
        self.assertEqual(len(notices), 2)
        notice = next(n for n in notices if n["early_reset"] == "claude")
        for phrase in ("back on Auto", usage.when(self.resets), "about 75% of", "keeping it", "2 resets"):
            self.assertIn(phrase, notice["text"])
        self.assertFalse(pool.early("claude", later))
        self.assertIn("Use one this week", board.notice_text(notice))
        pool.choose_reset("claude", True, notice["plan_at"], later)
        self.assertIn("You chose to use one.", board.notice_text(notice))
        self.assertIn("Keep it", board.notice_text(notice))
        self.assertTrue(pool.early("claude", later))
        board.dismiss_notice(notice["id"])
        pool.weekly_notices(later + 60)
        self.assertEqual(len(board.notices()), 1, "dismissal survives another tick")
        self.assertTrue(pool.early("claude", later + 60), "the person's choice survives")
        self.resets += turbo.WEEK
        self.read_at(later + turbo.WEEK, 1)
        with self.assertRaises(ValueError):
            pool.choose_reset("claude", True, later, later + turbo.WEEK)
        self.assertNotIn("reset_choice", board.notice_text(notice))

    def test_early_rolling_turnover_spends_one_and_recommends_again(self):
        self.readings["codex"] = reading(45, 4, self.now)
        pool.weekly_notices(self.now)
        pool.mark_early("codex", now=self.now, count=2, expires=self.now + 12 * DAY)
        pool.set_lean("codex", self.now)
        later = self.now + HOUR
        self.readings["codex"] = reading(0, 0, later)
        self.ledger(240, later)
        self.assertIsNone(pool.lean(later))
        pool.weekly_notices(later)
        pool.weekly_notices(later + 1)
        [notice] = board.notices()
        self.assertIn("back on Auto", notice["text"])
        self.assertIn("using one this week", notice["text"])
        self.assertEqual(pool.early_mark("codex", later)["remaining"], 1)


class EarlyResetNoticeTest(TurboBase):
    def setUp(self):
        super().setUp()
        # Exercise the original pacing, refill accounting and prompts in weeks chosen for use.
        self.patch(pool, "_recommend", lambda *args: (True, ""))

    def legacy_plan(self, key, expires):
        used, resets = pool.week(key)
        board.save_json(pool._early_path(), {key: dict(at=self.now, used=used, resets_at=resets, full=False,
                                                       remaining=2, expires=expires)})

    def test_fixed_renewal_prices_the_final_refill_and_recalculates_on_live_use(self):
        self.read_at(self.now, used=48)
        self.legacy_plan("claude", self.resets)
        mark = pool.early_mark("claude", self.now)
        plan = pool.reset_pace("claude", mark, self.now)
        self.assertEqual((plan["points"], plan["hourly"]), (152, 252 / 72))
        self.assertAlmostEqual(plan["next_at"], self.now + 52 / 3.5 * HOUR)
        later = self.now + 4 * HOUR
        self.read_at(later, used=55)
        live = pool.reset_pace("claude", mark, later)
        self.assertAlmostEqual(live["hourly"], 245 / 68)
        self.assertEqual(live["expected"], 62)
        self.assertEqual(board.usage_pace("claude", "weekly", self.resets, later), 62)
        with patch.object(turbo, "rate", return_value=1.5):
            pace = turbo.judged("claude", later)
        self.assertEqual(pace["expected"], 62)
        from colony import pacing
        html = pacing.early_switches({"claude": providers.get("claude")}, {"claude": mark}, "/usage", later,
                                     {"claude": dict(pace, at=later)})
        self.assertIn("Recent estimate 1.50 points/hour. Need 2.13 to use all resets.", html)
        week = pool.week_position("claude", later)
        self.assertEqual((week["expected"], week["position"]), (62, -7))
        self.assertTrue(turbo.judged("claude", later)["early"])

    def test_two_confirmed_refills_each_spend_one_and_dismiss_one_reminder(self):
        self.read_at(self.now, used=0)
        pool.mark_early("claude", now=self.now, count=2, expires=self.resets)
        for i in range(2):
            t = self.now + i * HOUR
            for step, used in enumerate([100, 0, 100, 1, 2], 1):
                now = t + step * 60
                self.read_at(now, used)
                usage.log_weeks(now)
                mark = pool.early_mark("claude", now+1, expire=False)
                self.assertEqual(pool._early_marks()["claude"]["remaining"], 2-i)
                pool.remind_early(now+1)
                self.assertEqual(mark and mark["remaining"], (2-i if step < 5 else (1-i or None)))
                if step < 5:
                    [notice] = board.notices()
                    self.assertIn(f"{2-i} left", notice["text"])
                    if used == 100:
                        self.assertFalse(turbo.judged("claude", now+1)["on"])
                else:
                    self.assertEqual(board.notices(), [])
                    pool.remind_early(now+2)
                    self.assertEqual(pool.early("claude", now+2), i == 0)

    def test_rolling_refill_keeps_the_last_week_and_natural_renewal_keeps_the_count(self):
        self.readings["codex"] = reading(48, 4, self.now)
        self.legacy_plan("codex", self.resets)
        plan = pool.reset_pace("codex", pool.early_mark("codex", self.now), self.now)
        self.assertFalse(plan["finish"])
        self.assertAlmostEqual(plan["hourly"], 152 / 72)
        later = self.now + HOUR
        self.readings["codex"] = reading(0, 0, later)
        pool.remind_early(later)
        mark = pool.early_mark("codex", later)
        self.assertEqual((mark["remaining"], mark["resets_at"]), (1, later + turbo.WEEK))
        self.assertAlmostEqual(pool.reset_pace("codex", mark, later)["hourly"], 100 / 71)
        pool.mark_early("codex", now=later, expires=later + turbo.WEEK + DAY)
        self.readings["codex"] = reading(0, 0, later + turbo.WEEK)
        pool.remind_early(later + turbo.WEEK)
        self.assertEqual(pool.early_mark("codex", later + turbo.WEEK)["remaining"], 1)
        self.readings.clear()
        pool.remind_early(later + turbo.WEEK + DAY)
        self.assertFalse(pool._early_marks())

    def test_earlier_deadline_and_expiry_with_a_pending_notice(self):
        self.read_at(self.now, used=50)
        self.legacy_plan("claude", self.now + 10 * HOUR)
        self.assertEqual(pool.reset_pace("claude", pool.early_mark("claude", self.now), self.now)["hourly"], 15)
        self.read_at(self.now + HOUR, 100)
        pool.remind_early(self.now + HOUR)
        self.assertEqual(len(board.notices()), 1)
        pool.remind_early(self.now + 10 * HOUR)
        self.assertFalse(board.notices())
        self.assertFalse(pool._early_marks())

    def test_one_inbox_reminder_per_mark_at_the_planned_stop(self):
        from colony import inbox
        self.read_at(self.now, used=97)
        pool.mark_early("claude", now=self.now)
        pool.remind_early(self.now)
        self.assertEqual(board.notices(), [])
        for used in (98, 99):
            self.read_at(self.now, used=used)
            pool.remind_early(self.now)
            self.assertEqual(board.notices(), [])
        self.read_at(self.now, used=100)
        pool.remind_early(self.now)
        pool.remind_early(self.now)
        [notice] = board.notices()
        self.assertIn("Claude Code has used 100% of its weekly allowance.", notice["text"])
        self.assertIn(usage.when(self.resets), notice["text"])
        reg = board.registry()
        self.assertIn(notice["text"], inbox.html(reg, part="colony"))
        self.assertNotIn(notice["text"], inbox.html(reg, part="needs"))
        board.dismiss_notice(notice["id"])
        pool.remind_early(self.now)
        self.assertEqual(board.notices(), [], "dismissing it does not post it again")

    def test_credit_guard_reports_helper_cutoff_without_claiming_exhaustion(self):
        self.read_at(self.now, used=pool.CEILING)
        self.readings["claude"]["credits"] = True
        pool.mark_early("claude", now=self.now)
        pool.remind_early(self.now)
        [notice] = board.notices()
        self.assertIn("98% of its weekly allowance", notice["text"])
        self.assertIn("avoid paid credits", notice["text"])
        self.assertNotIn("apply your reset", notice["text"])
        pool.mark_early("claude", now=self.now, full=True)
        pool.remind_early(self.now)
        self.assertEqual(board.notices(), [])

    def test_full_waits_for_the_limit_and_a_read_reset_removes_the_notice(self):
        self.read_at(self.now, used=98)
        pool.mark_early("claude", now=self.now, full=True)
        pool.remind_early(self.now)
        self.assertEqual(board.notices(), [])
        self.read_at(self.now, used=100)
        pool.remind_early(self.now)
        [notice] = board.notices()
        pool.remind_early(self.resets + 1)
        self.assertEqual(board.notices(), [notice], "the clock alone has not shown that it reset")
        self.resets += turbo.WEEK
        self.read_at(self.now + 60, used=1)
        pool.remind_early(self.now + 60)
        self.assertEqual(board.notices(), [])
        self.assertFalse(pool.early("claude", self.now + 60))
        pool.mark_early("claude", now=self.now + 60)
        self.read_at(self.now + 120, used=100)
        pool.remind_early(self.now + 120)
        [next_notice] = board.notices()
        self.assertNotEqual(next_notice["id"], notice["id"])

    def test_confirmed_cut_with_the_same_reset_time_clears_the_reminder(self):
        self.read_at(self.now, used=55)
        pool.mark_early("claude", now=self.now)
        self.read_at(self.now + 60, used=100)
        usage.log_weeks(self.now + 60)
        pool.remind_early(self.now + 60)
        [notice] = board.notices()
        self.read_at(self.now + 120, used=53)
        usage.log_weeks(self.now + 120)
        pool.remind_early(self.now + 120)
        self.assertEqual(board.notices(), [notice], "one low reading may be a misread")
        self.read_at(self.now + 180, used=54)
        usage.log_weeks(self.now + 180)
        pool.remind_early(self.now + 181)
        self.assertEqual(board.notices(), [])
        self.assertFalse(pool.early("claude", self.now + 181))


class ThrottleTest(TurboBase):
    def setUp(self):
        super().setUp()
        self.alt_available = True
        self.patch(providers, "installed", lambda p: providers.key(p) == "claude" or self.alt_available)
        self.patch(hand, "caught", lambda provider, root: True)
        pick = {"model": "helper", "effort": "medium", "evidence": {"score": 50, "cost": 1}}
        self.patch(selection, "helper", lambda root, tier: pick)
        self.patch(selection, "pin_of", lambda root, tier, family=None: None)
        self.patch(selection, "auto", lambda family, tier, root=None: pick)
        self.patch(pool, "holds", lambda key, now: 100)
        self.spend = {"claude": 1.0, "codex": 1.0}
        self.patch(tokens, "dollars", lambda key, since, now: self.spend[key] * ((now - since) / HOUR))
        self.read_at(self.now, used=80)
        self.readings["codex"] = reading(80, 4.1, self.now)
        self.finish(self.root, self.now, 4 * HOUR)

    def finish(self, root, at, duration=600):
        throttle.record_turn(root, at - duration, at)

    def project(self, name, program="claude"):
        root = self.root.parent / name
        root.mkdir()
        board.track(root)
        board.project_settings(root, {"provider": program})
        return root

    def status(self, now=None):
        return throttle.project_status(self.root, throttle.load(), board.registry()["settings"],
                                       self.now if now is None else now)

    def choose(self, choice):
        return notices.project_post(board.registry(), {
            "kind": "throttle", "project": str(self.root), "view": "roadmap",
            "episode": self.status()["episode"], "choice": choice})

    def test_the_first_hour_early_reset_and_turnover_are_neutral(self):
        self.resets = self.now + turbo.WEEK - HOUR + 1
        self.read_at(self.now, used=80)
        self.assertEqual(pool.week_position("claude", self.now)["position"], 0)
        self.assertGreater(pool.week_position("claude", self.now + 1)["position"], 70)
        self.assertIsNone(pool.week_position("claude", self.now + turbo.STALE + 1))
        self.read_at(self.resets - 1, used=80)
        turned = pool.week_position("claude", self.resets)
        self.assertEqual((turned["position"], turned["left_hours"]), (0, 168))
        self.resets = self.now + 3 * DAY
        self.read_at(self.now, used=80)
        pool.mark_early("claude", now=self.now)
        early = pool.week_position("claude", self.now)
        self.assertEqual((early["position"], early["pressure"]), (0, pool.ENDING))
        self.assertIsNone(pool.week_position("unread", self.now))

    def test_positions_cancel_and_tolerance_narrows(self):
        def blend(day, positions):
            for key, position in zip(("claude", "codex"), positions):
                self.readings[key] = reading(day / 7 * 100 + position, day, self.now)
            return pool.blend([pool.week_position(key, self.now) for key in self.readings])

        self.assertAlmostEqual(blend(3, (10, -10))[0], 0)
        self.assertAlmostEqual(blend(3, (4, 6))[0], 5)
        self.assertAlmostEqual(blend(0, (0, 0))[1], 4.76, places=2)
        self.assertAlmostEqual(blend(0.5, (0, 0))[1], 4.46, places=2)
        self.assertAlmostEqual(blend(6 - 1 / 1440, (0, 0))[1], 1.19, places=2)
        self.assertEqual(blend(6.25, (0, 0)), (None, None, None))

    def test_a_fast_first_day_can_trigger_throttle_after_one_hour(self):
        self.read_at(self.now, used=400 / 7)
        other = self.project("other", "codex")
        self.readings["codex"] = reading(25, (HOUR - 1) / DAY, self.now)
        self.finish(other, self.now, 600)
        throttle.tick(self.now)
        self.assertFalse(usage.turn_hold(other, now=self.now))
        self.assertFalse(throttle.load()["projects"])
        throttle.tick(self.now + 1)
        self.assertTrue(usage.turn_hold(other, now=self.now + 1))
        self.assertIsNone(self.status(self.now + 1))
        # An in-period cut starts the same clock even if the nominal week is older.
        with patch.object(pool, "began", return_value=(self.now - HOUR + 1, 20)):
            self.read_at(self.now, used=80)
            self.assertEqual(pool.week_position("claude", self.now)["position"], 0)
            self.assertGreater(pool.week_position("claude", self.now + 1)["position"], 40)

    def test_a_program_turned_off_is_spent_as_it_comes_and_the_other_still_keeps_pace(self):
        other = self.project("other", "codex")
        self.finish(other, self.now, 4 * HOUR)
        alone = {"claude": {str(self.root): 1.0}, "codex": {str(other): 1.0}}
        self.patch(tokens, "project_dollars", lambda roots, since, now: {
            root: {key: cost} for key, spent in alone.items() for root, cost in spent.items()})
        throttle.tick(self.now)
        self.assertEqual(set(throttle.load()["projects"]), {str(self.root), str(other)})
        board.set_setting("throttle_by", "codex=off")
        throttle.tick(self.now)
        self.assertEqual(set(throttle.load()["projects"]), {str(self.root)})
        self.assertEqual(set(self.status()["weeks"]), {"claude"})
        # The other's spare or spent week no longer moves the line this one is held to.
        self.readings["codex"] = reading(1, 4.1, self.now)
        throttle.tick(self.now)
        self.assertTrue(self.status())
        board.set_setting("throttle_by", "claude=off,codex=off")
        throttle.tick(self.now)
        self.assertFalse(throttle.load()["projects"])
        with self.assertRaises(KeyError):
            board.set_setting("throttle_by", "gemini=off")
        self.assertRegex(self.cli("settings").stdout, r"throttle_by +claude=off,codex=off")

    def test_what_colony_starts_itself_waits_on_a_slowed_week_unless_the_project_or_program_is_let_run(self):
        self.assertTrue(throttle.slows("claude", self.root, self.now))
        board.set_setting("throttle_by", "claude=off,codex=on")
        self.assertFalse(throttle.slows("claude", self.root, self.now), "a program spent as it comes")
        self.assertTrue(throttle.slows("codex", self.root, self.now))
        board.set_setting("throttle_by", "claude=on,codex=on")
        board.save_json(throttle.path(), {"run_until": {str(self.root): self.now + 1}})
        self.assertFalse(throttle.slows("claude", self.root, self.now), "the person let this project run")
        self.assertTrue(throttle.slows("claude", self.root, self.now + 1))
        board.set_setting("throttle_enabled", "off")
        self.assertFalse(throttle.slows("claude", self.root, self.now + 1))

    def test_last_day_gasses_out_on_schedule_and_counts_only_an_early_overrun(self):
        self.resets = self.now + 12 * HOUR
        self.read_at(self.now, used=96)
        self.readings["codex"] = reading(60, 4.1, self.now)
        other = self.project("other", "codex")
        self.finish(other, self.now)
        with patch.object(turbo, "rate", return_value=0.37):  # out just over an hour before reset, inside 1.5h
            week = pool.week_position("claude", self.now)
            self.assertTrue(week["on_schedule"])
            self.assertEqual(week["position"], 0)
            for available in (True, False):
                with self.subTest(other_available=available):
                    self.alt_available = available
                    throttle.tick(self.now)
                    self.assertFalse(throttle.load()["projects"])
        with patch.object(turbo, "rate", return_value=0.7):
            week = pool.week_position("claude", self.now)
            self.assertFalse(week["on_schedule"])
            self.assertAlmostEqual(week["position"], 4.4)
            self.assertAlmostEqual(week["pressure"], pool.pressure("claude", self.now))
            for available in (True, False):
                with self.subTest(other_available=available):
                    self.alt_available = available
                    throttle.tick(self.now)
                    hold = self.status()
                    if available:
                        self.assertLess(hold["blend"], hold["tolerance"])
                    else:
                        self.assertIsNone(hold["blend"])
                    self.assertAlmostEqual(hold["factor"], week["pressure"])
                    self.assertEqual(hold["reset"], self.resets)
                    self.assertEqual(set(throttle.load()["projects"]), {str(self.root)})
                    band = notices.throttle_band(self.root, "roadmap", board.registry()["settings"], self.now, hold)
                    self.assertIn("Claude Code is on course to run out 6.3 h before its reset, past its 1.5 h tolerance", band)
                    self.assertIn("finishing: on course to run out 6.3 h before its reset", band)

    def test_a_finishing_week_leaves_the_blend_until_its_reset(self):
        other = self.project("other", "codex")
        self.resets = self.now + DAY
        self.read_at(self.now - 1, used=50)
        self.readings["codex"] = reading(4.1 / 7 * 100 + 6, 4.1, self.now - 1)
        self.finish(other, self.now)
        with patch.object(turbo, "rate", return_value=0.1):
            before = pool.week_position("claude", self.now - 1)
            codex = pool.week_position("codex", self.now)
            self.assertEqual(before["phase"], "pool")
            self.assertLess(pool.blend([before, codex])[0], 0)
            throttle.tick(self.now)
        settings = board.registry()["settings"]
        hold = throttle.project_status(other, throttle.load(), settings, self.now)
        claude = hold["weeks"]["claude"]
        self.assertEqual(claude["phase"], "finishing")
        self.assertLess(claude["position"], -30)
        self.assertAlmostEqual(hold["blend"], codex["position"])
        self.assertEqual(hold["tolerance_hours"], pool.tolerance_hours(codex["left_hours"]))
        self.assertEqual(hold["reset"], codex["reset"])
        self.assertIsNone(self.status())
        band = notices.throttle_band(other, "roadmap", settings, self.now, hold)
        self.assertIn("Codex 6.0 points ahead of pace", band)
        self.assertIn("finishing: on course for 52% by its reset in 24 h", band)

        self.read_at(self.resets - 1, used=95)
        self.readings["codex"] = reading(5.1 / 7 * 100 + 6, 5.1, self.resets)
        self.finish(other, self.resets)
        turned = pool.week_position("claude", self.resets)
        self.assertEqual((turned["phase"], turned["position"]), ("settling", 0))
        blend, tolerance, _ = pool.blend([turned, pool.week_position("codex", self.resets)])
        self.assertAlmostEqual(blend, 3)
        self.assertLess(blend, tolerance)
        throttle.tick(self.resets)
        self.assertFalse(throttle.load()["projects"])

    def test_running_out_at_the_reset_reads_zero_ahead_on_both_sides(self):
        self.resets = self.now + 1
        with patch.object(turbo, "rate", return_value=1):
            self.read_at(self.now, used=100 - 1 / HOUR)
            week = pool.week_position("claude", self.now)
            self.assertTrue(week["on_schedule"])
            self.assertAlmostEqual(week["position"], 0)
            self.read_at(self.now, used=100)
            self.assertEqual(pool.week_position("claude", self.now)["position"], 0)
            self.assertEqual(pool.week_position("claude", self.resets)["position"], 0)
            self.resets += turbo.WEEK
            self.read_at(self.now + 1, used=0)
            self.assertEqual(pool.week_position("claude", self.now + 1)["position"], 0)

    def test_spend_on_a_used_up_week_adds_no_wait_after_a_move(self):
        other = self.project("other", "codex")
        board.project_settings(self.root, {"provider": "codex"})
        self.finish(other, self.now)
        self.read_at(self.now, used=100)
        spend = {str(self.root): {"claude": 99, "codex": 1}}
        with patch.object(tokens, "project_dollars", return_value=spend):
            self.readings["codex"] = reading(45, 4.1, self.now)
            throttle.tick(self.now)
            self.assertFalse(throttle.load()["projects"])
            self.readings["codex"] = reading(80, 4.1, self.now)
            throttle.tick(self.now)
        self.assertIsNone(self.status())
        settings = board.registry()["settings"]
        hold = throttle.project_status(other, throttle.load(), settings, self.now)
        self.assertEqual(hold["weeks"]["claude"]["pressure"], 1)
        self.assertAlmostEqual(hold["blend"], hold["weeks"]["codex"]["position"])
        band = notices.throttle_band(other, "roadmap", settings, self.now, hold)
        self.assertIn(f"used up, resets {usage.when(self.resets)}", band)

    def test_cooler_spend_gets_a_shorter_wait_and_a_week_with_room_gets_none(self):
        hot, mixed = self.project("other", "codex"), self.project("mixed")
        self.readings["codex"] = reading(90, 4.1, self.now)
        self.finish(hot, self.now, 4 * HOUR)
        self.finish(mixed, self.now, 4 * HOUR)
        hour = int(self.now // HOUR) * HOUR
        ledger = {"hours": {f"{hour}|claude|{mixed}": [100], f"{hour}|codex|{mixed}": [300]},
                  "models": {f"{hour}|claude|fixture": [100], f"{hour}|codex|fixture": [300]}}
        with patch.object(tokens, "load", return_value=ledger), patch.object(tokens, "price", side_effect=lambda p, m, v: v[0]):
            throttle.tick(self.now)
            state, settings = throttle.load(), board.registry()["settings"]
            hotter = throttle.project_status(hot, state, settings, self.now)
            blend = throttle.project_status(mixed, state, settings, self.now)
            cooler = self.status()
            self.assertGreater(hotter["lift_at"], blend["lift_at"])
            self.assertGreater(blend["lift_at"], cooler["lift_at"])
            self.assertAlmostEqual(blend["factor"], (cooler["factor"] + 3 * hotter["factor"]) / 4)
            self.read_at(self.now, used=35)
            throttle.tick(self.now)
            self.assertIsNone(self.status())
            self.assertTrue(usage.turn_hold(hot, now=self.now))

    def test_a_week_too_new_to_judge_still_counts_its_room_in_the_pool(self):
        # a review, Dec 16: left out of the sums, the pool was judged by the other week alone
        self.alt_available = False
        throttle.tick(self.now)
        self.assertTrue(self.status(), "Claude's week alone is over")
        self.alt_available = True
        self.readings["codex"] = reading(2, (HOUR - 1) / DAY, self.now)
        with patch.object(pool, "holds", side_effect=lambda key, now: 100 if key == "claude" else 1000):
            fresh = pool.week_position("codex", self.now)
            self.assertEqual((fresh["phase"], fresh["position"]), ("settling", 0))
            self.assertEqual(fresh["capacity"], 1000)
            throttle.tick(self.now)
            self.assertIsNone(self.status(), "the fresh week has the room Claude's lacks")
            self.assertIsNone(pool.week_position("codex", self.now + turbo.STALE + 1), "an old reading counts for nothing")
            self.readings["codex"] = reading(97, 7.01, self.now)        # past its reset, before the next reading
            even = pool.week_position("codex", self.now)
            self.assertEqual((even["position"], even["capacity"]), (0, 1000))
            self.assertAlmostEqual(even["left_hours"], (7 - 0.01) * 24)

    def test_inside_tolerance_even_the_hot_week_does_not_wait(self):
        self.readings["codex"] = reading(20, 4.1, self.now)
        self.read_at(self.now, used=99)
        blend, tolerance, _ = pool.blend([pool.week_position(key, self.now) for key in self.readings])
        self.assertGreater(blend, 0)
        self.assertLess(blend, tolerance)
        self.assertGreater(pool.pressure("claude", self.now), 50)
        throttle.tick(self.now)
        self.assertIsNone(self.status())

    def test_the_move_and_throttle_read_the_same_pressure(self):
        self.readings["codex"] = reading(35, 4.1, self.now)
        pick = {"model": "helper", "evidence": {"score": 50, "cost": 1}}
        with patch.object(board, "program_mode", return_value="auto"), \
                patch.object(board, "program_choices", return_value={"claude", "codex"}), \
                patch.object(pool, "agent_room", return_value=None), \
                patch.object(usage, "lead_scores", return_value=(50, 50)), \
                patch.object(selection, "main", return_value=pick), patch.object(selection, "resolve", return_value=pick):
            home = pool.week_position("claude", self.now)["pressure"]
            away = pool.week_position("codex", self.now)["pressure"]
            self.assertEqual(home, pool.pressure("claude", self.now))
            key, why = usage.pace_move(self.root, self.now)
            self.assertEqual(key, "codex", why)
            self.assertIn(f"pressure {home:.2f}", why)
            self.assertIn(f"has room ({away:.2f})", why)

    def test_dec16_replay_already_paces_codex_before_hour_twelve(self):
        # Latest logged readings at the checkpoints (Dec 15–16, PST).
        resets = {"claude": 1797634800, "codex": 1797960516}
        capacities = {"claude": 2043.54, "codex": 1971.47}
        checkpoints = (
            (1797398880, (1797384763, 68), (1797398200, 15)),  # Dec 15 21:28
            (1797398940, (1797384763, 68), (1797398200, 15)),  # Dec 15 21:29
            (1797442200, (1797432881, 70), (1797441978, 39)),  # Dec 16 09:30
            (1797474600, (1797473344, 78), (1797467734, 44)),  # Dec 16 18:30
            (1797481800, (1797474852, 79), (1797479518, 45)),  # Dec 16 20:30
        )
        hot = self.project("other", "codex")
        board.save_json(throttle.path(), {})
        observed = []
        for at, claude, codex in checkpoints:
            for key, (seen, used) in (("claude", claude), ("codex", codex)):
                self.readings[key] = {"at": seen, "windows": {"weekly": {"used": used, "resets_at": resets[key]}}}
            with patch.object(time, "time", return_value=at), \
                    patch.object(pool, "holds", side_effect=lambda key, now: capacities[key]):
                self.finish(hot, at)
                self.finish(self.root, at, 4 * HOUR)
                throttle.tick(at)
                cooler = self.status(at)
                self.assertTrue(cooler, "the blend is already over the line")
                mine = throttle.project_status(hot, throttle.load(), board.registry()["settings"], at)
                observed.append((cooler, mine))
        self.assertTrue(observed[0][1])
        self.assertGreater(observed[0][0]["weeks"]["codex"]["position"], 7)
        self.assertEqual(observed[1][1]["since"], checkpoints[0][0])
        for (cooler, hotter), positions, blend, ratio in (
                (observed[2], (1.845, 24.700), 13.068, 24.95),
                (observed[3], (4.488, 24.343), 14.237, 6.79)):
            self.assertAlmostEqual(cooler["blend"], blend, places=2)
            for key, position in zip(("claude", "codex"), positions):
                self.assertAlmostEqual(cooler["weeks"][key]["position"], position, places=2)
            self.assertAlmostEqual((hotter["factor"] - 1) / (cooler["factor"] - 1), ratio, places=2)
        self.assertIsNotNone(observed[-1][1])

    def test_helper_spend_during_a_wait_extends_it_once_and_a_new_turn_starts_clean(self):
        self.finish(self.root, self.now, 600)
        start = self.now - 600
        replies = {"claude": [(start - 1, 500), (start + 100, 1)], "codex": [(start + 200, 1)]}
        with patch.object(tokens, "recent_spend", return_value={str(self.root): replies}):
            throttle.tick(self.now)
            first = self.status()
            rate = sum(w["capacity"] * (1 - w["used"] / 100) / (w["reset"] - self.now)
                       for w in first["weeks"].values())
            self.assertAlmostEqual(first["lift_at"], start + 2 / rate)
            self.assertIn("its helpers", notices.throttle_band(self.root, "roadmap", board.registry()["settings"],
                                                              self.now, first))
            replies["claude"].append((self.now + 30, 1))
            throttle.tick(self.now + 60)
            later = self.status(self.now + 60)
            self.assertEqual(first["episode"], later["episode"])
            self.assertGreater(later["lift_at"], first["lift_at"] + 3000)
            throttle.tick(self.now + 60)
            self.assertEqual(self.status(self.now + 60)["lift_at"], later["lift_at"])
            # A provider can report a completed task before Colony releases the next turn.
            self.finish(self.root, self.now + 300, 60)
            overlap = self.status(self.now + 300)
            self.assertEqual(overlap["episode"], first["episode"])
            self.assertAlmostEqual(overlap["lift_at"], later["lift_at"])
            replies["claude"].append((self.now + 270, 1))
            throttle.tick(self.now + 360)
            extended = self.status(self.now + 360)
            self.assertGreater(extended["lift_at"], overlap["lift_at"])
            released = extended["lift_at"] + 1
            self.read_at(released, used=80)
            self.readings["codex"] = reading(80, 4.1, released)
            with patch.object(tokens, "scanned_through", return_value=released):
                throttle.tick(released)
            self.assertIsNone(self.status(released))
            self.finish(self.root, released + 120, 60)
            fresh = self.status(released + 120)
            self.assertNotIn("measured", fresh)
            self.assertGreater(fresh["factor"], 1)
            self.assertNotEqual(fresh["episode"], first["episode"])

    def test_quiet_time_inside_a_turn_counts_toward_the_wait_after_a_complete_scan(self):
        start = self.now - 12 * HOUR
        pace = dict(at=self.now, factor=1.25, reset=self.now + DAY, blend=6, weeks={
            "hot": dict(pressure=1.25, capacity=86400, used=0, reset=self.now + DAY, period_hours=168)})
        # One unit of cost lasts a second. The lead waits on a command between two short bursts.
        replies = {"hot": [(start + 60, 5), (self.now - 60, 5), (self.now, 5)]}
        def check(scan, old=None, rows=replies, now=self.now):
            return throttle._cooldown(pace, (start, self.now), old, now, rows, scanned=scan)
        first = check(self.now - 1)
        self.assertEqual(first["lift_at"], self.now + 3 * HOUR)
        self.assertEqual(check(self.now, rows={})["lift_at"], first["lift_at"])
        corrected = check(self.now, first)
        self.assertEqual(corrected["episode"], first["episode"])
        self.assertEqual(corrected["lift_at"], self.now + 30)
        # A helper on another provider filled that gap. Pacing applies to the whole project.
        busy = dict(replies, other=[(t, 1) for t in range(int(start), int(self.now), 60)])
        self.assertEqual(check(self.now, first, busy)["lift_at"], first["lift_at"])
        # Earlier quiet time cannot pay for a burst of expensive work that comes later.
        replies["hot"].append((self.now - 10, 600))
        metered = check(self.now, first)
        self.assertGreaterEqual(metered["lift_at"], self.now + 480)
        self.assertTrue(metered["measured"])
        replies["hot"].append((self.now + 10, 120))
        later = check(self.now + 10, metered, now=self.now + 10)
        self.assertAlmostEqual(later["lift_at"], metered["lift_at"] + 120)
        # A short follow-up must retain that late burst, even between usage scans.
        followup = (self.now + 20, self.now + 30)
        pending = throttle._cooldown(pace, followup, later, followup[1], replies)
        self.assertEqual(pending["lift_at"], later["lift_at"])
        covered = throttle._cooldown(pace, followup, pending, followup[1], replies, scanned=followup[1])
        self.assertEqual(covered["lift_at"], later["lift_at"])

    def test_countdown_waits_for_a_usage_check_and_keeps_one_hold_when_spending_rises(self):
        self.finish(self.root, self.now, 30)
        throttle.tick(self.now)
        first = self.status()
        due = first["lift_at"]
        self.assertTrue(usage.turn_hold(self.root, now=due))
        self.assertFalse(usage.turn_hold(self.root, now=due, person=True))
        self.assertIn("usage check", notices.throttle_turn(self.status(due)))
        # A scan that began before zero could have missed the last helper reply.
        with patch.object(tokens, "scanned_through", return_value=due - 2):
            throttle.tick(due + 1)
            self.assertTrue(usage.turn_hold(self.root, now=due + 1))
        self.read_at(due + 2, used=85)
        replies = {str(self.root): {"claude": [(due - 1, 0.1)]}}
        with patch.object(tokens, "recent_spend", return_value=replies), \
                patch.object(tokens, "scanned_through", return_value=due + 2):
            throttle.tick(due + 60)
        extended = self.status(due + 60)
        self.assertEqual(extended["episode"], first["episode"])
        self.assertEqual(extended["since"], first["since"])
        self.assertGreater(extended["base_factor"], first["factor"])
        self.assertGreater(extended["lift_at"], due + 60)
        end = extended["lift_at"] + 30
        with patch.object(tokens, "recent_spend", return_value=replies), \
                patch.object(tokens, "scanned_through", return_value=end):
            throttle.tick(end)
        self.assertFalse(usage.turn_hold(self.root, now=end))
        log = [json.loads(line) for line in (self.root / ".board" / throttle.LOG).read_text().splitlines()]
        self.assertEqual([e["type"] for e in log], ["held", "released"])
        self.assertEqual(log[-1]["waited"], round(end - self.now))

    def test_skip_still_works_while_waiting_for_the_check(self):
        self.finish(self.root, self.now, 30)
        throttle.tick(self.now)
        hold = self.status()
        at = hold["lift_at"] + 1
        self.assertTrue(throttle.let_run(self.root, hold["episode"], at))
        throttle.tick(at)
        self.assertFalse(usage.turn_hold(self.root, now=at))

    def test_measured_work_excludes_old_weeks_and_providers_with_room(self):
        pace = {"at": self.now, "factor": 2, "weeks": {
            "hot": dict(pressure=2, capacity=100, used=50, reset=self.now + HOUR, period_hours=2),
            "cool": dict(pressure=1, capacity=100, used=10, reset=self.now + HOUR, period_hours=2)}}
        spend = {"hot": [(self.now - HOUR - 1, 99), (self.now - 1, 5)], "cool": [(self.now, 100)]}
        start = self.now - DAY
        _, paid = throttle._deadlines(pace, (start, self.now), start, spend, None)
        self.assertAlmostEqual(paid - start, 360)

    def test_finishing_a_turn_installs_its_wait_before_continuation(self):
        from colony import cli, codex_remote, continuation
        at = int(self.now) + 1
        stamp = lambda moment: time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(moment))
        for program in ("claude", "codex"):
            with self.subTest(program=program):
                root = self.project(program, program)
                path = root / "fixture.jsonl"
                if program == "claude":
                    rows = [
                        {"type": "user", "timestamp": stamp(at - 60), "message": {"content": "[colony] Wake"}},
                        {"type": "user", "timestamp": stamp(at - 5), "message": {"content": [{"type": "tool_result"}]}},
                        {"type": "assistant", "timestamp": stamp(at - 1), "message": {"content": []}},
                    ]
                else:
                    rows = [
                        {"type": "event_msg", "timestamp": stamp(at - 60),
                         "payload": {"type": "task_started", "turn_id": "turn"}},
                        {"type": "event_msg", "timestamp": stamp(at - 1),
                         "payload": {"type": "task_complete", "turn_id": "turn"}},
                    ]
                path.write_text("".join(json.dumps(row) + "\n" for row in rows))
                throttle.tick(self.now)
                self.assertFalse(usage.turn_hold(root, now=at))
                payload = {"transcript_path": str(path), "turn_id": "turn", "session_id": "session"}
                with patch.object(board, "root_of", return_value=root), \
                        patch.object(cli, "_console_hook_allowed", return_value=True), \
                        patch.object(cli, "_hook_input", return_value=payload), \
                        patch.object(codex_remote, "accepts_hook", return_value=True), \
                        patch.object(context, "scoped", return_value=True), \
                        patch.object(context, "carry_reply", return_value=False), \
                        patch.object(providers.get(program), "turn_text", return_value=("turn", "Done.")), \
                        patch.object(time, "time", return_value=at), \
                        patch.object(continuation, "after_turn", side_effect=lambda root: self.assertTrue(usage.turn_hold(root))) as after:
                    self.assertEqual(cli.cmd_turn(SimpleNamespace(console=program)), 0)
                    after.assert_called_once_with(root)
                state = throttle.load()
                hold = throttle.project_status(root, state, board.registry()["settings"], at)
                lift = at + (hold["factor"] - 1) * 60
                self.assertAlmostEqual(hold["lift_at"], lift)
                self.assertTrue(usage.turn_hold(root, now=lift - 1))
                self.assertTrue(usage.turn_hold(root, now=lift))
                self.finish(root, at + 1, 61)
                self.assertEqual(throttle.load(), state, "a repeated end hook for the same start keeps the deadline")

    def test_the_bar_shows_the_even_pace_mark_and_hours(self):
        row = notices.gauge_row("Codex", 45, 21, position=24, ahead_hours=40.7, left_hours=132.72, accent="#10A37F")
        self.assertIn("class='g-row' style='--prov:#10A37F'><span>Codex</span>", row)
        self.assertIn("45% used, 21% at even pace, 24 points (41 h) ahead, 133 h left", row)
        self.assertIn("g-tick", row)
        row = notices.gauge_row("Codex", 45, 50, position=-5, ahead_hours=-8.4, left_hours=84)
        self.assertIn("5 points (8 h) behind, 84 h left", row)
        row = notices.gauge_row("Codex", 96, 93, position=0, ahead_hours=0, left_hours=12, on_schedule=True)
        self.assertIn("on schedule to use its week, 12 h left", row)

    def test_the_band_reads_the_record(self):
        reg = board.registry()
        self.assertNotIn("notice-throttle", board.render(reg, 0, "roadmap"))
        self.assertNotIn("Throttle on:", board.today_html(reg))
        throttle.tick(self.now)
        hold = self.status()
        self.assertEqual(hold["since"], self.now)
        self.assertEqual(set(hold["weeks"]), {"claude", "codex"})
        for key in self.readings:
            self.readings[key]["windows"]["weekly"]["used"] = 25
        page = board.render(reg, 0, "overview")
        self.assertIn("id='notice-throttle' open", page)
        self.assertEqual(page.count("class='g-row'"), 2)
        self.assertIn("class='g-row' style='--prov:#D97757'><span>Claude Code</span>", page)
        self.assertIn("class='g-row' style='--prov:#10A37F'><span>Codex</span>", page)
        self.assertIn(f"Together {hold['blend']:.1f} points ahead of pace, past the "
                      f"{hold['tolerance']:.1f}-point ({hold['tolerance_hours']:.1f} h) tolerance", page)
        self.assertIn(f"At this project’s spend mix ({hold['factor']:.1f}×)", page)
        self.assertIn("80% used, 57% at even pace, 23 points (38 h) ahead, 72 h left", page)
        self.assertIn("80% used, 59% at even pace, 21 points (36 h) ahead, 70 h left", page)
        turn = f"next automatic turn about {usage.when(hold['lift_at'])}"
        self.assertIn(f"<li>Next{turn[4:]}.</li>", page)
        self.assertIn(f"class='status-throttle muted'>Throttle: <span data-lift-at='{hold['lift_at']}'>{turn}", page)
        self.assertIn(f"plants</a> ({turn})", board.today_html(reg))
        header = board.render(reg, 0, "chat").split("<header class='slim'>", 1)[1].split("</header>", 1)[0]
        self.assertIn("id='notice-throttle'", header)
        self.assertIn(turn, header)
        self.assertIn("Only the next automatic turn waits.", header)
        self.assertIn("Colony checks usage every minute.", header)
        throttle.tick(self.now + 60)
        self.assertIsNone(self.status(self.now + 60))
        self.assertNotIn("Throttle on:", board.today_html(reg))

    def test_an_hour_after_the_person_writes_throttle_holds_automatic_turns_again(self):
        throttle.tick(self.now)
        self.assertTrue(self.status())
        said_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.now - 30 * 60))
        with patch.object(board, "now", return_value=said_at):
            board.said(self.root, "How are the seedlings?")
        board.said_reply(self.root, "Growing well.")
        reg = board.registry()
        self.assertIsNone(self.status(), "the recorded hold stands down immediately")
        self.assertFalse(usage.turn_hold(self.root, now=self.now))
        self.assertFalse(work.held(self.root))
        self.assertNotIn("id='notice-throttle'", board.render(reg, 0, "chat"))
        self.assertNotIn("Throttle on:", board.today_html(reg))
        throttle.tick(self.now)
        self.assertFalse(throttle.load()["projects"])
        later = self.now + 31 * 60
        throttle.tick(later)
        self.assertTrue(self.status(later), "an agent's reply does not extend the hour")
        self.assertIn("Throttle is holding", usage.turn_hold(self.root, now=later))
        with patch.object(time, "time", return_value=later):
            self.assertIn("id='notice-throttle'", board.render(reg, 0, "chat"))

    def test_a_held_week_in_its_first_two_days_shows_its_expected_mark(self):
        self.resets = self.now + 5.5 * DAY
        self.read_at(self.now, used=80)
        throttle.tick(self.now)
        self.assertAlmostEqual(self.status()["weeks"]["claude"]["expected"], 100 * 36 / 168, places=6,
                               msg="Turbo waits two days to judge pace; Throttle's bar shows where pace stands")
        page = board.render(board.registry(), 0, "roadmap")
        self.assertIn("points ahead of pace, past the", page)
        self.assertEqual(page.count("class='g-row'"), 2)
        self.assertEqual(page.count("class='g-tick'"), 2)
        self.assertIn("80% used, 21% at even pace, 59 points (98 h) ahead, 132 h left", page)

    def test_a_project_paused_by_the_person_is_not_held_by_throttle(self):
        board.pause_project(self.root)
        throttle.tick(self.now)
        self.assertIsNone(self.status(), "the person's pause holds it, not Throttle")
        self.assertNotIn("notice-throttle", board.render(board.registry(), 0, "roadmap"))
        board.resume_project(self.root)
        throttle.tick(self.now + 60)
        self.assertIsNotNone(self.status(self.now + 60))

    def test_throttle_holds_automatic_turns_without_stopping_work_or_the_persons_messages(self):
        self.state["state"] = "working"
        with patch.object(usage, "stop_turn") as stop:
            throttle.tick(self.now)
            usage.check()
            stop.assert_not_called()
        self.assertIn("Throttle is holding", usage.turn_hold(self.root))
        self.assertIn("Throttle is holding", work.held(self.root))
        self.assertIn("Throttle is holding", mail.blocker(self.root)["reason"])
        self.assertIn("Throttle is holding", context.unsafe(self.root))
        context.atomic_json(context.file(self.root), {"job": {"id": "move", "phase": "moved", "move_to": "codex"}})
        self.assertFalse(context.first_word(self.root))
        self.assertEqual(self.keys, [])
        self.assertEqual(usage.paused(), {})
        with patch.object(console, "ensure", return_value="test"), patch.object(console, "paste_into", return_value=True) as sent:
            self.assertEqual(board.Handler._chat_deliver(None, self.root, "Carry on"), (204, b""))
            sent.assert_called_once_with("test", "Carry on", answer=True, wait=board.CHAT_WAIT)
        outbox.put(self.root, "Earlier message", "waiting")
        with patch.object(console, "live", return_value=True), patch.object(console, "paste_into", return_value=True):
            self.assertEqual([row["text"] for row in outbox.deliver(self.root)], ["Earlier message"])
        self.assertIsNone(self.status(), "the board's message record also releases the hold")

    def test_let_it_run_now_requires_a_new_check_at_least_six_hours_later(self):
        throttle.tick(self.now)
        episode = self.status()["episode"]
        with patch.object(time, "time", return_value=self.now):
            self.assertIn("throttle_result=run-now", self.choose("run-now"))
        self.assertFalse(usage.turn_hold(self.root))
        self.assertFalse(self.status(self.now + throttle.RUN_FOR))
        throttle.tick(self.now + throttle.RUN_FOR - 1)
        self.assertIsNone(self.status(self.now + throttle.RUN_FOR - 1))
        throttle.tick(self.now + throttle.RUN_FOR)
        self.finish(self.root, self.now + throttle.RUN_FOR)
        self.assertNotEqual(self.status(self.now + throttle.RUN_FOR)["episode"], episode)
        self.read_at(self.now + throttle.RUN_FOR + 60, used=25)
        throttle.tick(self.now + throttle.RUN_FOR + 60)
        log = [json.loads(l) for l in (self.root / ".board" / throttle.LOG).read_text().splitlines()]
        self.assertEqual([(r["type"], r.get("by"), r.get("waited")) for r in log],
                         [("held", None, None), ("released", "person", 0), ("held", None, None),
                          ("released", "check", 60)], "each hold's start and end, for the live reading")
        self.assertEqual(set(log[0]["weeks"]), {"claude", "codex"})

    def test_off_for_project_and_off_everywhere_have_settings_links(self):
        other = self.project("pots")
        self.finish(other, self.now)
        throttle.tick(self.now)
        self.choose("off-project")
        s = board.registry()["settings"]
        self.assertFalse(usage.turn_hold(self.root))
        self.assertTrue(usage.turn_hold(other))
        self.assertIn("settings=throttle#project-throttle", notices.throttle_feedback(self.root, s, self.now, "off-project"))
        board.project_settings(self.root, {"throttle_enabled": "on"})
        throttle.tick(self.now + 60)
        self.choose("off-all")
        s = board.registry()["settings"]
        self.assertFalse(usage.turn_hold(other))
        self.assertIn("/settings#throttle", notices.throttle_feedback(self.root, s, self.now, "off-all"))
        throttle.tick(self.now + 120)
        self.assertFalse(throttle.load()["projects"])

    def test_off_until_first_reset_expires_without_changing_the_switch(self):
        throttle.tick(self.now)
        reset = self.readings["codex"]["windows"]["weekly"]["resets_at"]
        self.choose("off-until")
        s = board.registry()["settings"]
        self.assertFalse(usage.turn_hold(self.root))
        self.assertIn("/settings#throttle", notices.throttle_feedback(self.root, s, self.now, "off-until"))
        for now in (reset - 1, reset):
            # Readings here have new reset times. The prior choice still expires at the reset it displayed.
            self.resets = now + 2 * DAY
            self.read_at(now, used=80)
            self.readings["codex"] = reading(80, 5, now)
            throttle.tick(now)
            self.finish(self.root, now)
            self.assertEqual(bool(self.status(now)), now == reset)
        self.assertTrue(s["throttle_enabled"])

    def test_tell_me_scopes_are_per_kind_and_the_band_stays(self):
        throttle.tick(self.now)
        reset = self.status()["reset"]
        for choice, expected in (("tell-project", {str(self.root): reset}),
                                 ("tell-all", {str(self.root): reset, "": reset}),
                                 ("never", {str(self.root): reset, "": None}), ("each", {})):
            self.choose(choice)
            s = board.registry()["settings"]
            self.assertEqual(notices.silences(s, "throttle", self.now), expected)
            self.assertEqual(notices.silences(s, "turbo", self.now), {})
            band = notices.throttle_band(self.root, "roadmap", s, self.now, self.status())
            self.assertIn("id='notice-throttle'>", band)
            self.assertNotIn("id='notice-throttle' open", band)

    def test_hold_marks_and_the_chat_foot_use_the_recorded_hold(self):
        reg = board.registry()
        board.add_gate(self.root, "Keep the export?")
        page = board.render(reg, 0, "chat")
        self.assertNotIn("id='notice-throttle-foot'", page)
        self.assertNotIn("pace-mark throttle", page)
        throttle.tick(self.now)
        turn = notices.throttle_turn(self.status())
        page = board.render(reg, 0, "chat")
        self.assertEqual(page.count(f"aria-label='Throttle: {turn}'"), 2)
        self.assertLess(page.index("id='notice-throttle-foot'"), page.index("<details class='needs'"))
        self.assertLess(page.index("<details class='needs'"), page.index("id='composer'"))
        self.assertIn("id='notice-throttle-foot'>", page)
        self.assertNotIn(turn, page.split("id='notice-throttle-foot'", 1)[1].split("</details>", 1)[0])
        self.assertIn("value='run-now'", page.split("id='notice-throttle-foot'", 1)[1].split("</details>", 1)[0])
        before = notices.bands(self.root, "chat", reg["settings"], self.now)
        state = throttle.load()
        revised = state["projects"][str(self.root)]["lift_at"] = before["throttle_lift_at"] + 60
        board.save_json(throttle.path(), state)
        after = notices.bands(self.root, "chat", reg["settings"], self.now)
        self.assertEqual(after["throttle_lift_at"], revised)
        for field in ("work_bands", "chat_throttle"):
            self.assertIn(f"data-lift-at='{revised}'", after[field])

    def test_holds_stay_on_projects_and_out_of_the_inbox_and_counts(self):
        from colony import inbox
        throttle.tick(self.now)
        self.assertTrue(self.status())
        reg = board.registry()
        page = inbox.html(reg, part="colony")
        self.assertIn("Nothing from colony waits on you.", page)
        self.assertNotIn("inbox-throttle", page)
        self.assertNotIn("/usage#throttle", page)
        self.assertIn("aria-label='From colony: 0'", board.sidebar(reg, 0))
        self.assertEqual(json.loads(board.status_payload(reg, [self.root]))["own"], 0)
        self.assertNotIn("class='town'", board.today_html(reg))
        self.assertIn("Skip Throttle here for 6 hours", board.render(reg, 0, "overview"))


class ShortTest(TurboBase):
    """R256: while a program runs short, the pool places its leads' helpers where there is room."""
    def setUp(self):
        super().setUp()
        from colony import hand, pool, short
        self.short, self.pool = short, pool
        self.patch(providers, "of", lambda root: providers.get("claude"))
        self.patch(hand, "caught", lambda prov, root=None: True)
        self.goes, self.week, self.weight = {"program": "codex"}, {"claude": (82, self.now + 28 * HOUR)}, {"claude": 1.9}
        self.patch(pool, "choose", lambda root, tier, now=None: dict(self.goes))
        self.patch(pool, "week", lambda key: self.week.get(key, (None, None)))
        pressure = pool.pressure
        self.patch(pool, "pressure", lambda key, now=None: self.weight[key] if key in self.weight else pressure(key, now))

    def told(self):
        return [n for n in board.notes(self.root) if n.get("kind") == "short"]

    def test_a_one_percent_reading_minutes_into_the_week_does_not_run_short(self):
        self.week["codex"] = (1, self.now + 7 * DAY - 14 * 60)
        self.assertGreater(self.pool.pressure("codex", self.now), self.short.ON)
        self.assertFalse(self.short.running("codex", self.now))

    def test_an_above_threshold_week_past_its_first_day_runs_short(self):
        self.week["codex"] = (17, self.now + 6 * DAY - 14 * 60)
        self.assertTrue(self.short.running("codex", self.now))

    def test_a_lead_on_a_week_running_short_is_told_once_quietly_to_hand_its_work_out(self):
        # Dec 10: Claude at 82% a day from its reset, 70% of its day in its leads' own turns, Codex at 57%
        self.assertEqual(self.short.tick(self.now), [("claude", "short"), (self.root, "told")])
        [n] = self.told()
        self.assertTrue(n.get("quiet"), "heard on its next turn: it wakes no one")
        self.assertEqual(self.keys, [])
        for said in ("Claude Code's week is on course to run out before it resets", "(82% used), and Codex has room",
                     "While your own turns use Claude Code's week", "builds, fixes, reviews, tests, investigations",
                     "chooses each one's program as it starts"):
            self.assertIn(said, n["text"])
        self.assertEqual(self.short.tick(self.now + 60), [], "once a stretch")
        self.assertEqual(len(self.told()), 1)
        self.assertIn(f"Running short of its reset: the pool places helpers where a week has room "
                      f"(told: {self.root.name})", turbo.report(self.now + 60))

    def test_nothing_is_said_where_its_helpers_stay_home_or_the_week_has_room(self):
        self.goes["program"] = "claude"
        self.assertEqual(self.short.tick(self.now), [("claude", "short")], "running short, but its helpers stay home")
        self.assertEqual(self.told(), [])
        self.assertIn("no lead here has helpers colony places elsewhere", turbo.report(self.now))
        self.weight["claude"] = 0.7
        self.assertEqual(self.short.tick(self.now + 60), [("claude", "over")])
        self.goes["program"], self.weight["claude"] = "codex", 1.05
        self.assertEqual(self.short.tick(self.now + 120), [], "short of running out by a tenth: not yet")
        self.assertEqual(self.told(), [])
        self.weight["claude"] = None
        self.assertEqual(self.short.tick(self.now + 180), [], "no reading: nothing")

    def test_no_lead_hears_another_program_has_room_while_that_one_runs_short_too(self):
        self.week["codex"], self.weight["codex"] = (67, self.now + 3 * DAY), 1.49
        self.assertEqual(self.short.tick(self.now), [("claude", "short"), ("codex", "short")])
        self.assertEqual(self.told(), [])
        self.weight["codex"] = 0.7
        self.assertEqual(self.short.tick(self.now + 60), [(self.root, "told"), ("codex", "over")])

    def test_a_lead_whose_console_is_stopped_or_asleep_hears_once_it_runs(self):
        for state in ({"state": "off", "lines": []}, {"state": "idle", "asleep": True, "lines": []}):
            self.state = state
            self.short.tick(self.now)
            self.assertEqual(self.told(), [], f"it spends nothing: {state}")
        self.state = {"state": "working", "lines": []}
        self.assertEqual(self.short.tick(self.now + 60), [(self.root, "told")])

    def test_it_lasts_to_the_reset_unless_the_week_has_plainly_room_again(self):
        self.short.tick(self.now)
        [n] = self.told()
        self.weight["claude"] = 0.9
        self.assertEqual(self.short.tick(self.now + 60), [], "back under the line but close: it holds, no flapping")
        self.weight["claude"] = 0.7
        self.assertEqual(self.short.tick(self.now + 120), [("claude", "over")])
        self.assertFalse(turbo.unheard(self.root, n["id"]), "never heard: let go")
        self.assertNotIn(n["id"], [x["id"] for x in board.open_notes(self.root)])
        self.assertEqual([x for x in board.notes(self.root) if x.get("kind") == "short-end"], [], "nothing to take back")

        self.weight["claude"] = 1.9
        self.short.tick(self.now + 180)
        n = self.told()[-1]
        board.delivered(self.root, [n])
        self.week["claude"] = (1, self.now + 7 * DAY)                    # its week turns over
        self.weight["claude"] = 1.18
        self.assertEqual(self.short.tick(self.now + 240), [("claude", "over")])
        [end] = [x for x in board.notes(self.root) if x.get("kind") == "short-end"]
        self.assertTrue(end.get("quiet"))
        self.assertIn("Claude Code's week has turned over: your own turns on it are no longer short", end["text"])

    def test_turbo_pushing_a_week_ends_the_short_stretch_and_tells_its_lead(self):
        resets = self.now + 10 * HOUR
        self.week["claude"] = (84, resets)
        self.short.tick(self.now)
        [n] = self.told()
        board.delivered(self.root, [n])

        now = self.now + 60
        self.weight["claude"] = 0.86
        turbo.save({"claude": dict(on=True, hold=False, at=now, resets_at=resets)})
        self.assertEqual(self.short.tick(now), [("claude", "over")])
        [end] = [x for x in board.notes(self.root) if x.get("kind") == "short-end"]
        self.assertTrue(end.get("quiet"))
        self.assertIn("Claude Code's week has room to its reset again", end["text"])

    def test_turbo_holding_a_week_leaves_its_short_stretch_on(self):
        resets = self.now + 10 * HOUR
        self.week["claude"] = (84, resets)
        self.short.tick(self.now)

        now = self.now + 60
        turbo.save({"claude": dict(on=True, hold=True, at=now, resets_at=resets)})
        self.assertEqual(self.short.tick(now), [])
        self.assertTrue(self.short.load()["claude"]["on"])

    def test_in_its_last_day_it_lasts_to_the_reset_though_its_recent_pace_leaves_room(self):
        # Dec 11: in the last day pressure follows the last three hours, which the leads' handing out lowers
        self.week["claude"] = (84, self.now + 10 * HOUR)
        self.short.tick(self.now)
        self.weight["claude"] = 0.01
        self.assertEqual(self.short.tick(self.now + HOUR), [], "its own effect doesn't end it")
        self.assertEqual(self.short.tick(self.now + 9 * HOUR), [])
        self.assertEqual(self.short.tick(self.now + 10 * HOUR + 60), [("claude", "over")], "the reset does")
        self.week["claude"] = (12, self.now + 6 * DAY)
        self.weight["claude"] = 1.9
        self.short.tick(self.now + 11 * HOUR)
        self.weight["claude"] = 0.7
        self.assertEqual(self.short.tick(self.now + 12 * HOUR), [("claude", "over")], "before its last day, room ends it")

    def test_a_week_used_up_stays_short_to_its_reset_and_tells_no_one_new(self):
        # Jan 1, 2027: at 100% the leads were told the week had room again
        self.week["claude"] = (100, self.now + 3 * HOUR)
        self.assertEqual(self.short.tick(self.now), [], "used up already: nothing to warn of")
        self.week["claude"] = (96, self.now + 3 * HOUR)
        self.short.tick(self.now)
        [n] = self.told()
        board.delivered(self.root, [n])
        self.week["claude"] = (100, self.now + 3 * HOUR)
        self.assertEqual(self.short.tick(self.now + 60), [])
        self.assertEqual([x for x in board.notes(self.root) if x.get("kind") == "short-end"], [])
        self.week["claude"] = (0, self.now + 7 * DAY)
        self.assertEqual(self.short.tick(self.now + 3 * HOUR), [("claude", "over")])
        [end] = [x for x in board.notes(self.root) if x.get("kind") == "short-end"]
        self.assertIn("has turned over", end["text"])

        self.week["claude"] = (96, self.now + 3 * DAY)
        self.state = {"state": "off", "lines": []}
        self.short.tick(self.now)
        self.week["claude"] = (100, self.now + 3 * DAY)
        self.state = {"state": "working", "lines": []}
        self.assertEqual(self.short.tick(self.now + 60), [], "on course to run out is no longer true")

    def test_a_week_turned_over_starts_afresh_however_close(self):
        self.short.tick(self.now)
        self.week["claude"] = (40, self.now + 5 * DAY)
        self.weight["claude"] = 0.95
        self.assertEqual(self.short.tick(self.now + 60), [("claude", "over")], "a new week is judged by ON again")


class AdviceTest(TurboBase):
    """Research advice: once a turbo day, colony asks the program's consultant, apart from the project's agent, and
    leaves its answer in the project as a report with one quiet note. The agent decides what to do with it."""

    def report_of(self, n):
        [path] = [e["report"] for e in board.read(self.root, turbo.LOG) if e.get("note") == n["id"]]
        return Path(path)

    def day(self, t):
        return time.strftime("%Y-%m-%d", time.localtime(t))

    def test_in_a_private_project_the_report_stays_out_of_its_git(self):
        # First Shift, Dec 22: its repository is shared, and the report sat there ready to be committed
        f = self.root / ".board" / "settings.json"
        f.parent.mkdir(exist_ok=True)
        f.write_text(json.dumps(dict(json.loads(f.read_text()) if f.exists() else {}, private=True)))
        for _ in range(2):
            path = turbo.keep(self.root, "Claude Code", "m", "high", "advice", self.now)
        self.assertTrue(path.exists())
        self.assertNotIn("research", self.git("status", "--porcelain", "-uall"))
        exclude = (self.root / ".git" / "info" / "exclude").read_text()
        self.assertEqual(exclude.count("research/turbo-advice-*.md"), 1, "said once")
        (self.root / "research" / "mine.md").write_text("the project's own")
        self.assertIn("research/mine.md", self.git("status", "--porcelain", "-uall"), "its own research is its own")

    def test_once_a_turbo_day_as_a_report_and_a_quiet_note_with_nothing_typed(self):
        board.project_settings(self.root, {"turbo_deeper": "off"})            # stronger models only: turbo types nothing
        self.assertIn((self.root, "research advice"), turbo.tick(self.now))
        self.assertEqual(len(self.consulted), 1)
        [n] = self.advice_notes()
        self.assertTrue(n.get("quiet"), "it waits for the agent's next turn")
        path = self.report_of(n)
        self.assertEqual(path, self.root / "research" / f"turbo-advice-{self.day(self.now)}.md")
        self.assertIn(str(path), n["text"], "the note points at the report")
        report = path.read_text()
        self.assertIn(self.answer["text"], report)
        self.assertIn("from this project's agent while Claude Code had spare weekly capacity", report)
        self.assertTrue(report.rstrip().endswith(supports.NOTICE), "it ends with the safety line")
        self.assertIn("?? research/", self.git("status", "--porcelain"), "left to the agent: nothing is committed")
        monitor.Watcher().mail()
        self.assertEqual(self.keys, [], "nothing is typed into its console")
        self.read_at(self.now + DAY)
        turbo.tick(self.now + DAY)
        self.assertEqual(len(self.consulted), 1, "a day on, but the last hasn't reached the agent: none piles up behind it")
        out = self.cli("notes", "--deliver").stdout                            # its next turn
        self.assertIn("Research advice colony asked for, apart from you:", out)
        self.assertIn(board.ADVICE, out)
        self.assertNotIn("Suggestions left for you earlier", out, "never passed off as an old suggestion")
        self.assertEqual(self.cli("noted", n["id"], "Worth a look once R3 starts").returncode, 0)
        mine = self.root / "research" / f"turbo-advice-{self.day(self.now + DAY)}.md"
        mine.write_text("the agent's own notes\n")
        turbo.tick(self.now + DAY)
        self.assertEqual(len(self.consulted), 2, "heard, and a day on: once more")
        second = self.advice_notes()[1]
        self.assertEqual(self.report_of(second).name, f"turbo-advice-{self.day(self.now + DAY)}-2.md")
        self.assertEqual(mine.read_text(), "the agent's own notes\n", "never over a file already there")
        board.delivered(self.root, [second])
        self.read_at(self.now + DAY + HOUR)
        turbo.tick(self.now + DAY + HOUR)
        self.assertEqual(len(self.consulted), 2, "heard, but not again within the day")
        self.read_at(self.now + DAY + HOUR + 60, used=80)
        self.assertEqual(turbo.tick(self.now + DAY + HOUR + 60), [("claude", "off")])
        self.read_at(self.now + DAY + HOUR + 120)
        turbo.tick(self.now + DAY + HOUR + 120)
        self.assertEqual(len(self.consulted), 2, "behind again the same day: at most once a day, episodes aside")
        self.assertEqual(self.keys, [])
        self.assertIn("plants: stronger models; research advice ", turbo.report(self.now + DAY + HOUR + 120))

    def test_its_brief_is_the_projects_own_words_and_work_then_the_question(self):
        board.project_settings(self.root, {"turbo_research": "on", "turbo_topic": "companion planting"})
        (self.root / "ROADMAP.md").write_text(ROADMAP.replace("- [ ] R3 reminders", "- [ ] R3 reminders\n  by first frost dates"))
        self.commit("R2 water log: daily entries")
        turbo.tick(self.now)
        [asked] = self.consulted
        self.assertEqual((asked["model"], asked["effort"]), ("claude-opus-5-5", "max"), "the program's consultant pick")
        self.assertEqual(asked["project"], self.root, "it reads the project by path, read-only, where its program allows")
        for words in ("apart from the project's own agent", "in the person's words\nA tool for my plants.",
                      "M1 — v1: it works for me", "- R1 (done) add plants", "- R2 (under way) water log",
                      "- R3 (to do) reminders: by first frost dates", "- R2 water log: daily entries", "- start",
                      "companion planting", "never in its place", "nobody has considered", "purpose, not its topic",
                      "At most two suggestions", "under 400 words", "the single word NONE", "don't survey it"):
            self.assertIn(words, asked["brief"])

    def test_nothing_standing_out_or_a_failed_answer_leaves_nothing_to_weigh(self):
        self.answer = {"text": "NONE.", "cost": 0.2, "usage": {}, "error": None}
        turbo.tick(self.now)
        self.assertEqual((len(self.consulted), self.advice_notes()), (1, []))
        self.assertFalse((self.root / "research").exists())
        self.assertIn("(nothing stood out)", turbo.report(self.now))
        self.answer = {"text": "", "cost": None, "usage": {}, "error": "TimeoutExpired"}
        self.read_at(self.now + DAY)
        turbo.tick(self.now + DAY)
        self.assertEqual((len(self.consulted), self.advice_notes()), (2, []))
        self.assertIn("research advice for plants: TimeoutExpired", turbo.report(self.now + DAY))
        self.read_at(self.now + DAY + 60)
        turbo.tick(self.now + DAY + 60)
        self.assertEqual(len(self.consulted), 2, "tried again tomorrow, not every minute")

    def test_none_with_consulting_off_its_own_turbo_off_paused_or_while_it_waits_on_the_person(self):
        board.set_setting("consult", "off")
        turbo.tick(self.now)
        self.assertEqual((self.consulted, self.advice_notes()), ([], []), "consulting off: no advice")
        self.assertFalse((self.root / "research").exists())
        board.set_setting("consult", "on")
        for k in ("turbo_models", "turbo_deeper", "turbo_research"):
            board.project_settings(self.root, {k: "off"})
        self.read_at(self.now + 60)
        turbo.tick(self.now + 60)
        self.assertEqual(self.consulted, [], "turbo turned off for this project: none")
        board.project_settings(self.root, {"turbo_models": "on"})
        usage.folder().mkdir(parents=True, exist_ok=True)
        (usage.folder() / "paused.json").write_text(json.dumps({str(self.root): {"provider": "claude", "window": "5-hour"}}))
        self.read_at(self.now + 120)
        turbo.tick(self.now + 120)
        self.assertEqual(self.consulted, [], "paused at its program's usage limit: none")
        (usage.folder() / "paused.json").write_text("{}")
        gate = board.add_gate(self.root, "Which pot for the water log?", item="R2")
        self.read_at(self.now + 180)
        turbo.tick(self.now + 180)
        self.assertEqual(self.consulted, [], "its only startable work waits on the person: it waits too")
        board.clear_gate(self.root, gate["id"])
        self.read_at(self.now + 240)
        self.assertIn((self.root, "research advice"), turbo.tick(self.now + 240))

    def test_it_runs_beside_the_watchers_minute_never_twice_at_once(self):
        self.patch(turbo, "background", REAL_BACKGROUND)
        go = threading.Event()

        def slow(brief, model, effort, project, price=None):
            self.consulted.append(dict(project=project))
            go.wait(30)
            return dict(self.answer)

        def finish():
            go.set()
            for t in threading.enumerate():
                if t.name == "colony-turbo-advice":
                    t.join(30)
        self.patch(providers.get("claude"), "consult", slow)
        other = Path(self.tmp.name) / "seeds"
        other.mkdir()
        (other / "ROADMAP.md").write_text(ROADMAP)
        board.track(other)
        try:                                    # released here, while this test's board still stands, whatever happens
            began = time.monotonic()
            done = turbo.tick(self.now)
            self.assertLess(time.monotonic() - began, 10, "the watcher's minute goes on while the model thinks")
            self.assertIn((self.root, "research advice"), done)
            self.assertNotIn((other, "research advice"), done, "one at a time for a program")
            self.assertFalse(turbo.advise(self.root, "claude", self.now + 2 * DAY), "never twice at once")
            self.assertIn("research advice asked", turbo.report(self.now))
            finish()
            self.assertEqual((len(self.consulted), len(self.advice_notes())), (1, 1))
            self.read_at(self.now + 60)
            self.assertIn((other, "research advice"), turbo.tick(self.now + 60), "then the next")
        finally:
            finish()
        self.assertEqual(len(self.consulted), 2)


class StrongerModelsTest(TurboBase):
    """Stronger models come once a turbo episode, through the console's idle reload, and leave the same way."""

    def setUp(self):
        super().setUp()
        from colony import intelligence
        rows = intelligence.records(json.loads(Path(bench.__file__).with_name("data").joinpath("aa-pairs.json").read_text()))
        models = {"claude": ["claude-opus-5-5", "claude-sonnet-5-5"], "codex": ["gpt-6.1-sol"]}
        levels = ["low", "medium", "high", "xhigh", "max"]
        for obj, name, value in ((bench, "records", lambda: rows),
                                 (bench, "lineup", lambda: [(f, m, m, levels) for f, ms in models.items() for m in ms]),
                                 (providers, "available", lambda p: [(m, m) for m in models[providers.key(p)]]),
                                 (providers, "efforts_of", lambda p, m: levels)):
            self.patch(obj, name, value)
        claude = providers.get("claude")
        self.name = console.session_name(self.root)
        self.patch(type(claude), "version", lambda self: None)
        self.patch(console, "running_version", lambda name: None)
        self.patch(console, "running", lambda name: name == self.name)
        self.patch(console, "stale", REAL_STALE)
        console.COMMAND = None                  # the real command is read, never started (BoardBase puts it back)
        selection.reconcile()
        bench.write_helpers(self.root)
        self.base = {r: selection.pair(selection.main(self.root) if r == "main" else selection.helper(self.root, r))
                     for r in ("main", "routine", "step-up", "chores", "rote")}
        console._started(self.name, console.fingerprint(self.root))           # its console, as started before turbo
        self.assertIsNone(console.stale(self.root))

    def seats(self):
        return {r: selection.pair(selection.main(self.root) if r == "main" else selection.helper(self.root, r))
                for r in ("main", "routine", "step-up", "chores", "rote")}

    def routine_file(self):
        return (self.root / ".claude" / "agents" / "colony-routine.md").read_text()

    def test_they_come_once_through_the_idle_reload_and_leave_the_same_way(self):
        self.assertIn((self.root, "stronger models"), turbo.tick(self.now))
        up = self.seats()
        by_role = selection.pools(selection.read())
        for role in ("main", "routine"):
            self.assertNotEqual(up[role], self.base[role], f"{role}: stronger")
            want = selection.recommended("claude", role, 1, by_role, (), held=self.base[role])
            self.assertEqual(up[role], selection.pair(want), f"{role}: Auto two positions toward Intelligence")
        self.assertEqual({r: up[r] for r in ("step-up", "chores", "rote")}, {r: self.base[r] for r in ("step-up", "chores", "rote")},
                         "step-up is already at the ceiling; chores and rote are left unboosted")
        self.assertIn(f"model: {up['routine']['model']}", self.routine_file())
        self.assertTrue(selection.main(self.root)["why"].startswith("Turbo: Intelligence +2 while "))
        self.assertEqual(selection.helper(self.root, "routine")["evidence"]["balance"], 1)
        self.assertEqual(console.stale(self.root), "its settings or helper tiers changed",
                         "one reload is due, which the watcher makes only once the console sits idle and untouched")
        self.assertEqual(self.turbo_notes(), [], "the deeper work waits for the stronger models")
        console._started(self.name, console.fingerprint(self.root))           # the watcher's idle reload
        turbo.tick(self.now + 60)
        self.assertEqual(len(self.turbo_notes()), 1, "then it hears")
        (self.root / "ROADMAP.md").write_text(ROADMAP.replace("[~]", "[x]").replace("[ ]", "[x]"))
        self.read_at(self.now + 120)
        turbo.tick(self.now + 120)
        self.assertEqual(self.seats(), up, "kept for the episode, even once its queued work is done")
        self.assertIsNone(console.stale(self.root), "no second reload in an episode")
        self.read_at(self.now + 180, used=80)
        self.assertIn(("claude", "off"), turbo.tick(self.now + 180))
        self.assertEqual(self.seats(), self.base, "turbo over: Auto's own picks")
        self.assertIn(f"model: {self.base['routine']['model']}", self.routine_file())
        self.assertEqual(console.stale(self.root), "its settings or helper tiers changed",
                         "it goes back to its usual model and helpers at its next idle reload")
        console._started(self.name, console.fingerprint(self.root))           # the watcher's idle reload
        self.assertIsNone(console.stale(self.root))

    def test_a_week_on_course_to_run_out_drops_them_for_the_rest_of_its_last_stretch(self):
        # Dec 10: a boosted routine pick outscored Codex's usual one, so the pool kept helpers on a Claude week running out
        self.resets = self.now + 10 * HOUR
        self.read_at(self.now, used=90)
        self.patch(turbo, "rate", lambda key, now: 0.5)                       # on course for 95%
        turbo.tick(self.now)
        self.assertNotEqual(self.seats()["routine"], self.base["routine"], "its last stretch with room: stronger")
        console._started(self.name, console.fingerprint(self.root))           # the watcher's idle reload
        self.patch(turbo, "rate", lambda key, now: 10)                        # it would run out hours early
        self.read_at(self.now + HOUR, used=93)
        turbo.tick(self.now + HOUR)
        self.assertEqual(self.seats(), self.base, "Auto's own picks: helpers at once")
        self.assertIn(f"model: {self.base['routine']['model']}", self.routine_file())
        self.assertEqual(console.stale(self.root), "its settings or helper tiers changed", "its agent by the idle reload")
        console._started(self.name, console.fingerprint(self.root))
        self.patch(turbo, "rate", lambda key, now: 0.2)                       # the hold works: its recent rate falls
        self.read_at(self.now + 2 * HOUR, used=93)
        turbo.tick(self.now + 2 * HOUR)
        self.assertEqual(self.seats(), self.base, "not again this episode")
        self.assertIsNone(console.stale(self.root), "no reload back and forth")

    def test_a_model_with_its_own_week_stays_with_the_top_roles_even_in_turbo(self):
        # Nov 21 let Fable into main agents in turbo's spare stretches; Nov 20-24 it ran out in 3.8 days, 93% to them
        fable = "claude-fable-5-2"
        models, levels = ["claude-opus-5-5", "claude-sonnet-5-5", fable], ["low", "medium", "high", "xhigh", "max"]
        self.patch(bench, "lineup", lambda: [("claude", m, m, levels) for m in models])
        self.patch(providers, "available", lambda p: [(m, m) for m in models] if providers.key(p) == "claude" else [])
        self.patch(bench, "standings", lambda rows=None: [      # the repository's records predate Fable 5.2
            {"model": m, "pair": {"model": m, "effort": e, "family": "claude", "score": sc, "cost": c, "version": "v5"}}
            for m, e, sc, c in ((fable, "max", 64.6, 26.5), (fable, "high", 61.0, 11.0), (fable, "low", 53.9, 3.1),
                                ("claude-opus-5-5", "max", 59.1, 10.0), ("claude-opus-5-5", "xhigh", 57.4, 6.0),
                                ("claude-opus-5-5", "medium", 48.2, 2.5), ("claude-sonnet-5-5", "high", 50.0, 2.0),
                                ("claude-sonnet-5-5", "xhigh", 53.0, 4.4),
                                ("claude-sonnet-5-5", "low", 40.0, 0.8))])
        self.patch(usage, "scarce", lambda key: {fable: "Fable 5.2"} if key == "claude" else {})
        selection.reconcile()
        bench.write_helpers(self.root)
        self.assertNotEqual(self.seats()["main"]["model"], fable, "outside turbo it is the top roles' only")
        console._started(self.name, console.fingerprint(self.root))
        turbo.tick(self.now)
        up = self.seats()
        self.assertNotEqual(up["main"]["model"], fable, "and in turbo too: the main agent's pick is from the rest")
        self.assertNotEqual(up["routine"]["model"], fable, "routine work never has it")
        self.assertIn(up["main"]["model"], ("claude-opus-5-5", "claude-sonnet-5-5"))
        # a boosted model that comes to have a week of its own goes back, by the idle reload, and not again this episode
        console._started(self.name, console.fingerprint(self.root))           # the watcher's idle reload
        boosted = up["main"]["model"]
        self.patch(usage, "scarce", lambda key: {fable: "Fable 5.2", boosted: "it"} if key == "claude" else {})
        self.assertNotEqual(self.seats()["main"], up["main"], "its room gone: at once")
        self.read_at(self.now + 60)
        turbo.tick(self.now + 60)
        self.assertTrue(console.stale(self.root), "back by the idle reload")
        self.patch(usage, "scarce", lambda key: {fable: "Fable 5.2"} if key == "claude" else {})
        self.read_at(self.now + 120)
        turbo.tick(self.now + 120)
        self.assertNotEqual(self.seats()["main"], up["main"], "and not again this episode: no reload back and forth")
        self.assertNotEqual(self.seats()["routine"], up["routine"], "routine's boost on that model goes the same way")

    def test_unticked_mid_turbo_they_go_by_the_idle_reload_and_dont_come_back_that_episode(self):
        turbo.tick(self.now)
        console._started(self.name, console.fingerprint(self.root))
        board.project_settings(self.root, {"turbo_models": "off"})
        turbo.tick(self.now + 60)
        self.assertEqual(self.seats(), self.base)
        self.assertTrue(console.stale(self.root), "back at its next idle reload")
        board.project_settings(self.root, {"turbo_models": "on"})
        turbo.tick(self.now + 120)
        self.assertEqual(self.seats(), self.base, "at most one change an episode")

    def test_turbo_runs_in_the_watcher_and_starting_it_stands_nothing_down(self):
        # Turbo is colony's own code in the watcher's minute: starting the watcher once stood it down, ending its
        # episode for nothing until the next minute began another.
        turbo.tick(self.now)
        up = self.seats()
        self.assertNotEqual(up, self.base)
        console._started(self.name, console.fingerprint(self.root))           # reloaded onto them
        with patch.object(monitor.threading, "Thread"):                        # no watcher thread in a test
            monitor.start()
        self.assertEqual(self.seats(), up, "starting the watcher: turbo goes on")
        self.assertIsNone(console.stale(self.root), "nothing to reload")
        self.assertNotIn("isn't running", turbo.line("claude"))
        w = monitor.Watcher()
        with patch.object(turbo, "tick", wraps=turbo.tick) as ticked:
            w.usage_checked = 0
            w.usage()
        ticked.assert_called_once()
        self.assertEqual(self.seats(), up)

    def test_lasting_trouble_stands_it_down_and_a_new_turn_reloads_nothing_the_console_already_runs(self):
        turbo.tick(self.now)
        up = self.seats()
        console._started(self.name, console.fingerprint(self.root))
        w = monitor.Watcher()
        with patch.object(turbo, "tick", side_effect=RuntimeError("a surprise")):
            w.usage_checked = 0
            w.usage()
            self.assertEqual(self.seats(), up, "a passing trouble changes nothing")
            state = turbo.load()
            state["claude"]["at"] = time.time() - turbo.FRESH - 60
            turbo.save(state)
            w.usage_checked = 0
            w.usage()
        self.assertEqual(self.seats(), self.base, "lasting: it stands down")
        self.assertTrue(console.stale(self.root), "back at its next idle reload")
        self.read_at(time.time())
        turbo.tick(time.time())                                                # back, and still behind: a new turn
        self.assertEqual(self.seats(), up)
        self.assertIsNone(console.stale(self.root), "the console already runs them: no reload into the same")

    def test_ending_survives_one_projects_trouble(self):
        turbo.tick(self.now)
        console._started(self.name, console.fingerprint(self.root))
        self.read_at(self.now + 60, used=80)
        with patch.object(bench, "write_helpers", side_effect=ValueError("no models listed")):
            self.assertIn(("claude", "off"), turbo.tick(self.now + 60))
        self.assertFalse(turbo.load()["claude"]["on"])
        self.assertIn("ValueError: no models listed", turbo.report())

    def test_a_console_whose_record_moved_on_before_this_fix_still_goes_back(self):
        turbo.tick(self.now)
        boosted = console.fingerprint(self.root)
        self.read_at(self.now + 60, used=80)
        turbo.tick(self.now + 60)
        console._record(lambda have: have.__setitem__(self.name, {"fingerprint": console.fingerprint(self.root),
                                                                   "ran": boosted, "at": time.time()}))
        self.assertTrue(console.stale(self.root), "what its process runs is what counts")

    def test_the_watcher_reloads_it_back_only_once_it_sits_idle_and_untouched(self):
        turbo.tick(self.now)
        console._started(self.name, console.fingerprint(self.root))
        self.read_at(self.now + 60, used=80)
        turbo.tick(self.now + 60)
        reloaded, screen = [], {"state": "working", "lines": []}
        self.patch(console, "reload", lambda root, name, label=None: reloaded.append(name))
        self.patch(console, "snapshot", lambda root, lines=1, name=None: screen)
        self.patch(console, "drafting", lambda name: False)
        self.patch(console, "attached", lambda name: False)
        self.patch(console, "room", lambda: True)
        w = monitor.Watcher()

        def minute(**after):
            w.current_checked = 0
            w.idle_since = {k: v - after.get("idle", 0) for k, v in w.idle_since.items()}
            w.current()
        minute()
        self.assertEqual(reloaded, [], "nothing in the middle of work is touched")
        screen["state"] = "idle"
        minute()
        minute(idle=monitor.RELOAD_AFTER + 1)
        self.assertEqual(reloaded, [self.name], "idle a few minutes, nothing typed, no one at it: back to its usual seats")

    def test_a_pinned_seat_is_left_to_its_pin(self):
        board.project_settings(self.root, {"model": "claude-sonnet-5-5", "effort": "low"})
        turbo.tick(self.now)
        self.assertNotIn("main", self.mine().get("boost", {}), "turbo doesn't claim a seat the person pinned")
        self.assertEqual(selection.pair(selection.main(self.root)), {"model": "claude-sonnet-5-5", "effort": "low"})

    def test_research_advice_comes_from_its_programs_consultant_as_auto_picks_it(self):
        self.patch(consult, "auto", REAL_AUTO)
        board.set_setting("consultants", "claude=claude-sonnet-5-5:low")          # the person's own, for their decisions
        self.assertIn((self.root, "research advice"), turbo.tick(self.now))
        auto = selection.consultant("claude", automatic=True)
        [asked] = self.consulted
        self.assertEqual((asked["model"], asked["effort"]), (auto["model"], auto["effort"]))
        self.assertNotEqual((asked["model"], asked["effort"]), ("claude-sonnet-5-5", "low"))
        ceiling = max(x["score"] for x in intelligence.pairs(bench.standings()) if x["family"] == "claude")
        best = [x for x in intelligence.pairs(bench.standings()) if (x["model"], x["effort"]) == (auto["model"], auto["effort"])]
        self.assertGreaterEqual(best[0]["score"], ceiling - intelligence.SPREAD)

    def test_a_rejected_model_is_never_turbos_pick(self):
        turbo.tick(self.now)
        up = self.seats()
        with selection.transaction() as state:
            state["rejected"].append(up["main"]["model"])
        self.assertNotEqual(selection.pair(selection.main(self.root)), up["main"], "the person's rejection wins")


class SupplyTest(TurboBase):
    """R182 (a): each project's state, logged as it changes; and (b): what each week finished, and how it held."""

    def setUp(self):
        super().setUp()
        supply.forget()
        self.addCleanup(supply.forget)
        self.why = {"held": "", "turbo": "", "queued": False}
        self.reads = 0

        def turbo_held(root, snap=None):
            self.reads += 1
            return self.why["turbo"]
        self.patch(work, "held", lambda root: self.why["held"])
        self.patch(turbo, "held", turbo_held)
        self.patch(turbo, "queued", lambda root: self.why["queued"])

    def lines(self):
        try:
            return [json.loads(x) for x in supply.path().read_text().splitlines()]
        except OSError:
            return []

    def test_each_state_is_decided_from_what_colony_decided_and_the_first_in_order_wins(self):
        d = supply.decide
        self.assertEqual(d(True, "paused by the person", "waiting on the person", True), "working",
                         "a turn its pause lets finish still spends the week")
        self.assertEqual(d(False, "paused by the person"), "paused")
        self.assertEqual(d(False, "paused at a usage limit"), "held")
        self.assertEqual(d(False, "", "waiting on the person", True), "waiting", "turbo starts nothing behind a question")
        self.assertEqual(d(False, "", "version waiting for human review"), "waiting")
        self.assertEqual(d(False, "", "person paused"), "paused", "a shared version the person paused")
        self.assertEqual(d(False, "", "usage pause"), "held")
        self.assertEqual(d(False, "", "refreshing its context"), "working")
        self.assertEqual(d(False, "", "", True), "queued")
        self.assertEqual(d(False, "", "", False), "empty")

    def test_a_line_only_when_the_state_changes_and_none_after_a_restart(self):
        t = self.now
        self.assertEqual(supply.observe(self.root, True, now=t), "working")
        supply.observe(self.root, True, now=t + 4)
        self.why["queued"] = True
        self.assertEqual(supply.observe(self.root, False, now=t + 8), "queued")
        supply.observe(self.root, False, now=t + 12)
        self.why["held"] = "paused by the person"
        self.assertEqual(supply.observe(self.root, False, now=t + 16), "paused")
        self.assertEqual([(x["at"], x["state"]) for x in self.lines()],
                         [(round(t, 1), "working"), (round(t + 8, 1), "queued"), (round(t + 16, 1), "paused")])
        self.assertEqual({x["project"] for x in self.lines()}, {str(self.root)})
        supply.forget()                                             # the board restarted
        supply.observe(self.root, False, now=t + 20)
        self.assertEqual(len(self.lines()), 3, "the same state after a restart writes nothing")

    def test_queued_and_waiting_are_read_again_once_a_minute_at_rest_and_at_once_on_coming_to_rest(self):
        t = self.now
        self.why["queued"] = True
        supply.observe(self.root, False, now=t)
        self.why["turbo"] = "waiting on the person"
        self.assertEqual(supply.observe(self.root, False, now=t + 4), "queued", "not read again within the minute")
        self.assertEqual(self.reads, 1)
        self.assertEqual(supply.observe(self.root, False, now=t + supply.REST_EVERY), "waiting")
        supply.observe(self.root, True, now=t + 70)
        self.why["turbo"] = ""
        self.assertEqual(supply.observe(self.root, False, now=t + 72), "queued", "read at once on coming to rest")
        self.assertEqual(self.reads, 3)

    def test_a_failed_append_is_retried_at_the_original_transition_time(self):
        t, h = float(int(self.now)), 3600
        self.why["queued"] = True
        supply.observe(self.root, False, now=t)
        with patch.object(Path, "open", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                supply.observe(self.root, True, now=t + h)
        supply.observe(self.root, False, now=t + 2 * h)
        supply.observe(self.root, False, now=t + 2 * h + 4)
        self.assertEqual([(x["at"], x["state"]) for x in self.lines()],
                         [(t, "queued"), (t + h, "working"), (t + 2 * h, "queued")])
        self.assertEqual(supply.hours(t, t + 3 * h).projects[str(self.root)], {"queued": 2, "working": 1})

    def test_queued_beside_a_wait_on_the_person_is_logged_apart(self):
        # R227's live check reads these hours against Dec 1-5, when they were logged as waiting
        t, h = float(int(self.now)), 3600
        self.why["queued"] = True
        supply.observe(self.root, False, now=t)
        gate = board.add_gate(self.root, "Keep the old pots at all?")
        supply.observe(self.root, False, now=t + h)
        board.clear_gate(self.root, gate["id"])
        supply.observe(self.root, False, now=t + 3 * h)
        self.assertEqual([(x["state"], x.get("beside_wait")) for x in self.lines()],
                         [("queued", None), ("queued", True), ("queued", None)])
        supply.forget()                                             # the board restarted
        supply.observe(self.root, False, now=t + 4 * h)
        self.assertEqual(len(self.lines()), 3, "the same state after a restart writes nothing")
        got = supply.hours(t, t + 5 * h)
        self.assertEqual(got.projects[str(self.root)], {"queued": 5}, "still queued in the table")
        self.assertEqual(got.beside, {str(self.root): 2})
        self.assertIn("Of queued, 2.0 h had something waiting on the person beside the work (plants 2.0).", str(got))

    def test_the_watchers_pass_logs_each_project(self):
        self.why["queued"] = True
        self.state = {"state": "idle", "lines": []}
        monitor.Watcher().events()
        self.state = {"state": "working", "lines": []}
        monitor.Watcher().events()
        self.assertEqual([x["state"] for x in self.lines()], ["queued", "working"])

    def test_hours_in_each_state_with_the_last_running_to_the_periods_end(self):
        a, b, h = "/p/one", "/p/two", 3600
        lines = [{"at": 0, "project": a, "state": "working"}, {"at": 2 * h, "project": a, "state": "waiting"},
                 {"at": 5 * h, "project": a, "state": "queued"}, {"at": 3 * h, "project": b, "state": "empty"},
                 {"at": 20 * h, "project": b, "state": "paused"}]
        got = supply.hours(h, 10 * h, lines)
        self.assertEqual(got.projects[a], {"working": 1, "waiting": 3, "queued": 5}, "the last runs to the end")
        self.assertEqual(got.projects[b], {"empty": 7}, "nothing before its first line; a line after the end not counted")
        self.assertEqual(got.total["working"], 1)
        self.assertEqual(got.total["empty"], 7)
        text = str(got)
        self.assertIn("one", text)
        self.assertRegex(text, r"all\s+1\.0\s+0\.0\s+0\.0\s+3\.0\s+5\.0\s+7\.0\s+16\.0")
        supply.path().parent.mkdir(parents=True, exist_ok=True)
        supply.path().write_text("".join(json.dumps(x) + "\n" for x in lines))
        self.assertEqual(supply.hours(h, 10 * h).projects, got.projects, "read from the log")

    def plan_at(self, t, marks, msg):
        (self.root / "ROADMAP.md").write_text("# Roadmap\n\n## M1 — v1\n\n" + "".join(
            f"- [{m}] {i} item {i}\n" for i, m in marks.items()))
        self.git("add", "-A")
        stamp = f"@{int(t)} +0000"
        import subprocess
        subprocess.run(["git", "-C", str(self.root), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", msg],
                       env=dict(os.environ, GIT_COMMITTER_DATE=stamp, GIT_AUTHOR_DATE=stamp), check=True)

    def test_each_week_its_items_finished_and_those_corrected_reopened_or_sent_back(self):
        week, day = supply.WEEK, DAY
        resets = 1_800_000_000
        w1 = resets - 2 * week                          # the week ending at resets - week
        base = {"R1": " ", "R2": " ", "R3": " ", "R4": " "}
        self.plan_at(w1 - day, base, "plan")
        self.plan_at(w1 + day, dict(base, R1="x", R2="x", R3="?", R4="~"), "R1 R2 done, R3 to try")
        self.plan_at(w1 + 2 * day, dict(base, R1="x", R2="x", R3="~", R4="~"), "R3 not yet")
        self.plan_at(w1 + 3 * day, dict(base, R1="x", R2="~", R3="x", R4="x"), "R2 reopened, R3 R4 done")
        board.add_note(self.root, {"item": "R3"}, "Not yet, on R3: the list is empty.", author="person")
        notes = board.read(self.root, "notes.jsonl")
        notes[-1]["at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(w1 + 1.5 * day))
        (self.root / ".board" / "notes.jsonl").write_text("".join(json.dumps(n) + "\n" for n in notes))
        board.append(self.root, "job-outcomes.jsonl", {"job": "j-late", "outcome": "corrected", "by": "person",
                                                        "item": "R4", "why": "", "at": "2027-01-01T00:00:00Z"})
        board.append(self.root, "job-outcomes.jsonl", {"job": "j-build", "outcome": "corrected", "by": "review",
                                                        "item": "R1", "why": "", "at": "2027-01-01T00:00:00Z"})
        started = {"j-late": w1 + 4 * day, "j-build": w1 + 0.5 * day}       # R1's correction came while it was built
        self.patch(jobs, "jobs", lambda root, since=None, now=None: [{"id": k, "at": v} for k, v in started.items()])
        out = supply.output([self.root], resets=resets)
        [row] = [r for r in out.rows if r[0] == "plants"]
        self.assertEqual(row[1], time.strftime("%b %-d", time.localtime(resets - week)))
        self.assertEqual(row[2:6], [4, 1, 1, 1], "four finished: R4 corrected, R2 reopened, R3 sent back, R1 clean")
        self.assertEqual(row[6], "3 (75%)")
        text = str(out)
        self.assertIn("finished", text.splitlines()[0])
        self.assertIn("leaves no record", text, "what the records can't tell is said")
        self.assertEqual(supply.week_end(resets - 1, resets), resets)
        self.assertEqual(supply.week_end(resets, resets), resets + week)

    def test_a_split_report_keeps_same_named_projects_in_separate_rows(self):
        roots = [self.root / parent / "shared" for parent in ("one", "two")]
        resets = 1_800_000_000
        with patch.object(supply, "moves", return_value=([(resets - DAY, "R1", "doing", "done")], resets - 2 * DAY)), \
                patch.object(supply, "corrections", return_value=([], 0, 0)), \
                patch.object(supply, "not_yets", return_value=[]), patch.object(jobs, "outcomes", return_value={}):
            got = supply.output(roots, resets=resets, split=resets - 2 * DAY)
        weeks = [r for r in got.rows if not r[1].startswith("since ")]
        subtotals = [r for r in got.rows if r[1].startswith("since ")]
        self.assertEqual([(r[0], r[2]) for r in subtotals],
                         [(str(roots[0]), 1), (str(roots[1]), 1), ("all", 2)])
        self.assertEqual([(r[0], r[2]) for r in weeks], [(str(roots[0]), 1), (str(roots[1]), 1)])


if __name__ == "__main__":
    unittest.main()
