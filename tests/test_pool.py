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

from colony import board, connections, hand, jobs, lead_moves, pool, providers, selection, tokens, turbo, usage


def pick(model, effort, score, cost, target=None):
    return {"model": model, "effort": effort, "target": target, "evidence": {"score": score, "cost": cost}}


WEEK_LIMITS = usage.week_limits             # the real one: every test here starts with no limits


class PoolTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        # its keys inside its own folder: a test home's default is a sibling, which outlived the test
        env = patch.dict(os.environ, COLONY_BOARD_HOME=self.tmp.name, COLONY_SECRETS_HOME=f"{self.tmp.name}/secrets",
                         CODEX_HOME=f"{self.tmp.name}/codex")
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
                (usage, "reading", lambda key: {"at": self.now, "windows": {"weekly": {
                    "used": self.weeks[key][0], "resets_at": self.weeks[key][1]}}}),
                (pool, "holds", lambda key, now=None: self.holds.get(key)),
                (usage, "week_limits", lambda root: {}),
                (usage, "lead_scores", lambda src, mine, dst, theirs: (mine["evidence"]["score"], theirs["evidence"]["score"])),
                (selection, "helper", lambda root, tier: dict(self.home, own=False)),
                (selection, "pin_of", lambda root, role, family=None: None),
                (selection, "auto", lambda family, role, root=None: self.other)):
            p = patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)

    def test_mail_uses_the_cheapest_accepted_rote_reader_and_observes_limits(self):
        choices = {"codex": pick("small-a", "low", 9, .01), "claude": pick("small-b", "low", 17, .10)}

        def auto(key, tier):
            self.assertEqual(tier, "rote")
            return choices[key]

        def reader():
            return pool.mail_reader(self.root, self.now)

        with patch.object(selection, "auto", auto):
            self.assertEqual(reader(), {"program": "codex", "model": "small-a", "effort": "low"})
            self.holds["codex"] = 200
            self.assertEqual(reader()["program"], "claude", "a cheaper task can take more of a smaller week")
            self.holds.clear()
            self.assertEqual(reader()["program"], "codex", "compare task prices if capacity is missing")
            with patch.object(usage, "spent", side_effect=lambda key, now: {"small-a": now + 90}):
                self.assertEqual(reader()["program"], "claude")
            with patch.object(usage, "week_limits", return_value={"codex": 45}):
                self.assertEqual(reader()["program"], "claude")
                with patch.object(usage, "builds_stop", return_value="stopped"):
                    self.assertIsNone(reader())
            with patch.object(pool, "workers_only", return_value="claude"):
                self.assertEqual(reader()["program"], "claude")

    def test_a_routine_helper_goes_where_it_takes_less_of_a_week_at_no_less_intelligence(self):
        got = pool.choose(self.root, "routine", self.now)
        self.assertEqual((got["program"], got["model"], got["effort"]), ("codex", "gpt-6.2-sol", "medium"))
        self.assertIn("as much of its week", got["why"])

    def test_pace_zones_routinely_outrank_cost_but_not_the_score_floor(self):
        reset = self.now + 3 * 86400
        self.weeks = dict.fromkeys(("claude", "codex"), (25, reset))

        def choose():
            return pool.choose(self.root, "routine", self.now)

        with patch.object(turbo, "rate", side_effect=AssertionError("outside the final day, use the week's rate")):
            got = choose()
            self.assertEqual(got["program"], "codex", "in the middle zone, price wins")
            self.assertEqual(got["zones"], {"claude": 1, "codex": 1})
            self.assertEqual(got["passed"], {})
            self.weeks = {"claude": (56, reset), "codex": (58, reset)}
            got = choose()
            self.assertEqual(got["program"], "codex", "nearly even, price wins")
            self.assertEqual(got["zones"], {"claude": 1, "codex": 1})
            self.weeks["codex"] = (59, reset)
            got = choose()
            self.assertEqual(got["program"], "claude", "a real gap takes priority over price")
            self.assertEqual(got["zones"], {"claude": 1, "codex": 2})
            self.weeks["claude"] = (25, reset)
            self.weeks["codex"] = (80, reset)
            got = choose()
            self.assertEqual(got["program"], "claude", "the cheap pick is spending too fast")
            self.assertEqual(got["zones"], {"claude": 1, "codex": 2})
            self.assertIn("further ahead relative", got["passed"]["codex"])
            self.weeks["claude"] = (77, reset)
            self.assertEqual(choose()["program"], "claude", "both ahead, the smaller excess wins")
            self.weeks["claude"] = (80, reset)
            self.assertEqual(choose()["program"], "codex", "both over pace, price wins")
            board.set_setting("throttle_enabled", "off")
            board.project_settings(self.root, {"throttle_enabled": "off"})
            self.weeks["claude"] = (25, reset)
            self.assertEqual(choose()["program"], "claude", "zones do not rely on the hold switches")
            self.weeks["codex"] = (25, reset)
            spare = {"on": True, "hold": False, "at": self.now, "resets_at": reset}
            turbo.save({"claude": spare})
            self.assertEqual(choose()["program"], "claude", "Turbo beats a cheaper middle zone")
            turbo.save({"claude": dict(spare, hold=True)})
            self.assertEqual(choose()["program"], "codex", "Turbo holding does not get priority")
            turbo.save({"claude": spare})
            board.set_setting("turbo_by", "claude=off")
            self.assertEqual(choose()["program"], "codex", "Turbo off for the program does not get priority")
            self.weeks["claude"] = (80, reset)
            turbo.save({"codex": spare})
            got = choose()
            self.assertEqual(got["program"], "codex")
            self.assertEqual(got["zones"], {"claude": 2, "codex": 0})
            self.other = pick("gpt-6.2-sol", "low", 49.0, 0.2)
            got = choose()
            self.assertEqual(got["program"], "claude", "neither zone can make a low score eligible")
            self.assertEqual(got["zones"], {"claude": 1})
            self.assertIn("below 51.80", got["passed"]["codex"])
            got = pool.choose(self.root, "rote", self.now)
            self.assertEqual(got["program"], "claude")
            self.assertEqual(got["zones"], {"claude": 1})

    def test_each_helper_uses_the_current_gap_even_in_the_first_hours(self):
        from colony import bench
        for tier in bench.TIERS:
            with self.subTest(tier=tier):
                self.weeks = {"claude": (1, self.now + pool.WEEK - 10800),
                              "codex": (3, self.now + pool.WEEK - 1800)}
                self.assertEqual(pool.choose(self.root, tier, self.now)["program"], "claude")
                self.weeks["claude"] = (7, self.weeks["claude"][1])
                self.assertEqual(pool.choose(self.root, tier, self.now)["program"], "codex")

    def test_a_turbo_week_that_caught_up_yields_to_the_week_further_behind(self):
        reset = self.now + 3 * 86400
        self.weeks = {"claude": (35, reset), "codex": (38, reset)}
        turbo.save({"codex": {"on": True, "hold": False, "at": self.now, "resets_at": reset}})
        self.assertEqual(pool.choose(self.root, "routine", self.now)["program"], "claude")
        self.weeks["codex"] = (34, reset)
        self.assertEqual(pool.choose(self.root, "routine", self.now)["program"], "codex")
        self.weeks["codex"] = (None, reset)
        self.assertEqual(pool.choose(self.root, "routine", self.now)["program"], "claude")

    def test_a_build_crosses_on_the_other_programs_own_pick_within_the_target_spread(self):
        self.home = pick("claude-opus-5-5", "xhigh", 58.0, 6.05, target=57.25)
        self.other = pick("gpt-6.2-sol", "high", 55.0, 0.56)
        got = pool.choose(self.root, "routine", self.now)
        self.assertEqual(got["program"], "claude")
        self.assertIn("below 55.25", got["passed"]["codex"])
        self.other = pick("gpt-6.2-sol", "xhigh", 56.0, 0.65)
        got = pool.choose(self.root, "routine", self.now)
        self.assertEqual((got["program"], got["model"], got["effort"]), ("codex", "gpt-6.2-sol", "xhigh"))
        self.assertIn("gpt-6.2-sol at xhigh scores 56.0 to 58.0", got["why"])
        self.holds["codex"] = 50.0
        self.assertEqual(pool.choose(self.root, "routine", self.now)["program"], "claude")

    def test_chores_can_cross_when_the_other_pick_reaches_either_the_target_spread_or_home_score(self):
        self.home = pick("claude-opus-5-5", "high", 52.0, 3.46, target=55)
        for effort, score, cost in (("high", 55, 0.56), ("medium", 52, 0.41)):
            with self.subTest(effort=effort):
                self.other = pick("gpt-6.2-sol", effort, score, cost)
                got = pool.choose(self.root, "chores", self.now)
                self.assertEqual((got["program"], got["model"], got["effort"]), ("codex", "gpt-6.2-sol", effort))
        self.other = pick("gpt-6.1-terra", "max", 51, 0.20)
        self.assertEqual(pool.choose(self.root, "chores", self.now)["program"], "claude")
        self.other = pick("gpt-6.2-sol", "high", 55, 0.56)
        self.holds["codex"] = 100
        self.assertEqual(pool.choose(self.root, "chores", self.now)["program"], "claude")

    def test_a_nest_preference_routes_eligible_helpers_only_in_that_nest_until_its_deadline(self):
        from colony import nest
        nest._save({"Suite": {"members": [str(self.root)]}})
        outside = self.root.parent / "other"
        until = self.now + 3600
        pool.prefer_nest("Suite", "claude", until, self.now)
        with patch.object(usage, "builds_stop", return_value=None) as stop:
            self.assertEqual(pool.choose(self.root, "routine", self.now)["program"], "claude")
            self.assertIn("Suite's temporary provider preference", pool.placing(self.root, self.now))
            self.assertEqual(pool.choose(outside, "routine", self.now)["program"], "codex")
            stop.side_effect = lambda key, now: "Claude Code's 5-hour window is spent" if key == "claude" else None
            self.assertEqual(pool.choose(self.root, "routine", self.now)["program"], "codex")
            stop.side_effect = None
            self.assertEqual(pool.choose(self.root, "routine", until)["program"], "codex")
        self.assertFalse(pool.early("claude", self.now))

    def test_expiring_week_beats_a_cheaper_manual_reset_until_the_forecast_recovers(self):
        self.weeks["claude"] = (89, self.now + 3 * 3600)
        pool.mark_early("codex", now=self.now)
        with patch.object(turbo, "rate", return_value=0.3) as rate:
            got = pool.choose(self.root, "routine", self.now)
            self.assertEqual(got["program"], "claude")
            self.assertEqual(got["zones"]["claude"], 0)
            self.assertGreater(got["zones"]["codex"], 0)
            rate.return_value = 4
            self.assertEqual(pool.choose(self.root, "routine", self.now)["program"], "codex")
            self.assertTrue(pool.early("codex", self.now))

    def test_all_tiers_expire_without_touching_the_lead_or_changing_the_saved_cap_or_pin(self):
        from colony import bench, consult, nest
        nest._save({"Suite": {"members": [str(self.root)]}})
        until = self.now + 1800
        pin = dict(model=self.home["model"], effort=self.home["effort"], role="routine", at="before")
        board.project_settings(self.root, {"week_pause": "codex=1"})
        with patch.object(usage, "week_limits", return_value={"codex": 1}), \
                patch.object(selection, "pin_of", return_value=pin), \
                patch.object(bench, "plan", return_value={t: dict(pin) for t in bench.TIERS}), \
                patch.object(consult, "pick", return_value=("model", "high")), \
                patch.object(usage, "builds_stop", return_value=None) as stop:
            pool.prefer_nest("Suite", "codex", until, self.now, all_tiers=True)
            self.assertEqual(pool.choose(self.root, "routine", self.now)["program"], "claude")
            with self.assertRaisesRegex(ValueError, "authorization"):
                pool.prefer_nest("Suite", "codex", until, self.now, all_tiers=True, replace=[self.root])
            pool.prefer_nest("Suite", "codex", until, self.now, all_tiers=True, replace=[self.root], why="approved trial")
            for tier in bench.TIERS:
                got = pool.choose(self.root, tier, self.now)
                self.assertEqual(got["program"], "codex")
            self.assertIs(pool.choose_second_review(self.root, got, "codex", self.now), got)
            self.assertIn("Temporary instruction", usage.limits_line(self.root))
            self.assertEqual([p[0] for p in consult.consultants(self.root)[0]], ["codex"])
            self.assertIn("limit", pool.agent_room("codex", self.root))
            self.assertIsNone(pool.worker_priority(self.root.parent / "other", self.now))
            self.other["evidence"]["score"] = 23
            self.assertEqual(pool.choose(self.root, "rote", self.now)["program"], "claude")
            self.other["evidence"]["score"] = 55
            stop.return_value = "short window spent"
            self.assertEqual(pool.choose(self.root, "routine", self.now)["program"], "claude")
            stop.return_value = None
            pin["at"] = "after"
            self.assertEqual(pool.choose(self.root, "routine", self.now)["program"], "claude")
            pin["at"] = "before"
            board.project_settings(self.root, {"week_pause": "codex=2"})
            self.assertIsNone(pool.worker_priority(self.root, self.now))
            board.project_settings(self.root, {"week_pause": "codex=1"})
            self.assertEqual(pool.choose(self.root, "routine", until)["program"], "claude")
            self.assertIn("Week limit", usage.limits_line(self.root))
            self.assertEqual(board.project_settings(self.root)[1]["week_pause"], {"codex": 1})

    def test_a_failed_live_comparison_cannot_fall_through_to_a_saved_pick(self):
        from colony import nest
        nest._save({"Suite": {"members": [str(self.root)]}})
        pool.prefer_nest("Suite", "codex", self.now + 3600, self.now, all_tiers=True)
        with patch.object(usage, "lead_scores", return_value=(53, None)):
            got = pool.choose(self.root, "routine", self.now)
            self.assertEqual(got["program"], "claude")
            self.assertIn("codex", got["passed"])
            self.assertIs(pool.choose_second_review(self.root, got, "claude", self.now), got)
        with patch.object(usage, "reading", return_value=None):
            self.assertIsNone(pool.worker_priority(self.root, self.now))

    def test_only_blocks_unmatched_home_and_named_starts_until_window_ends(self):
        from colony import nest
        nest._save({"Suite": {"members": [str(self.root)]}})
        until = self.now + 3600
        with self.assertRaises(ValueError):
            pool.prefer_nest("Suite", "codex", until, self.now, only=True)
        pool.prefer_nest("Suite", "codex", until, self.now, all_tiers=True, only=True)
        self.assertIn("only Codex", usage.limits_line(self.root))
        payload = {"tool_name": "Agent", "cwd": str(self.root), "tool_use_id": "toolu_only",
                   "tool_input": {"subagent_type": "colony-routine", "prompt": "Check the report."}}
        with patch.object(board, "root_of", return_value=self.root), \
                patch.object(usage, "lead_scores", return_value=(53, None)), patch.object(hand, "start") as launch:
            for program in (None, "claude"):
                message, started = hand.begin(self.root, "routine", "Check.", str(self.root), now=self.now,
                                              program=program, asked="previous preference")
                self.assertFalse(started)
                self.assertIn("only Codex", message)
            reply = io.StringIO()
            hand.hook(io.StringIO(json.dumps(payload)), reply, console="claude")
            decision = json.loads(reply.getvalue())["hookSpecificOutput"]
            self.assertEqual(decision["permissionDecision"], "deny")
            self.assertIn("only Codex", decision["permissionDecisionReason"])
            with patch.object(pool, "choose", side_effect=OSError("provider offline")):
                reply = io.StringIO()
                hand.hook(io.StringIO(json.dumps(payload)), reply, console="claude")
                self.assertEqual(json.loads(reply.getvalue())["hookSpecificOutput"]["permissionDecision"], "deny")
            launch.assert_not_called()
            self.assertIsNone(hand._start_stop(self.root, "codex", "routine", self.now))
            self.assertIsNone(hand._start_stop(self.root, "claude", "routine", until))

    def test_a_failed_crossing_cannot_start_at_home_over_the_limit(self):
        from colony import nest
        nest._save({"Suite": {"members": [str(self.root)]}})
        pool.prefer_nest("Suite", "codex", self.now + 3600, self.now, all_tiers=True)
        payload = {"tool_name": "Agent", "cwd": str(self.root), "tool_use_id": "toolu_limit",
                   "tool_input": {"subagent_type": "colony-routine", "prompt": "Check the report."}}
        with patch.object(board, "root_of", return_value=self.root), \
                patch.object(usage, "lead_scores", return_value=(53, None)), \
                patch.object(usage, "week_limits", return_value={"claude": 1}), \
                patch.object(hand, "start") as launch:
            message, started = hand.begin(self.root, "routine", "Check the report.", str(self.root), now=self.now)
            self.assertFalse(started)
            self.assertIn("week limit", message)
            reply = io.StringIO()
            hand.hook(io.StringIO(json.dumps(payload)), reply, console="claude")
            decision = json.loads(reply.getvalue())["hookSpecificOutput"]
            self.assertEqual(decision["permissionDecision"], "deny")
            self.assertIn("week limit", decision["permissionDecisionReason"])
            launch.assert_not_called()
            self.assertFalse(board.read(self.root, "job-starts.jsonl"))

    def test_all_tiers_keep_the_current_program_even_without_a_score_for_a_crossing(self):
        from colony import nest
        nest._save({"Suite": {"members": [str(self.root)]}})
        pool.mark_early("codex", now=self.now)
        pool.prefer_nest("Suite", "claude", self.now + 3600, self.now, all_tiers=True)
        with patch.object(usage, "lead_scores", return_value=(None, None)):
            got = pool.choose(self.root, "routine", self.now)
            self.assertEqual(got["program"], "claude")
            self.assertIs(pool.choose_second_review(self.root, got, "claude", self.now), got)

    def test_timed_resets_prioritize_eligible_helpers_until_expiry_without_overriding_limits(self):
        end = self.now + 3600
        pool.mark_early("codex", now=self.now, expires=end)
        pool.choose_reset("codex", True, self.now, self.now)
        for tier in pool.CROSS:
            self.assertEqual(pool.choose(self.root, tier, self.now)["program"], "codex")
        with patch.object(selection, "pin_of", return_value={"model": "pinned"}):
            self.assertIsNone(pool.worker_priority(self.root, self.now, tier="rote"))
        with patch.object(usage, "week_limits", return_value={"codex": 49}):
            self.assertIsNone(pool.worker_priority(self.root, self.now))
        with patch.object(usage, "builds_stop", return_value="spent"):
            self.assertIsNone(pool.worker_priority(self.root, self.now))
        self.assertIsNone(pool.worker_priority(self.root, end))

    def test_lean_yields_to_pins_nest_safety_and_live_comparison_but_beats_a_plan(self):
        from colony import nest
        end = self.now + 3600
        pool.mark_early("claude", now=self.now, expires=end)
        pool.choose_reset("claude", True, self.now, self.now)
        pool.set_lean("codex", self.now)
        for tier in pool.CROSS:
            got = pool.choose(self.root, tier, self.now)
            self.assertEqual(got["program"], "codex")
            self.assertIs(pool.choose_second_review(self.root, got, "codex", self.now), got)
        with patch.object(selection, "pin_of", return_value={"model": "pinned"}):
            self.assertEqual(pool.choose(self.root, "routine", self.now)["program"], "claude")
        with patch.object(usage, "lead_scores", return_value=(53, 12)):
            self.assertIn("codex", pool.choose(self.root, "routine", self.now)["passed"])
        with patch.object(usage, "week_limits", return_value={"codex": 45}):
            self.assertEqual(pool.worker_priority(self.root, self.now), "claude")
        with patch.object(usage, "builds_stop", return_value="stopped"):
            self.assertIsNone(pool.worker_priority(self.root, self.now))
        self.assertIsNone(pool.worker_priority(self.root, self.now + turbo.STALE + 1))
        nest._save({"Colony": {"members": [str(self.root)]}})
        pool.prefer_nest("Colony", "claude", end, self.now, all_tiers=True)
        self.assertEqual(pool.worker_priority(self.root, self.now), "claude")
        pool.prefer_nest("Colony", "off")
        self.assertEqual(pool.worker_priority(self.root, self.now), "codex")
        pool.set_lean("auto")
        self.assertEqual(pool.worker_priority(self.root, self.now), "claude")

    def test_first_helpers_in_two_projects_follow_balance_after_scheduled_or_early_turnover(self):
        roots = [self.root, self.root.parent / "other"]
        for seconds in (600, 7200):
            old = self.now + seconds
            self.weeks["claude"] = (30, self.now + 3 * 86400)
            self.weeks["codex"] = (70, old)
            pool.set_lean("codex", self.now)
            for root in roots:
                self.assertEqual(pool.choose(root, "routine", self.now)["program"], "codex")
            later = self.now + 600
            if old == later:
                self.assertIsNone(pool.lean(later), "ends on the clock before another report")
            self.weeks["codex"] = (1, later + pool.WEEK)
            for root in roots:
                self.assertEqual(pool.choose(root, "routine", later)["program"], "claude")
            self.assertIsNone(pool.lean(later))

    def test_lean_ends_permanently_at_the_weekly_or_credit_limit(self):
        reset = self.weeks["codex"][1]
        for limit, credits in ((100, False), (pool.CEILING, True)):
            pool.set_lean("codex", self.now)
            self.weeks["codex"] = (limit, reset)
            with patch.object(usage, "on_credits", return_value=credits):
                self.assertIsNone(pool.worker_priority(self.root, self.now))
                with self.assertRaises(ValueError):
                    pool.set_lean("codex", self.now)
            self.weeks["codex"] = (50, reset)
            self.assertIsNone(pool.lean(self.now))
        with self.assertRaises(ValueError):
            pool.set_lean("codex", self.now + turbo.STALE + 1)

    def test_a_spent_week_goes_on_on_credits_the_person_chose_to_use(self):
        reset = self.weeks["codex"][1]
        pool.set_lean("codex", self.now)
        self.weeks["codex"] = (100, reset)
        board.set_setting("week_pause", "claude=100,codex=100")
        board.set_setting("credits", "use")
        plain = usage.reading
        with patch.object(usage, "reading", side_effect=lambda key: dict(plain(key), credits=key == "codex")), \
                patch.object(usage, "week_limits", WEEK_LIMITS):
            self.assertEqual(pool.choose(self.root, "routine", self.now)["program"], "codex")
            self.assertIsNone(pool.agent_room("codex", self.root))
            self.assertEqual(usage.week_limits(self.root), {"claude": 100}, "100% is no end to work on credits")
            self.weeks["claude"] = (100, reset)
            self.assertEqual(pool.agent_room("claude", self.root), "its week is used up", "no credits there")
            board.set_setting("week_pause", "codex=80")
            self.assertIn("limit", pool.agent_room("codex", self.root), "a lower limit of theirs still holds")
            board.set_setting("week_pause", "")
            board.set_setting("credits", "stop")
            self.assertEqual(pool.agent_room("codex", self.root), "its week is used up")
            board.set_setting("credits", "use")
        with patch.object(usage, "on_credits", return_value=False):       # the credits have run out
            self.assertEqual(pool.kept("codex", self.now), "its week is used up")
            self.assertIsNone(pool.worker_priority(self.root, self.now))

    def test_lean_and_notice_wait_for_a_confirmed_refill_with_the_same_renewal_date(self):
        key, reset = "claude", self.weeks["claude"][1]
        usage.log_weeks(self.now)
        pool.weekly_notices(self.now)
        pool.set_lean(key, self.now)
        for i, used in enumerate((0, 51, 1, 2), 1):
            now = self.now + i * 60
            self.weeks[key] = (used, reset)
            usage.log_weeks(now)
            self.assertEqual(bool(pool.lean(now + 1)), i < 4)
            pool.weekly_notices(now + 1)
            self.assertEqual(len(board.notices()), int(i == 4))
        self.assertIn("back on Auto", board.notices()[0]["text"])
        pool.weekly_notices(now + 2)
        self.assertEqual(len(board.notices()), 1)

    def test_all_tiers_stop_at_target_or_reset_and_do_not_restart_on_a_lower_reading(self):
        from colony import nest
        nest._save({"Suite": {"members": [str(self.root)]}})
        self.holds["codex"] = 100  # on a tie the home pick costs less after the preference expires
        for used, shift in [(99, 0), (1, pool.WEEK)]:
            value, reset = self.weeks["codex"]
            pool.prefer_nest("Suite", "codex", self.now + 3600, self.now, all_tiers=True)
            self.assertEqual(pool.choose(self.root, "rote", self.now)["program"], "codex")
            self.weeks["codex"] = used, reset + shift
            self.assertIsNone(pool.worker_priority(self.root, self.now))
            self.weeks["codex"] = value, reset
            self.assertEqual(pool.choose(self.root, "rote", self.now)["program"], "claude")

    def test_a_pace_move_uses_the_main_spread_and_destination_stops(self):
        self.home = pick("claude-opus-5-5", "xhigh", 58, 6.05, target=59.5)
        self.other = pick("gpt-6.2-astra", "high", 57, 1)
        with patch.object(selection, "main", side_effect=lambda root: self.home), \
                patch.object(usage, "reading", return_value={"at": self.now, "windows": {}}), \
                patch.object(pool, "pressure", side_effect=lambda key, now: 1.3 if key == "claude" else 0.7), \
                patch.object(usage, "builds_stop", return_value=None) as stop, \
                patch.object(usage, "week_limits", return_value={}) as limits:
            self.assertIsNone(usage.pace_move(self.root, self.now)[0])
            self.other["evidence"]["score"] = 57.5
            self.assertEqual(usage.pace_move(self.root, self.now)[0], "codex")
            stop.return_value = "Codex's five-hour window is spent"
            self.assertIsNone(usage.pace_move(self.root, self.now)[0])
            stop.return_value = None
            limits.return_value = {"codex": 50}
            self.assertIsNone(usage.pace_move(self.root, self.now)[0])
            limits.return_value = {}
            self.weeks["codex"] = (91, self.now + 3 * 86400)
            self.assertIsNone(usage.pace_move(self.root, self.now)[0])

    def test_leads_cross_only_when_the_other_week_has_room_and_home_runs_short(self):
        with patch.object(selection, "main", return_value=self.home), \
                patch.object(usage, "reading", return_value={"at": self.now, "windows": {}}):
            self.weeks.update(claude=(25, self.now + 3 * 86400), codex=(20, self.now + 3 * 86400))
            self.assertIsNone(usage.pace_move(self.root, self.now)[0], "both weeks have room")
            self.weeks.update(claude=(80, self.now + 3 * 86400), codex=(80, self.now + 3 * 86400))
            self.assertIsNone(usage.pace_move(self.root, self.now)[0], "both weeks run short")
            self.weeks["codex"] = (20, self.now + 3 * 86400)
            self.assertEqual(usage.pace_move(self.root, self.now)[0], "codex")
            board.project_settings(self.root, {"program_mode": "claude"})
            self.assertEqual(usage.pace_move(self.root, self.now), (None, "pinned to Claude Code"))
            with patch.object(board, "PACKAGE_PROJECTS", self.root / "projects"):
                board.project_settings(self.root, {"program_mode": None})
                self.assertEqual(board.program_mode(self.root), "auto")
                self.assertEqual(usage.pace_move(self.root, self.now)[0], "codex")

    def test_an_automatic_move_waits_a_week_after_any_move_and_respects_the_departed_reset(self):
        start = self.now
        self.weeks["claude"] = (90, start + 3600)
        usage.remember(self.root, "claude", "codex", "pace", start)
        # A manual landing also starts the pace cooldown.
        usage.remember(self.root, "codex", "claude", "hand", start + 30)
        with patch.object(providers, "of", return_value=providers.get("codex")), \
                patch.object(selection, "main", return_value=self.home), \
                patch.object(usage, "reading", return_value={"at": start + 7 * 86400 + 30, "windows": {}}), \
                patch.object(pool, "pressure", side_effect=lambda key, now: 1.3 if key == "codex" else 0.7):
            self.weeks["claude"] = (5, start + 3600)  # a low reading ahead of the known reset, which it keeps
            self.assertIn("has not reset", usage.pace_move(self.root, start + 60)[1])
            self.weeks["claude"] = (5, start + 7 * 86400)  # the person's early reset: the reset moved on a week
            self.assertIn("last 7 days", usage.pace_move(self.root, start + 60)[1])
            self.assertIn("last 7 days", usage.pace_move(self.root, start + 7 * 86400)[1])
            self.assertEqual(usage.pace_move(self.root, start + 7 * 86400 + 30)[0], "claude")

    def test_a_lead_that_left_a_spent_week_may_return_once_the_person_resets_it_early(self):
        start = self.now
        self.weeks["codex"] = (99, start + 4 * 86400)
        usage.remember(self.root, "codex", "claude", "spent", start)
        self.weeks["claude"] = (100, start + 3 * 86400)
        hold = {"provider": "claude", "windows": {"weekly": {"used": 100, "resets_at": start + 3 * 86400}}}
        with patch.object(selection, "main", return_value=self.home), \
                patch.object(usage, "builds_stop", return_value=None):
            self.assertIn("has not reset", usage.elsewhere(self.root, hold, start + 120)[1])
            self.weeks["codex"] = (0, start + 60 + pool.WEEK)  # reset by the person a minute after the lead left
            self.assertEqual(usage.elsewhere(self.root, hold, start + 120)[0], "codex")
            usage.remember(self.root, "claude", "codex", "spent", start + 180)
            self.assertNotIn("codex", usage.left_weeks(usage.moves()[str(self.root)]), "its reset week is let go")

    def test_a_shared_folder_seat_is_pinned_by_its_instructions_file(self):
        with patch.object(board, "folder_mates", return_value=[self.root.parent / "other"]), \
                patch.object(providers, "of", side_effect=lambda root: providers.get("claude" if root == self.root else "codex")):
            self.assertEqual(board.program_choices(self.root), {"claude"})
            self.assertIsNone(usage.pace_move(self.root, self.now)[0])

    def test_throttle_needs_a_sustained_gap_and_queues_only_the_largest_eligible_lead(self):
        smaller, biggest, pinned, idle = [self.root.parent / n for n in ("small", "big", "pinned", "idle")]
        roots = [smaller, biggest, pinned, idle]
        for root in roots:
            root.mkdir()
        board.project_settings(pinned, {"program_mode": "claude"})
        self.weeks["claude"] = (80, self.now + 3 * 86400)
        self.weeks["codex"] = (25, self.now + 4 * 86400)
        start, telemetry = self.now, self.now
        spend = {smaller: 4, biggest: 8, pinned: 9}

        def choose(minutes, throttle=True, new_reading=True):
            nonlocal telemetry
            self.now = start + 60 * minutes
            if new_reading:
                telemetry = self.now
            lead_moves.choose(roots, {"claude": 1.5} if throttle else {}, self.now)
            return lead_moves.load().get("choice")

        with patch.object(selection, "main", return_value=self.home), \
                patch.object(jobs, "recent_lead_spend", side_effect=lambda root, *_: spend.get(root)), \
                patch.object(usage, "reading", side_effect=lambda key: {"at": telemetry, "windows": {}}), \
                patch.object(lead_moves, "bad_times", return_value=[]):
            for minute in range(0, 121, 10):
                self.assertIsNone(choose(minute, new_reading=False), "one reading never triggers a move")
            self.assertEqual(choose(121)["root"], str(biggest))
            self.assertFalse(lead_moves.selected(smaller, self.now))
            self.assertIn("Next lead to move: big, because", turbo.report(self.now))
            self.assertIsNone(choose(122, throttle=False), "a stopped Throttle invalidates the choice")
            self.assertFalse(lead_moves.selected(biggest, self.now))
            self.assertIsNone(choose(123))
            self.weeks["codex"] = (85, self.weeks["codex"][1])
            self.assertIsNone(choose(130), "a reading without destination room breaks the streak")
            self.weeks["codex"] = (25, self.weeks["codex"][1])
            for minute in range(131, 251, 10):
                self.assertIsNone(choose(minute))
            self.assertEqual(choose(251)["root"], str(biggest))
            spend[smaller] = 30
            self.assertEqual(choose(252)["root"], str(biggest), "the queue keeps the chosen lead until landing")
            usage.remember(biggest, "claude", "codex", "pace", self.now)
            for minute in range(262, 492, 10):
                self.assertIsNone(choose(minute))
            self.assertIsNone(choose(491))
            self.assertEqual(choose(492)["root"], str(smaller))

    def test_pace_move_can_use_a_week_marked_early_and_lists_all_timing_deferrals(self):
        from colony import conversing, work
        self.weeks.update(claude=(99, self.now + 5 * 3600), codex=(85, self.now + 4 * 86400))
        with patch.object(selection, "main", return_value=self.home), \
                patch.object(pool, "pressure", side_effect=lambda key, now: 1.5 if key == "claude" else 1.2), \
                patch.object(work, "of", return_value=MagicMock(behind="one background command", handed_jobs=[{"id": "h1"}])), \
                patch.object(conversing, "said", return_value=self.now - 29 * 60):
            self.assertIsNone(usage.pace_move(self.root, self.now)[0])
            pool.mark_early("codex", now=self.now)
            self.assertEqual(usage.pace_move(self.root, self.now)[0], "codex")
            self.assertEqual(lead_moves.bad_times(self.root, "claude", "codex", self.now), [
                "a helper job is still running", "work is still running in the console (one background command)",
                "the person wrote to the project in the last 30 minutes", "Claude Code's week resets within six hours",
                "Codex has fewer than 20 points before it would hold the project"])

    def test_one_low_weekly_reading_cannot_erase_a_nest_preference(self):
        from colony import nest
        nest._save({"Suite": {"members": [str(self.root)]}})
        resets = self.weeks["claude"][1]
        self.weeks["claude"] = (70, resets)
        pool.prefer_nest("Suite", "claude", self.now + 7200, self.now)
        usage.folder().mkdir(parents=True, exist_ok=True)
        path = usage.folder() / "weeks.jsonl"

        def read(used, offset):
            self.weeks["claude"] = (used, resets)
            with path.open("a") as log:
                log.write(json.dumps(dict(p="claude", at=self.now + offset, used=used, resets_at=resets)) + "\n")
            return pool.priority(self.root, self.now + offset)

        self.assertEqual(read(70, 0), ("Suite", "claude"))
        self.assertEqual(read(0, 60), ("Suite", "claude"))
        self.assertEqual(read(71, 120), ("Suite", "claude"))
        self.assertEqual(read(2, 180), ("Suite", "claude"))
        self.assertIsNone(read(3, 240), "a confirmed cut clears the preference")

    def test_second_review_prefers_a_comparable_provider_in_both_directions(self):
        with patch.object(usage, "builds_stop", return_value=None):
            usual = pool.choose(self.root, "routine", self.now)
            self.assertEqual(usual["program"], "codex")
            self.assertIs(pool.choose_second_review(self.root, usual, "claude", self.now), usual)
            other = pool.choose_second_review(self.root, usual, "codex", self.now)
            self.assertEqual((other["program"], other["model"]), ("claude", self.home["model"]))
            self.holds["codex"] = 100
            usual = pool.choose(self.root, "routine", self.now)
            self.assertEqual(usual["program"], "claude")
            other = pool.choose_second_review(self.root, usual, "claude", self.now)
            self.assertEqual((other["program"], other["model"]), ("codex", self.other["model"]))

    def test_second_review_respects_missing_evidence_pins_and_usage_windows(self):
        self.holds["codex"] = 100
        usual = pool.choose(self.root, "routine", self.now)
        self.assertEqual(usual["program"], "claude")

        def choose():
            return pool.choose_second_review(self.root, usual, "claude", self.now)

        with patch.object(usage, "builds_stop", return_value="Codex's 5-hour window is spent"):
            self.assertIs(choose(), usual)
        with patch.object(usage, "builds_stop", return_value=None):
            with patch.object(selection, "pin_of", return_value={"model": self.home["model"]}):
                self.assertIs(choose(), usual)
            with patch.object(usage, "week_limits", return_value={"codex": 40}):
                self.assertIs(choose(), usual)
            for score in (None, 48, 58):
                with self.subTest(score=score):
                    self.other["evidence"]["score"] = score
                    self.assertIs(choose(), usual)

    def test_a_review_handed_out_first_pairs_with_a_native_second_review(self):
        prefix = "r12_export_paired_review_"
        first_brief = "Check that the export keeps the correct record count."
        second_brief = "Check how the export reads to its recipient."
        with patch.object(board, "root_of", return_value=self.root), \
                patch.object(usage, "builds_stop", return_value=None), \
                patch("subprocess.Popen", MagicMock()) as launch:
            for n, brief in enumerate((first_brief, second_brief), 1):
                payload = {"tool_name": "Agent", "cwd": str(self.root), "tool_use_id": f"toolu_{n}",
                           "tool_input": {"subagent_type": "colony-routine", "description": prefix + str(n),
                                          "prompt": brief}}
                reply = io.StringIO()
                hand.hook(io.StringIO(json.dumps(payload)), reply, console="claude")
                if n == 1:
                    self.assertIn("it is running", reply.getvalue().lower())
                else:
                    self.assertEqual(reply.getvalue(), "", "the second review proceeds by its native launch")
        launch.assert_called_once()
        [manifest] = hand.folder(self.root).glob("h*.json")
        self.assertEqual(json.loads(manifest.read_text())["prompt"], first_brief)
        self.assertEqual([r["program"] for r in board.read(self.root, "job-starts.jsonl")], ["codex", "claude"])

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
        self.assertEqual(pool.choose(self.root, "rote", self.now)["program"], "codex", "rote also uses the pool")
        with patch.object(selection, "pin_of", lambda root, role: {"model": "claude-opus-5-5"}):
            self.assertEqual(pool.choose(self.root, "routine", self.now)["program"], "claude", "a chosen model is theirs")
        self.holds["claude"] = None
        self.assertEqual(pool.choose(self.root, "routine", self.now)["program"], "claude", "unmeasured: no move")

    def test_its_own_program_past_the_persons_week_limit_sends_the_tier_to_one_with_room(self):
        # Dec 1: the person kept new work off Claude until its reset; a project's routine helper still went to Claude
        self.holds["codex"] = 100.0                      # dearer, but still qualified for the role
        self.other = pick("gpt-6.2-sol", "medium", 51.8, 0.41)
        self.weeks["claude"] = (94, self.now + 3 * 86400)
        with patch.object(usage, "week_limits", lambda root: {"claude": 90}):
            got = pool.choose(self.root, "routine", self.now)
            self.assertEqual((got["program"], got["model"]), ("codex", "gpt-6.2-sol"))
            self.assertIn("Claude Code's week is past this project's limit for it (90%), so nothing new starts there", got["why"])
            self.assertEqual(pool.choose(self.root, "rote", self.now)["program"], "codex", "rote also uses the pool")
            self.weeks["codex"] = (100, self.now + 3600)
            got = pool.choose(self.root, "routine", self.now)
            self.assertEqual(got["program"], "claude", "no other with room: it stays, and the project's hold is the bar")
            self.assertIn("used up", got["passed"]["codex"])
        self.weeks["codex"] = (50, self.now + 3.5 * 86400)
        with patch.object(usage, "week_limits", lambda root: {"claude": 95}):
            self.other = pick("gpt-6.2-sol", "low", 49.0, 0.41)
            self.assertIn("below 51.80", pool.choose(self.root, "routine", self.now)["passed"]["codex"])
            self.other = pick("gpt-6.2-sol", "medium", 51.8, 0.41)
            self.weeks["codex"] = self.weeks["claude"] = (50, self.now + 3.5 * 86400)
            self.assertEqual(pool.choose(self.root, "routine", self.now)["program"], "claude", "short of the limit: price decides")

    def test_a_week_limit_never_waives_the_helper_score_check(self):
        with patch.object(usage, "week_limits", return_value={"claude": 50}), patch.object(hand, "start") as launch:
            for home, other, reason in ((51.8, 49, "below 51.80"), (51.8, 51.7, "below 51.80"),
                                        (51.8, None, "isn't measured"), (None, 52, None)):
                with self.subTest(home=home, other=other):
                    self.home["evidence"]["score"] = home
                    self.other["evidence"]["score"] = other
                    got = pool.choose(self.root, "routine", self.now)
                    self.assertEqual(got["program"], "claude")
                    self.assertIs(pool.choose_second_review(self.root, got, "claude", self.now), got)
                    if reason:
                        self.assertIn(reason, got["passed"]["codex"])
                    message, started = hand.begin(self.root, "routine", "Check the report.", str(self.root), now=self.now)
                    self.assertFalse(started)
                    self.assertIn("week limit", message)
            launch.assert_not_called()

    def test_a_week_limit_does_not_send_a_helper_to_a_provider_at_its_short_limit(self):
        reset = self.now + 3 * 86400
        self.weeks.update(claude=(94, reset), codex=(44, reset))
        windows = {"weekly": {"used": 44, "resets_at": reset},
                   "5-hour": {"used": 100, "resets_at": self.now + 3600}}
        home = usage.reading("claude")
        with patch.object(usage, "week_limits", return_value={"claude": 90}), \
                patch.object(usage, "reading", lambda key: home if key == "claude" else {"at": self.now, "windows": windows}):
            got = pool.choose(self.root, "routine", self.now)
            self.assertEqual(got["program"], "claude")
            self.assertIn("5-hour", got["passed"]["codex"])
            windows["5-hour"]["resets_at"] = self.now
            self.assertEqual(pool.choose(self.root, "routine", self.now)["program"], "codex")

    def test_the_week_behind_cannot_take_builds_at_its_short_limit(self):
        reset = self.now + 3 * 86400
        self.weeks = {"claude": (60, reset), "codex": (30, reset)}
        with patch.object(usage, "builds_stop", side_effect=lambda key, now: "at its short limit" if key == "codex" else None):
            got = pool.choose(self.root, "routine", self.now)
        self.assertEqual(got["program"], "claude")
        self.assertEqual(got["passed"]["codex"], "at its short limit")

    def test_a_week_past_its_reset_before_its_next_reading_is_a_fresh_one(self):
        # Dec 1: Codex turned over at 8:41 PM, its next reading came at 8:47; builds started at 8:45 stayed on Claude
        self.weeks = {"claude": (98, self.now + 2.75 * 86400), "codex": (0, self.now - 240)}
        self.assertEqual(pool.pressure("codex", self.now), 1.0)
        got = pool.choose(self.root, "routine", self.now)
        self.assertEqual(got["program"], "codex", got.get("passed"))

    def test_a_fresh_early_week_takes_builds_before_its_capacity_is_estimated(self):
        self.weeks = {"claude": (61, self.now + 2.75 * 86400), "codex": (0, self.now + pool.WEEK)}
        self.holds.pop("codex")
        self.assertEqual(pool.choose(self.root, "routine", self.now)["program"], "codex", "a gap needs no price")
        pool.mark_early("codex", now=self.now)
        for capacity in (3000.0, None):
            with self.subTest(home_capacity=capacity):
                self.holds["claude"] = capacity
                got = pool.choose(self.root, "routine", self.now)
                self.assertEqual(got["program"], "codex", got.get("passed"))
                self.assertIn("used up before the person resets it", got["why"])
        self.other = pick("gpt-6.2-sol", "low", 49.0, 0.2)
        self.assertEqual(pool.choose(self.root, "routine", self.now)["program"], "claude")
        self.other = pick("gpt-6.2-sol", "medium", 52.7, 0.41)
        with patch.object(usage, "week_limits", return_value={"codex": 1}):
            self.weeks["codex"] = (1, self.now + pool.WEEK)
            self.assertEqual(pool.choose(self.root, "routine", self.now)["program"], "claude")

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

    def test_expected_and_pressure_share_the_clock_of_a_cut_week(self):
        reset, start, base = self.now + 48 * 3600, self.now - 48 * 3600, 10
        with patch.object(pool, "began", return_value=(start, base)):
            expected = turbo.expected(reset, self.now, began=(start, base))
            self.assertEqual(expected, 55)
            for used, comparison in ((54, self.assertLess), (55, self.assertAlmostEqual), (56, self.assertGreater)):
                self.weeks["codex"] = (used, reset)
                comparison(pool.pressure("codex", self.now), 1.0)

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

    def test_a_finishing_week_with_room_to_lose_routes_first(self):
        from colony import turbo
        # Nov 26: Claude's week 91% used, 20 hours from its reset, its busiest projects moved off a day before (a point a
        # day since); Codex's 14% used with five days to go. By the whole week's rate Claude's ran out, and builds left it.
        self.weeks = {"claude": (91, self.now + 20 * 3600), "codex": (14, self.now + 5.4 * 86400)}
        with patch.object(turbo, "rate", lambda key, now: 0.11 if key == "claude" else 0.57):
            self.assertEqual(pool.pressure("claude", self.now), pool.ENDING, "on course for 93%: the reset takes the rest")
            got = pool.choose(self.root, "routine", self.now)
            self.assertEqual(got["program"], "claude", "room about to expire has first call even without a Turbo record")
            self.assertEqual(got["zones"], {"claude": 0, "codex": 1})
        with patch.object(turbo, "rate", lambda key, now: 0.42):    # on course for 99.4%: room it would use
            self.assertGreater(pool.pressure("claude", self.now), 0.9)
            got = pool.choose(self.root, "routine", self.now)
            self.assertEqual(got["program"], "codex")
            self.assertEqual(got["zones"], {"claude": 2, "codex": 1})
        with patch.object(turbo, "rate", lambda key, now: None):    # no recent rate: the whole week's decides, as before
            self.assertEqual(pool.choose(self.root, "routine", self.now)["program"], "codex")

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

    def test_a_week_all_but_used_hours_out_is_never_the_cheapest_place(self):
        # a review, Nov 27: 99.8% used six hours out, quiet for three, weighed 0 and drew builds that would run out partway
        from colony import turbo
        self.patch_short = patch.object(usage, "stops_short", lambda key, now=None: False)    # no credits past its limit
        self.patch_short.start(); self.addCleanup(self.patch_short.stop)
        self.weeks["codex"] = (99.8, self.now + 6 * 3600)
        with patch.object(turbo, "rate", lambda key, now: 0):
            self.assertGreater(pool.pressure("codex", self.now), 1, "no room to leave: dear, not free")
            got = pool.choose(self.root, "routine", self.now)
        self.assertEqual(got["program"], "claude")
        self.assertIn("all but used", got["passed"]["codex"])
        self.weeks["codex"] = (99.8, self.now + 1800)                # its last half hour: what's left goes before the reset
        with patch.object(turbo, "rate", lambda key, now: 0):
            self.assertIsNone(pool.kept("codex", self.now))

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
        self.assertIn("its weekly usage is further ahead relative to its schedule", said)
        self.weeks["codex"] = (86, self.now + 3600)                  # its last hour, with room it would lose
        said = pool.placing(self.root, self.now)
        self.assertTrue(said.startswith("A new build here starts on Codex now: "), said)
        with patch.object(hand, "caught", lambda provider, root=None: False):
            self.assertIn("its own program", pool.placing(self.root, self.now), "no promise where no start is caught")
        with patch.object(providers, "of", lambda root: providers.PROVIDERS["codex"]):
            self.assertNotIn("can't move", pool.placing(self.root, self.now), "a Codex-led project's starts are caught")
        with patch.object(board, "projects", lambda *a, **k: [self.root]):
            self.assertEqual(pool.board_line(self.now), "Auto: Codex is next, 13 points behind its pace.")
            self.weeks = {"claude": (67, self.now + 3 * 86400), "codex": (66, self.now + 3 * 86400)}
            self.assertEqual(pool.board_line(self.now),
                             "Auto: Codex is next, 9 points ahead of its pace, nearly even with Claude Code.")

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
        generic = {"subagent_type": "general-purpose", "description": "Rehearse", "prompt": "Play the owner's day."}
        with patch.object(board, "root_of", lambda path=".": self.root), patch("subprocess.Popen", MagicMock()):
            hand.hook(io.StringIO(json.dumps(dict(payload, tool_input=generic))), out)
        self.assertIn("ran this routine helper on Codex", json.loads(out.getvalue())["hookSpecificOutput"]["permissionDecisionReason"],
                      "Claude Code's all-purpose helper is placed as a routine one (Dec 10)")
        out = io.StringIO()
        hand.hook(io.StringIO("garbage"), out)
        self.assertEqual(out.getvalue(), "", "any error lets the helper start")

    def test_a_general_purpose_helper_gets_no_running_notes(self):
        # a project's report, Dec 16: blind readers given an item's running notes met the hypothesis under test in
        # their head, and added notes to a reply asked to be exact; the guides' blind reader is the all-purpose helper
        from colony import worknotes
        said = ("R7", self.root / ".board" / "worknotes" / "R7.md", "Running notes for R7: read them.")
        for name, expect in (("general-purpose", False), ("colony-routine", True)):
            with self.subTest(name=name):
                for f in hand.folder(self.root).glob("*.json"):
                    f.unlink()
                payload = {"tool_name": "Agent", "cwd": str(self.root), "tool_input": {
                    "subagent_type": name, "description": "R7 blind read", "prompt": "Answer in JSON only."}}
                with patch.object(board, "root_of", lambda path=".": self.root), patch("subprocess.Popen", MagicMock()), \
                        patch.object(worknotes, "for_start", return_value=said):
                    hand.hook(io.StringIO(json.dumps(payload)), io.StringIO())
                job = json.loads(next(hand.folder(self.root).glob("*.json")).read_text())
                self.assertEqual("Running notes for R7" in job["prompt"], expect)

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

    def test_a_tell_goes_in_with_the_helpers_next_command_and_cuts_nothing_off(self):
        # a project's report, Jan 2: a walk of 338 steps was ended twice by an amendment, which interrupted the helper
        # after a minute; its program ends what it started in the background with it
        from colony import waiting
        choice = dict(program="claude", model="claude-opus-5-6", effort="low", why="room")
        job = hand.start(self.root, "routine", choice, {"prompt": "Walk it."}, str(self.root), popen=MagicMock())
        session = "77109f1e-484a-433a-adb1-c098b60b2ed5"
        (hand.folder(self.root) / f"{job['id']}.progress.log").write_text(json.dumps(dict(type="system", session_id=session)))
        said, queued = hand.tell(self.root, job["id"], "Read the known points too.")
        self.assertTrue(queued)
        self.assertIn("carries on", said)

        def command(env=None, **more):
            out = io.StringIO()
            payload = dict(tool_name="Bash", tool_input={"command": "ls"}, session_id=session, **more)
            with patch.dict(os.environ, {"COLONY_HAND": job["id"], "COLONY_PROJECT": str(self.root), **(env or {})}):
                waiting.hook("claude", io.StringIO(json.dumps(payload)), out)
            return out.getvalue()
        self.assertEqual(command(agent_id="a1"), "", "a helper's own helper is not the one told")
        self.assertEqual(command({"COLONY_HAND": ""}), "", "nor is the lead")
        given = json.loads(command())["hookSpecificOutput"]
        self.assertIn("Read the known points too.", given["additionalContext"])
        self.assertNotIn("permissionDecision", given, "its command runs as it would have")
        self.assertEqual(command(), "", "told once")
        self.assertTrue(json.loads((hand.folder(self.root) / f"{job['id']}.json").read_text())["tells"][0]["sent"])

    def _told_inside_a_command(self, now):
        """Whether a run inside a command that outlasts TELL_WAIT is interrupted for an amendment."""
        import subprocess
        choice = dict(program="codex", model="gpt-6.2-sol", effort="medium", why="cheaper")
        job = hand.start(self.root, "routine", choice, {"prompt": "Walk it."}, str(self.root), popen=MagicMock())
        proc, again = MagicMock(returncode=None, pid=4242), MagicMock(returncode=0)
        clock, runs = [1000.0], []

        def wait(timeout):
            clock[0] += 30
            if proc.wait.call_count == 1:
                self.assertTrue(hand.tell(self.root, job["id"], "Report it at once.", now=now)[1])
            if proc.wait.call_count > 20:
                proc.returncode = 0
            if proc.returncode is not None:
                return proc.returncode
            raise subprocess.TimeoutExpired("codex", timeout)

        def launch(cmd, **kw):
            runs.append(cmd)
            kw["stdout"].write("session id: 01a20a68-bfa3-7491-aa05-2c117cd0d906\n")
            Path(cmd[cmd.index("-o") + 1]).write_text("Walked.")
            return proc if len(runs) == 1 else again
        proc.wait.side_effect = wait
        with patch.object(hand, "watched", return_value=[dict(gone=None, age=1, tree={}, command="walk", pid=1)]), \
                patch.object(hand.time, "monotonic", side_effect=lambda: clock[0]), \
                patch.object(hand, "settle", side_effect=lambda p: setattr(p, "returncode", 1)) as settle:
            done = hand.run(self.root, job["id"], popen=launch)
        self.assertTrue(done["tells"][0]["sent"], "given at its end at the latest")
        return settle.called

    def test_a_long_command_is_cut_off_for_a_tell_only_when_the_agent_says_now(self):
        self.assertFalse(self._told_inside_a_command(False))
        self.assertTrue(self._told_inside_a_command(True))

    def test_a_tell_no_command_takes_in_is_carried_into_the_same_session(self):
        import signal
        import subprocess
        from colony import cli

        choice = dict(program="codex", model="gpt-6.2-sol", effort="medium", why="cheaper")
        job = hand.start(self.root, "routine", choice, {"prompt": "Build it."}, str(self.root), popen=MagicMock())
        ident = job["id"]
        session = "01a20a68-bfa3-7491-aa05-2c117cd0d906"
        lines = ["Keep the old format.", "Cover empty input.", "Check the docs as well."]
        original = MagicMock(returncode=None, pid=4242)
        first_resume = MagicMock(returncode=0)
        last_resume = MagicMock(returncode=0)
        runs = []

        def wait(timeout):
            if original.returncode is not None:
                return original.returncode
            if original.wait.call_count == 1:
                self.assertEqual(cli.main(["hand", "--tell", ident, lines[0]]), 0)
            raise subprocess.TimeoutExpired("codex", timeout)

        def interrupt(pid, sig):
            self.assertEqual((pid, sig), (original.pid, signal.SIGINT))
            self.assertEqual(original.wait.call_count, 2, "let the running command finish before interrupting")
            self.assertTrue(hand.tell(self.root, ident, lines[1])[1])  # during settle, before the resume is launched
            original.returncode = 1

        def launch(cmd, **kw):
            runs.append(cmd)
            if len(runs) == 1:
                kw["stdout"].write(f"session id: {session}\n")
                return original
            if len(runs) == 2:
                return first_resume
            Path(cmd[cmd.index("-o") + 1]).write_text("Built it against the amended brief.")
            return last_resume

        def during_resume(brief):
            self.assertTrue(hand.tell(self.root, ident, lines[2])[1])  # after the runner took the first two

        original.wait.side_effect = wait
        first_resume.stdin.write.side_effect = during_resume
        with patch.object(board, "root_of", return_value=self.root), patch("sys.stdout", new_callable=io.StringIO), \
                patch.object(hand, "watched", side_effect=[[{"gone": None}], []]) as watched, patch.object(hand, "TELL_WAIT", 0), \
                patch.object(hand.os, "kill", side_effect=interrupt) as kill:
            done = hand.run(self.root, ident, popen=launch)
        kill.assert_called_once()
        self.assertTrue(watched.call_args_list[0].args[2], "scan for a command when the first tell lands")
        self.assertEqual(len(runs), 3)
        for cmd in runs[1:]:
            self.assertEqual(cmd[:3], ["codex", "exec", "resume"])
            self.assertIn(session, cmd)
        first_resume.stdin.write.assert_called_once_with(
            hand.AMENDED + "\n\nAmendments from the agent, in order:\n\n" + "\n\n".join(lines[:2]))
        last_resume.stdin.write.assert_called_once_with(
            hand.AMENDED + "\n\nAmendments from the agent, in order:\n\n" + lines[2])
        record = json.loads((hand.folder(self.root) / f"{ident}.json").read_text())
        self.assertEqual(record, done)
        self.assertEqual(record["state"], "done")
        self.assertEqual([entry["line"] for entry in record["tells"]], lines)
        self.assertTrue(all(entry["at"] and entry["sent"] for entry in record["tells"]))
        note = board.notes(self.root)[-1]["text"]
        self.assertIn("Built it against the amended brief.", note)
        for line in lines:
            self.assertIn(line, note)

    def test_tell_refuses_a_program_without_resume_and_jobs_that_are_not_running(self):
        from colony import cli

        choice = dict(program="codex", model="gpt-6.2-sol", effort="medium", why="cheaper")
        job = hand.start(self.root, "routine", choice, {"prompt": "Build it."}, str(self.root), popen=MagicMock())
        ident = job["id"]
        path = hand.folder(self.root) / f"{ident}.json"
        with patch.object(board, "root_of", return_value=self.root), \
                patch.object(providers.get("codex"), "hand_resume_command", return_value=None):
            for state, target, reason in (("running", ident, "Codex cannot resume"),
                                          ("paused", ident, "not running (paused)"),
                                          ("done", ident, "not running (done)"),
                                          ("done", "hunknown", "No handed job hunknown")):
                with self.subTest(state=state, target=target), patch("sys.stderr", new_callable=io.StringIO) as err:
                    board.save_json(path, dict(job, state=state))
                    self.assertEqual(cli.main(["hand", "--tell", target, "Keep going."]), 1)
                    self.assertIn(reason, err.getvalue())
                    self.assertIn("Continue from its report" if state == "done" and target == ident else
                                  "Stop and restart the helper", err.getvalue())
                    if target != ident:
                        self.assertIn("SendMessage", err.getvalue())
                    self.assertEqual(json.loads(path.read_text())["tells"], [])

    def test_a_server_the_program_opens_with_is_no_command_of_the_run(self):
        # a project's report, Dec 16: three helpers were carried on for a plugin's server their program had started
        # as it opened (npm, then a shell), which ended with the program as a command left running would
        import subprocess, sys, time
        script = ("import subprocess, time\n"
                  "subprocess.Popen(['timeout', '30', 'sh', '-c', 'sleep 30 # opened'])\n"
                  "time.sleep(1.0)\n"
                  "subprocess.Popen(['sh', '-c', 'sleep 30 # ran'])\n"
                  "subprocess.Popen(['timeout', '30', 'sh', '-c', 'sleep 30 # ran later'])\n"
                  "time.sleep(30)\n")
        program = subprocess.Popen([sys.executable, "-c", script])
        try:
            time.sleep(1.8)
            with patch.object(hand, "OPENING", 0.5):
                seen = [c["command"] for c in hand.commands(program.pid)]
            self.assertEqual(sorted(seen), ["sh -c sleep 30 # ran", "sh -c sleep 30 # ran later"],
                             "what it opened with is passed over; a command it ran, at once or through another process, is not")
        finally:
            for pid in [program.pid] + hand.descendants(program.pid):
                try:
                    os.kill(pid, 9)
                except OSError:
                    pass
            program.wait()

    def test_a_run_that_ends_inside_its_own_command_is_carried_on_once_what_lives_on_of_it_has_ended(self):
        # a project's report, Dec 12: a chores helper twice ended its run while its own test run still waited for
        # cores, its work unchecked and uncommitted; its program ended the queued run with it
        import sys
        choice = dict(program="codex", model="m", effort="high", why="placed there")
        script = (
            "import os, signal, subprocess, sys, time\n"
            "out, mark, mode = sys.argv[1:4]\n"
            "resumed = 'resume' in sys.argv\n"
            "print('session id: s1', flush=True)\n"
            "if resumed:\n"
            "    open(mark + '.seen', 'a').write(str(os.path.exists(mark)) + ' ' + sys.stdin.read().split(':')[0] + '\\n')\n"
            "    if mode == 'leave':\n"
            "        open(out, 'w').write('Done: the suite passed; committed.'); sys.exit(0)\n"
            "if mode in ('leave', 'always'):\n"
            "    # a suite in the program's own terminal, part of it in a process group of its own (a time limit's)\n"
            "    sh = subprocess.Popen(['sh', '-c', f'setsid sh -c \"sleep 1.5; touch {mark}\" & sleep 60; true'],\n"
            "                          process_group=0)\n"
            "    time.sleep(1.2)\n"
            "    os.killpg(sh.pid, signal.SIGKILL); sh.wait()     # its program ends its terminals as it ends\n"
            "elif mode == 'waited':\n"
            "    subprocess.run(['sh', '-c', 'sleep 1.2; true']); time.sleep(1.5)   # its report, written after\n"
            "open(out, 'w').write('Not ready: the suite is still running.')\n")
        mark = self.root / "suite.done"

        def fake(mode):
            run = lambda out, resume=False: [sys.executable, "-c", script, str(out), str(mark), mode,
                                             *(["resume"] if resume else [])]
            return MagicMock(label="Codex", hand_env=lambda: {}, hand_changed=lambda said: False,
                             hand_command=lambda m, e, cwd, out, perms: run(out),
                             hand_resume_command=lambda m, e, cwd, out, perms, session: run(out, True),
                             hand_session=lambda said: "s1" if "session id: s1" in (said or "") else None)

        def ran(mode):
            for f in (mark, Path(f"{mark}.seen")):
                f.unlink(missing_ok=True)
            job = hand.start(self.root, "chores", choice, {"prompt": "Fix it; commit before you hand in."},
                             str(self.root), popen=MagicMock())
            with patch.object(board, "project_settings", lambda root: ({"permissions": "all"}, {})), \
                    patch.object(providers, "get", lambda key: fake(mode)), patch.object(hand, "STEP", 0.1), \
                    patch.object(hand, "QUIET_LOOK", 0.1), patch.object(hand, "LINGER", 0.5), \
                    patch.object(hand, "TICK", 0.05), patch.object(hand, "GRACE", 0.5):
                done = hand.run(self.root, job["id"])
            seen = Path(f"{mark}.seen")
            return done, board.notes(self.root)[-1]["text"], seen.read_text().splitlines() if seen.exists() else []

        done, note, resumed = ran("leave")
        self.assertEqual(resumed, ["True Your run ended while a command you started was still running"],
                         "carried on once, in its conversation, only after the part that lived on had ended")
        self.assertEqual((done["state"], done["carried"]), ("done", 1))
        self.assertIn("(colony carried it on once after it ended inside a command it had started)", note)
        self.assertIn("Done: the suite passed; committed.", note, "the report it gave once carried on")
        self.assertNotIn("Not ready", note)

        done, note, resumed = ran("always")
        self.assertEqual(len(resumed), hand.CARRY, "carried on at most CARRY times")
        self.assertEqual(done["carried"], hand.CARRY)
        self.assertIn("Not ready: the suite is still running.", note, "then its report goes to the agent as it is")

        for mode in ("waited", "none"):
            done, note, resumed = ran(mode)
            self.assertEqual(resumed, [], f"{mode}: a run whose commands ended before it did is not carried on")
            self.assertNotIn("carried", done)
        lines = hand.LEFT_RUNNING.format(command="sh -c x", minutes=3)
        self.assertIn("long steps (minutes, not seconds)", lines)
        self.assertIn("replaces the one before", lines)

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

    def test_a_run_that_ends_with_no_report_separates_service_failures_from_safety_stops(self):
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
        with patch.object(board, "project_settings", lambda root: ({"permissions": "all"}, {})):
            other = hand.start(self.root, "routine", choice, given, str(self.root), popen=MagicMock())
            hand.run(self.root, other["id"], popen=codex("ERROR: Quota exceeded. Check your plan.\n"))
            note = board.notes(self.root)[-1]["text"]
            self.assertIn("gave no report: it ended with exit status 1. Codex said: “Quota exceeded.”", note)
            self.assertIn("confirmed service outage only", note)
            self.assertIn("usage holds", note)
            job = hand.start(self.root, "routine", choice, given, str(self.root), popen=MagicMock())
            done = hand.run(self.root, job["id"], popen=codex(refusal))
        note = board.notes(self.root)[-1]["text"]
        self.assertIn("Codex said: “This content was flagged for possible cybersecurity risk.”", note)
        self.assertNotIn("platform.example", note, "its first sentence only")
        self.assertIn("Do not retry or switch providers", note)
        self.assertIn("Tell the person", note)
        self.assertTrue(done["refused"])
        self.assertEqual(done["state"], "failed")
        blind = hand.start(self.root, "routine", choice, dict(given, blind=True), str(self.root), popen=MagicMock())
        with patch.object(hand, "_blind_folder", return_value=None):
            done = hand.run(self.root, blind["id"], popen=codex(refusal + "ERROR: You've hit your limit.\n"))
        self.assertEqual(done["state"], "failed", "a usage reset cannot restart a refused review")
        self.assertIn("Do not retry", board.notes(self.root)[-1]["text"])

    def test_a_helper_paused_before_its_session_is_printed_restarts_with_its_brief_at_reset(self):
        import subprocess

        choice = dict(program="claude", model="m", why="placed there")
        job = hand.start(self.root, "routine", choice, {"prompt": "Build it."}, str(self.root), popen=MagicMock())
        ident = job["id"]
        reset = self.now + 3600
        windows = {"weekly": {"used": 100, "resets_at": reset}}
        proc = MagicMock(returncode=1)
        proc.wait.side_effect = subprocess.TimeoutExpired("claude", hand.STEP)
        with patch.object(board, "projects", return_value=[self.root]), \
                patch.object(usage, "reading", return_value={"at": self.now, "windows": windows}), \
                patch.object(hand, "settle") as settle:
            self.assertEqual(hand.hold(self.now), [(ident, "paused")])
            paused = hand.run(self.root, ident, popen=MagicMock(return_value=proc))
            settle.assert_called_once_with(proc)
            self.assertEqual(paused["state"], "paused")
            self.assertFalse(paused.get("session"))
            self.assertEqual(hand.hold(reset - 1), [])
            with patch.object(hand.subprocess, "Popen", side_effect=OSError("launch failed")):
                self.assertEqual(hand.hold(reset), [])
            self.assertIn("is paused", board.open_notes(self.root)[0]["text"])
            with patch.object(hand.subprocess, "Popen") as spawn:
                self.assertEqual(hand.hold(reset), [(ident, "resumed")])
                self.assertEqual(spawn.call_args.args[0][-1], ident)
            fresh, _ = board.deliver(self.root)
            self.assertEqual(len(fresh), 1)
            self.assertTrue(fresh[0]["quiet"])
            self.assertIn(ident, fresh[0]["text"])
            self.assertIn("restarted", fresh[0]["text"])
            self.assertNotIn("is paused", fresh[0]["text"])
            restarted = MagicMock(returncode=0)
            hand.run(self.root, ident, popen=MagicMock(return_value=restarted))
            restarted.stdin.write.assert_called_once_with(
                hand.PREAMBLE.format(doc=providers.of(self.root).instructions) + "Build it.")

    def test_a_lead_that_already_recorded_a_pause_hears_of_the_resume(self):
        notice = board.add_note(self.root, None, "Job h1 is paused.", author="colony", kind="helper", quiet=True)
        board.deliver(self.root)
        board.append(self.root, "notes.jsonl", dict(type="addressed", of=notice["id"], at=board.now(),
                                                   text="Recorded in handoff."))
        job = dict(id="h1", program="codex", session="original", state="paused", pause_note=notice["id"])
        board.save_json(hand.folder(self.root) / "h1.json", job)
        hand.carry_on(self.root, job, popen=MagicMock())
        self.assertEqual(board.notes(self.root)[0]["reply"], "Recorded in handoff.")
        fresh, _ = board.deliver(self.root)
        self.assertEqual(len(fresh), 1)
        self.assertIn("h1 resumed", fresh[0]["text"])
        self.assertTrue(fresh[0]["quiet"])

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


    def test_a_long_run_is_checked_in_on_at_four_hours_and_carries_on(self):
        # the person, Dec 9: a long run of work worth doing is checked on, not cut; the 6 runs stopped at four hours
        # had all built and committed their work, and three lost their last wide test run to the cut
        choice = dict(program="codex", model="gpt-6.2-sol", effort="medium", why="cheaper")
        job = hand.start(self.root, "routine", choice, {"prompt": "Build it.", "description": "Build"}, str(self.root),
                         popen=MagicMock())
        waits = []

        class Run:
            def __init__(self, cmd, stdin, stdout, stderr, text, cwd, env):
                self.cmd, self.pid, self.stdin, self.returncode = cmd, 4242, self, None
                self.out = Path(cmd[cmd.index("-o") + 1])
                stdout.write("session id: 01a20a68-bfa3-7491-aa05-2c117cd0d906\nrunning the change-tier suite\n")
                stdout.flush()

            def write(self, text):
                pass

            def close(self):
                pass

            def wait(self, timeout=None):
                waits.append(1)
                if len(waits) < 12:
                    __import__("time").sleep(0.01)
                    raise __import__("subprocess").TimeoutExpired("codex", timeout)
                self.out.write_text("Built it, committed, and its suite passed.")
                self.returncode = 0
                return 0

        with patch.object(board, "project_settings", lambda root: ({"permissions": "all"}, {})), \
                patch.object(hand, "STEP", 0.01), patch.object(hand, "CHECK_IN", 0.03), \
                patch.object(hand.os, "kill", lambda pid, sig: self.fail("a run checked in on is not interrupted")):
            done = hand.run(self.root, job["id"], popen=Run)
        said = [n["text"] for n in board.notes(self.root)]
        told = [t for t in said if "has run" in t and "It carries on" in t]
        self.assertEqual(len(told), 1, "told once")
        self.assertIn("running the change-tier suite", told[0], "with its last lines")
        self.assertIn(f"colony hand --stop {job['id']}", told[0], "and how to stop it")
        self.assertIn("up to 8", told[0])
        self.assertEqual(done["state"], "done")
        self.assertIn("its suite passed", said[-1])

    def _quiet_run(self, tier="routine", says="thinking it over\n", busy=False):
        """A handed run on Codex that prints `says` at each wait, with its processes inside a command or not; the
        notes it left."""
        choice = dict(program="codex", model="gpt-6.2-sol", effort="medium", why="cheaper")
        job = hand.start(self.root, tier, choice, {"prompt": "Build it.", "description": "Build"}, str(self.root),
                         popen=MagicMock())
        waits = []

        class Run:
            def __init__(self, cmd, stdin, stdout, stderr, text, cwd, env):
                self.cmd, self.pid, self.stdin, self.returncode = cmd, 4242, self, None
                self.out, self.log = Path(cmd[cmd.index("-o") + 1]), Path(stdout.name)
                stdout.write("session id: 01a20a68-bfa3-7491-aa05-2c117cd0d906\n")
                stdout.flush()

            def write(self, text):
                pass

            def close(self):
                pass

            def wait(self, timeout=None):
                waits.append(1)
                if len(waits) < 25:
                    with open(self.log, "a") as fh:
                        fh.write(says)
                    __import__("time").sleep(0.01)
                    raise __import__("subprocess").TimeoutExpired("codex", timeout)
                self.out.write_text("Built it.")
                self.returncode = 0
                return 0

        with patch.object(board, "project_settings", lambda root: ({"permissions": "all"}, {})), \
                patch.object(hand, "STEP", 0.01), patch.object(hand, "QUIET_LOOK", 0.01), \
                patch.object(hand, "QUIET", 0.08), patch.object(hand, "commands", lambda pid: [dict(pid=pid, command="a test", age=1, tree={pid: 0})] if busy else []), \
                patch.object(hand, "_lives", lambda pid, start: busy), \
                patch.object(hand.os, "kill", lambda pid, sig: self.fail("a quiet run is not interrupted")):
            done = hand.run(self.root, job["id"], popen=Run)
        self.assertEqual(done["state"], "done")
        return job, [n["text"] for n in board.notes(self.root) if "changed no file" in n["text"]]

    def test_a_program_that_never_begins_is_ended_and_said_so(self):
        # Dec 27, 2026: Codex hung at every start for three hours, and its helpers were said to be carrying on
        for says, state in (("Warning: a flag is deprecated.\n", "stopped"), ("session id: 01a20a68-bfa3-7491-aa05-2c117cd0d906\n", "done")):
            choice = dict(program="codex", model="gpt-6.2-sol", effort="medium", why="cheaper")
            job, waits = hand.start(self.root, "routine", choice, {"prompt": "Build it.", "description": "Build"},
                                    str(self.root), popen=MagicMock()), []

            class Run:
                def __init__(self, cmd, stdin, stdout, stderr, text, cwd, env):
                    self.pid, self.stdin, self.returncode = 4242, self, None
                    self.out = Path(cmd[cmd.index("-o") + 1])
                    stdout.write(says)
                    stdout.flush()

                write = lambda self, text: None
                close = lambda self: None

                def wait(self, timeout=None):
                    waits.append(1)
                    if len(waits) < 25:
                        __import__("time").sleep(0.01)
                        raise __import__("subprocess").TimeoutExpired("codex", timeout)
                    self.out.write_text("Built it.")
                    self.returncode = 0
                    return 0

            with patch.object(board, "project_settings", lambda root: ({"permissions": "all"}, {})), \
                    patch.object(hand, "BEGINS", 0.1), patch.object(hand, "end", lambda proc: 1), \
                    patch.object(hand, "commands", lambda pid: []):
                done = hand.run(self.root, job["id"], popen=Run)
            self.assertEqual(done["state"], state)
            self.assertEqual("never began" in board.notes(self.root)[-1]["text"], state == "stopped")

    def test_a_run_that_changes_nothing_for_a_while_is_checked_in_on_once(self):
        # the person, Dec 9: 20 to 30 minutes of touching nothing is long enough to look
        job, told = self._quiet_run()
        self.assertEqual(len(told), 1, "told once")
        self.assertIn("thinking it over", told[0], "with its last lines")
        self.assertIn(f"colony hand --stop {job['id']}", told[0])
        self.assertIn("It carries on", told[0])

    def test_a_run_that_keeps_editing_or_sits_in_a_command_is_not_told(self):
        self.assertEqual(self._quiet_run(says="apply patch\npatch: completed\n/tmp/x.py\n")[1], [], "it is editing")
        self.assertEqual(self._quiet_run(busy=True)[1], [], "time in a command (a test, a wait for a slot) isn't counted")
        self.assertEqual(self._quiet_run(tier="step-up")[1], [], "a step-up writes nothing until its report")


class CodexLedTest(unittest.TestCase):
    """R202: a Codex-led project's helpers go to Claude Code where the pool sends them. Codex's spawn tool hands its
    hook the brief encrypted, so the start is refused with the command that runs it there, the brief on stdin."""
    AWAY = dict(program="claude", model="claude-opus-5-5", effort="high", why="Claude Code's week is to be used up")
    HOME = dict(program="codex", model="gpt-6.2-sol", effort="medium", why="its own program", passed={})

    def setUp(self):
        PoolTest.setUp(self)                            # its weeks and picks, its temp home
        self.goes = dict(self.HOME)
        for target, name, value in ((providers, "of", lambda root: providers.PROVIDERS["codex"]),
                                    (pool, "choose", lambda root, tier, now=None: dict(self.goes)),
                                    (board, "root_of", lambda path=".": self.root)):
            p = patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)

    def payload(self, **given):
        # as Codex 0.172 hands it (Nov 27): the full tool name, the brief encrypted
        return {"tool_name": "collaborationspawn_agent", "cwd": str(self.root), "session_id": "s", "turn_id": "t",
                "tool_use_id": "call_1", "agent_type": "colony-stepup",       # the caller's own type: not the tier
                "tool_input": dict({"agent_type": "colony-routine", "fork_turns": "none", "task_name": "r12_export",
                                    "message": "gAAAAABrChaYc-CTytF6"}, **given)}

    def hook(self, payload):
        out = io.StringIO()
        with patch("subprocess.Popen", MagicMock()) as started:
            hand.hook(io.StringIO(json.dumps(payload)), out, console="codex")
        return out.getvalue(), started

    def test_codex_catches_its_spawn_tool_by_its_full_name(self):
        codex = providers.get("codex")
        self.assertTrue(hand.caught(codex))
        [entry] = [e for e in providers.hook_entries(codex)["PreToolUse"] if "hand --hook" in e["hooks"][0]["command"]]
        import re
        self.assertTrue(re.fullmatch(entry["matcher"], "collaborationspawn_agent"), "the prefixed name is matched")
        self.assertTrue(re.fullmatch(entry["matcher"], "spawn_agent"))
        self.assertIsNone(re.fullmatch(entry["matcher"], "exec_command"))
        self.assertEqual(entry["hooks"][0]["command"], "colony hand --hook --console codex")

    def test_a_codex_start_kept_at_home_passes_untouched(self):
        said, started = self.hook(self.payload())
        self.assertEqual(said.strip(), "{}", "Codex's hooks answer in JSON, letting it through")
        started.assert_not_called()
        self.assertFalse(hand.folder(self.root).exists() and list(hand.folder(self.root).glob("h*.json")))
        [noted] = board.read(self.root, "job-starts.jsonl")
        self.assertEqual((noted["tier"], noted["program"], noted["description"]), ("routine", "codex", "r12_export"))
        for other in ({"agent_type": "explorer"}, {"agent_type": None, "task_name": "r12_look"}):
            said, _ = self.hook(self.payload(**other))
            self.assertEqual(said.strip(), "{}", "not a colony tier: as it is")
        self.goes = dict(self.AWAY)
        said, _ = self.hook(dict(self.payload(), tool_name="exec_command"))
        self.assertEqual(said.strip(), "{}", "not a helper's start at all")
        out = io.StringIO()
        hand.hook(io.StringIO("garbage"), out, console="codex")
        self.assertEqual(out.getvalue().strip(), "{}", "any error lets it start")

    def test_a_codex_start_the_pool_sends_elsewhere_is_refused_with_the_command_that_runs_it_there(self):
        self.goes = dict(self.AWAY)
        said, started = self.hook(self.payload())
        out = json.loads(said)["hookSpecificOutput"]
        self.assertEqual(out["permissionDecision"], "deny")
        why = out["permissionDecisionReason"]
        self.assertIn("this routine helper on Claude Code this time (claude-opus-5-5 at high", why)
        self.assertIn("can't read its brief", why)
        self.assertIn("colony hand --start routine --description r12_export <<'BRIEF'", why)
        self.assertIn("word for word, on stdin", why)
        self.assertIn("Add --worktree", why)
        started.assert_not_called()
        self.assertFalse(hand.folder(self.root).exists() and list(hand.folder(self.root).glob("h*.json")),
                         "nothing starts until the agent runs the command")
        said, _ = self.hook(self.payload(agent_type=None, task_name="stepup_retry_export"))
        self.assertIn("colony hand --start step-up", json.loads(said)["hookSpecificOutput"]["permissionDecisionReason"],
                      "without agent_type, the tier at the start of the task name")

    def test_paired_codex_handoff_keeps_the_second_review_and_its_brief_on_retry(self):
        prefix = "r12_export_paired_review_"
        self.home = pick("gpt-6.2-sol", "medium", 52, 0.41)
        self.other = pick("claude-opus-5-5", "high", 52, 3.47)
        with patch.object(usage, "builds_stop", return_value=None):
            self.assertEqual(self.hook(self.payload(task_name=prefix + "1"))[0].strip(), "{}")
            said, launched = self.hook(self.payload(task_name=prefix + "2"))
            self.assertIn(f"colony hand --start routine --description {prefix}2", said)
            self.assertIn("different provider from the first review", said)
            launched.assert_not_called()
            self.assertEqual(self.hook(self.payload(task_name="r13_report_paired_review_2"))[0].strip(), "{}")
            self.assertEqual(self.hook(self.payload(task_name=prefix + "2", agent_type="colony-stepup"))[0].strip(), "{}")
            brief = "Walk through downloading the finished report.\n"
            with patch("subprocess.Popen", MagicMock()) as launch:
                said, started = hand.begin(self.root, "routine", brief, str(self.root),
                                           description=prefix + "2", now=self.now)
            self.assertTrue(started, said)
            launch.assert_called_once()
        [manifest] = hand.folder(self.root).glob("h*.json")
        job = json.loads(manifest.read_text())
        self.assertEqual((job["program"], job["description"], job["prompt"]), ("claude", prefix + "2", brief))

    def test_a_codex_led_project_whose_shell_is_sandboxed_keeps_its_helpers(self):
        # its agent would start the run from its own shell, which can't reach the other program from inside a sandbox
        from colony import turbo
        self.goes = dict(self.AWAY)
        codex = providers.get("codex")
        self.assertEqual([codex.hands_out(p) for p in ("all", "auto", "edits", "ask", "plan")], [True] + [False] * 4)
        self.assertTrue(providers.get("claude").hands_out("ask"), "its hook reads the brief and starts the run itself")
        with patch.object(board, "project_settings", lambda root, *a, **k: ({"permissions": "edits"}, {})):
            self.assertTrue(hand.caught(codex))
            self.assertFalse(hand.caught(codex, self.root))
            said, started = self.hook(self.payload())
            self.assertEqual(said.strip(), "{}", "not refused: it runs on its own program")
            started.assert_not_called()
            [noted] = board.read(self.root, "job-starts.jsonl")
            self.assertEqual((noted["tier"], noted["program"]), ("routine", "codex"))
            self.assertEqual(noted["why"], self.goes["why"])
            self.assertIn("permissions", noted["kept"])
            said, started = hand.begin(self.root, "routine", "Build it.", str(self.root), popen=MagicMock())
            self.assertFalse(started)
            self.assertIn("keeps this routine helper on Codex", said)
            self.assertIn("at this project's permissions", said)
            self.assertFalse(list(hand.folder(self.root).glob("h*.json")) if hand.folder(self.root).exists() else [])
            self.assertFalse(turbo.builds_here(self.root, "claude", self.now), "no week is counted on through it")
            self.assertIn("can't move a Codex project's helpers at this project's permissions",
                          pool.placing(self.root, self.now))

    def test_hand_start_runs_the_brief_from_stdin_on_the_picked_program_and_nothing_where_kept_home(self):
        from colony import cli
        brief = "Build the CSV export.\n\nKeep the header row.\n"

        def start(*flags):
            out, err = io.StringIO(), io.StringIO()
            with patch("sys.stdin", io.StringIO(brief)), patch("sys.stdout", out), patch("sys.stderr", err), \
                    patch("subprocess.Popen", MagicMock()) as started:
                code = cli.main(["hand", "--start", *flags])
            return code, out.getvalue() + err.getvalue(), started
        code, said, started = start("routine")
        self.assertEqual(code, 1)
        self.assertIn("keeps this routine helper on Codex", said)
        self.assertIn("started nothing", said)
        started.assert_not_called()
        self.goes = dict(self.AWAY, zones={"codex": 2, "claude": 0}, passed={})
        code, said, started = start("colony-routine", "--description", "r12 export")
        self.assertEqual(code, 0, said)
        [path] = hand.folder(self.root).glob("h*.json")
        job = json.loads(path.read_text())
        self.assertEqual({k: job[k] for k in ("why", "zones", "passed")},
                         {k: self.goes[k] for k in ("why", "zones", "passed")})
        self.assertEqual((job["program"], job["model"], job["effort"], job["tier"]), ("claude", "claude-opus-5-5", "high", "routine"))
        self.assertEqual(job["prompt"], brief, "word for word")
        self.assertEqual((job["description"], job["cwd"]), ("r12 export", os.getcwd()))
        self.assertIn(f"Colony ran this routine helper on Claude Code (claude-opus-5-5 at high", said)
        self.assertIn(f"as job {job['id']}", said)
        self.assertIn("comes to you as a note", said)
        self.assertIn(f"colony hand --stop {job['id']}", said)
        self.assertEqual(started.call_args.args[0][-1], job["id"], "its run started, detached")
        self.assertEqual(start("chores-ish")[0], 1, "no such tier")
        # A previous safety refusal must not redirect the next unrelated start on the same tier.
        path.write_text(json.dumps(dict(job, refused=True, state="failed", ended=board.now())))
        code, said, started = start("routine", "--description", "catalog titles")
        self.assertEqual(code, 0, said)
        self.assertIn("on Claude Code", said)
        started.assert_called_once()

    def test_blind_review_uses_the_scratch_folder_and_only_the_brief_even_on_the_leads_program(self):
        from colony import cli
        seat = Path(self.tmp.name) / "seat"
        seat.mkdir()
        (self.root / "AGENTS.md").write_text("Read project history first.")
        brief = "Check the calculations below.\n"
        for choice, flags in [(self.HOME, []), (self.AWAY, []),
                              (self.HOME, ["--program", "codex", "--why", "Specific request"])]:
            self.goes = dict(choice)
            out = io.StringIO()
            with patch("os.getcwd", return_value=str(seat)), patch("sys.stdin", io.StringIO(brief)), \
                    patch("sys.stdout", out), patch("sys.stderr", out), patch("subprocess.Popen") as launcher, \
                    patch.object(selection, "helper", return_value=self.HOME), patch("colony.worknotes.for_start") as notes:
                code = cli.main(["hand", "--start", "routine", "--blind", "--description", "r7_check", *flags])
                self.assertEqual(code, 0, out.getvalue())
                launcher.assert_called_once()
                notes.assert_not_called()
                ident = launcher.call_args.args[0][-1]
            job = json.loads((hand.folder(self.root) / f"{ident}.json").read_text())
            self.assertEqual((job["program"], job["model"], job["effort"]), tuple(choice[k] for k in ("program", "model", "effort")))
            self.assertEqual((job["description"], job["prompt"], job["cwd"]), ("r7_check", brief, str(seat)))
            self.assertFalse(hand._kept(self.root))
            runner = MagicMock()
            runner.return_value.returncode = 0
            def answer(cmd, **kw):
                (hand.folder(self.root) / f"{ident}.out.md").write_text("Checked.")
                return runner.return_value
            runner.side_effect = answer
            done = hand.run(self.root, ident, popen=runner)
            self.assertEqual(done["state"], "done")
            self.assertEqual(runner.call_args.kwargs["cwd"], str(seat))
            cmd = runner.call_args.args[0]
            self.assertIn("colony context --hook wait", " ".join(cmd))
            if "-C" in cmd:
                self.assertEqual(cmd[cmd.index("-C") + 1], str(seat))
            sent = runner.return_value.stdin.write.call_args.args[0]
            self.assertTrue(sent.endswith(brief))
            self.assertIn(providers.CHILD_CLEANUP, sent)
            for leak in ("AGENTS.md", "CLAUDE.md", "r7_check", "worknotes", str(self.root)):
                self.assertNotIn(leak, sent)

    def test_blind_review_cannot_fall_back_to_a_project_helper(self):
        seat = Path(self.tmp.name) / "seat"
        seat.mkdir()
        launch = MagicMock()
        def check(cwd, **kw):
            said, started = hand.begin(self.root, "routine", "Review.", str(cwd), blind=True, popen=launch, **kw)
            self.assertFalse(started)
            self.assertNotIn("by its name", said)
            launch.assert_not_called()
            return said
        self.assertIn("scratch", check(self.root))
        self.assertIn("worktree", check(seat, worktree=True))
        with patch.object(board, "project_settings", return_value=({"permissions": "edits"}, {})):
            self.assertIn("permissions", check(seat))
        with patch.object(usage, "builds_stop", return_value="usage stop"):
            self.assertEqual(check(seat), "usage stop")
        for name in ("AGENTS.md", "AGENTS.override.md", "CLAUDE.md", "CLAUDE.local.md"):
            path = seat.parent / name
            path.write_text("Read project history first.")
            self.assertIn("scratch", check(seat))
            path.unlink()

    def test_blind_review_rechecks_the_folder_when_the_runner_starts(self):
        seat = Path(self.tmp.name) / "seat"
        seat.mkdir()
        launcher = MagicMock()
        said, started = hand.begin(self.root, "routine", "Review.", str(seat), blind=True, popen=launcher)
        self.assertTrue(started, said)
        ident = launcher.call_args.args[0][-1]
        (seat / "AGENTS.md").write_text("Read earlier findings.")
        runner = MagicMock()
        done = hand.run(self.root, ident, popen=runner)
        runner.assert_not_called()
        self.assertEqual(done["state"], "failed")
        self.assertIn("scratch", done["error"])
        self.assertNotIn("by its name", board.notes(self.root)[-1]["text"])

    def test_naming_a_program_cannot_bypass_a_usage_stop_or_an_expired_exception(self):
        from colony import nest
        nest._save({"Suite": {"members": [str(self.root)]}})
        board.project_settings(self.root, {"week_pause": "claude=1"})
        until = self.now + 120
        pool.prefer_nest("Suite", "claude", until, self.now, all_tiers=True, replace=[self.root], why="trial")
        def start(now):
            return hand.begin(self.root, "routine", "Read the change.", str(self.root), now=now,
                              program="claude", asked="Use this program.", popen=MagicMock())
        with patch.object(usage, "week_limits", return_value={"claude": 1}):
            with patch.object(usage, "builds_stop", return_value="stop"):
                self.assertEqual(start(self.now), ("stop", False))
            reason, ok = start(until)
            self.assertFalse(ok)
            self.assertIn("week limit", reason)

    def test_a_helper_goes_to_the_program_the_person_named(self):
        """Dec 9, a project's report: the person asked for one Codex and one Claude helper on a design, and no start
        could name a program. --program names it, with their ask; their own program keeps the next start by name."""
        from colony import cli, selection

        def start(*flags, brief="Study the design.\n"):
            out = io.StringIO()
            with patch("sys.stdin", io.StringIO(brief)), patch("sys.stdout", out), patch("sys.stderr", out), \
                    patch("subprocess.Popen", MagicMock()) as started, \
                    patch.object(selection, "auto", lambda key, tier: {"model": "claude-fable-5-2", "effort": "max"}):
                code = cli.main(["hand", "--start", "step-up", *flags])
            return code, out.getvalue(), started
        code, said, started = start("--program", "claude")
        self.assertEqual(code, 1)
        self.assertIn("say their ask with --why", said)
        started.assert_not_called()
        code, said, started = start("--program", "claude", "--why", "the person asked for one helper on each program")
        self.assertEqual(code, 0, said)
        [path] = hand.folder(self.root).glob("h*.json")
        job = json.loads(path.read_text())
        self.assertEqual((job["program"], job["model"]), ("claude", "claude-fable-5-2"), "where the pool kept it home")
        self.assertIn("the person asked for Claude Code", said)
        self.assertEqual(start("--program", "elsewhere", "--why", "x")[0], 1, "no such program")
        self.goes = dict(self.AWAY)                                   # the pool would send it away
        code, said, _ = start("--program", "codex", "--why", "the person asked for one on Codex", brief="")
        self.assertEqual(code, 0, said)
        self.assertIn("start it by its name", said)
        with patch("colony.console.loaded_helper", return_value={"model": "m", "effort": "high"}), \
                patch.object(selection, "helper", return_value={"model": "m", "effort": "max"}):
            out, started = self.hook(self.payload(agent_type="colony-stepup", task_name="stepup_design"))
        self.assertEqual(out.strip(), "{}", "the next start by name runs here")
        started.assert_not_called()
        self.assertNotIn("step-up", hand._kept(self.root), "used once")
        record = board.read(self.root, "job-starts.jsonl")[-1]
        self.assertEqual(record["kept"], "explicit program override")
        self.assertEqual(record["pick"]["effort"], "max")

    def test_a_second_reservation_cannot_overwrite_the_next_native_start(self):
        from colony import cli
        self.goes = dict(self.AWAY)

        def reserve(task, tier="routine"):
            out = io.StringIO()
            with patch("sys.stdout", out), patch("sys.stderr", out):
                code = cli.main(["hand", "--start", tier, "--program", "codex", "--description", task, "--why", task])
            return code, out.getvalue()

        self.assertEqual(reserve("first")[0], 0)
        original = hand._kept(self.root)["routine"]
        for task in ("second", "third"):
            code, said = reserve(task, "colony-routine")
            self.assertEqual(code, 1)
            self.assertIn("already reserved", said)
            self.assertIn("colony-routine", said)
            self.assertEqual(hand._kept(self.root)["routine"], original)
        self.assertEqual(reserve("independent", "chores")[0], 0)
        for task in ("first", "second", "third"):
            if task != "first":
                self.assertEqual(reserve(task)[0], 0)
            out, started = self.hook(self.payload(task_name=task))
            self.assertEqual(out.strip(), "{}")
            started.assert_not_called()
        self.assertIn("chores", hand._kept(self.root))
        out, _ = self.hook(self.payload(task_name="ordinary"))
        self.assertEqual(json.loads(out)["hookSpecificOutput"]["permissionDecision"], "deny")

    def test_an_unused_reservation_expires_before_the_next_one(self):
        def reserve(reason, now):
            return hand.begin(self.root, "routine", "", str(self.root), program="codex", asked=reason, now=now)[1]
        self.assertTrue(reserve("first", self.now))
        self.assertFalse(reserve("too soon", self.now + hand.KEPT_FOR - 1))
        self.assertTrue(reserve("next", self.now + hand.KEPT_FOR))
        self.assertEqual(hand._kept(self.root)["routine"]["why"], "next")

    def test_a_need_only_one_program_meets_settles_the_program_before_pace_and_price(self):
        from colony import bench
        claude, codex = providers.PROVIDERS["claude"], providers.PROVIDERS["codex"]
        needs = {"maps": ("draw maps", "tried, 2026-12-24")}
        with patch.object(claude, "can", needs), patch.object(codex, "can", {}), \
                patch.object(providers, "usable", return_value=True), \
                patch.object(hand, "start", return_value={"id": "h1", "program": "claude"}) as start, \
                patch.object(hand, "told", return_value="started"):
            self.assertEqual(hand.begin(self.root, "routine", "Draw one.", str(self.root), needs="maps", now=self.now),
                             ("started", True))
            choice = start.call_args[0][2]
            self.assertEqual((choice["program"], choice["why"]), ("claude", "only Claude Code can draw maps"))
            said, ok = hand.begin(self.root, "routine", "Draw one.", str(self.root), needs="songs", now=self.now)
            self.assertFalse(ok); self.assertIn("one of maps", said)
            self.assertIn("Claude Code can do what Codex can't here: draw maps (`maps`)", bench.plan_text(self.root))
            self.assertIn("draw maps (`maps`)", bench.plan_text(self.root, "the file"), "also where the start is cut for size")
        with patch.object(claude, "can", needs), patch.object(codex, "can", {}), patch.object(providers, "usable", return_value=False):
            self.assertNotIn("draw maps", bench.plan_text(self.root), "a program not set up here is never offered")
        with patch.object(claude, "can", {}), patch.object(codex, "can", needs), patch.object(hand, "start") as start:
            said, ok = hand.begin(self.root, "routine", "Draw one.", str(self.root), needs="maps", now=self.now)
            self.assertFalse(ok); start.assert_not_called()
            self.assertIn("do it in this session", said)
            self.assertNotIn("draw maps", bench.plan_text(self.root), "nothing to say to the program that can")

    def test_an_explicit_home_override_is_used_even_when_the_pool_already_picks_home(self):
        _, ok = hand.begin(self.root, "routine", "", str(self.root), program="codex", asked="Keep one on Codex.")
        self.assertTrue(ok)
        out, _ = self.hook(self.payload())
        self.assertEqual(out.strip(), "{}")
        self.goes = dict(self.AWAY)
        out, _ = self.hook(self.payload())
        self.assertEqual(json.loads(out)["hookSpecificOutput"]["permissionDecision"], "deny")

    def test_handed_helpers_get_only_the_shell_check_on_start_and_resume(self):
        for name in ("claude", "codex"):
            p = providers.get(name)
            args = ("model", "high", "/w", "/out", "all")
            with patch.object(board, "registry", return_value={"settings": {"trust": True}}):
                for cmd in (p.hand_command(*args), p.hand_resume_command(*args, "session")):
                    flags = " ".join(cmd)
                    self.assertIn(f"colony context --hook wait --console {name}", flags)
                    self.assertNotIn("colony notes", flags)
                    self.assertNotIn("colony hand", flags)
                    self.assertNotIn("--dangerously-bypass-hook-trust", cmd)
                    if name == "codex":
                        self.assertIn("trusted_hash", flags)
            if name == "codex":
                with patch.object(board, "registry", return_value={"settings": {"trust": False}}):
                    self.assertNotIn("trusted_hash", " ".join(p.hand_command(*args)))

    def test_a_run_handed_to_claude_carries_the_pair_and_the_projects_permissions_and_reports(self):
        claude = providers.get("claude")
        for perms, mode in (("all", "bypassPermissions"), ("ask", "acceptEdits"), ("edits", "acceptEdits"),
                            ("plan", "plan"), ("auto", "auto")):
            cmd = claude.hand_command("claude-opus-5-5", "high", "/w", "/o.md", perms)
            self.assertEqual(cmd[cmd.index("--permission-mode") + 1], mode, perms)
        self.assertEqual(cmd[:2], ["claude", "-p"])
        self.assertEqual(cmd[cmd.index("--model") + 1], "claude-opus-5-5")
        self.assertEqual(cmd[cmd.index("--effort") + 1], "high")
        self.assertEqual(cmd[cmd.index("--setting-sources") + 1], "user", "none of colony's console hooks")
        self.assertNotIn("--effort", claude.hand_command("m", None, "/w", "/o.md", "all"))
        again = claude.hand_resume_command("claude-opus-5-5", "high", "/w", "/o.md", "all", "abc")
        self.assertEqual(again[again.index("--resume") + 1], "abc")

        job = hand.start(self.root, "routine", self.AWAY, {"prompt": "Build it.", "description": "Build"},
                         str(self.root), popen=MagicMock())
        seen, session = {}, "0b5c7d1e-1111-4222-8333-944455556666"

        def run(cmd, stdin, stdout, stderr, text, cwd, env):
            seen.update(cmd=cmd, cwd=cwd, env=env)
            stdout.write(json.dumps({"type": "system", "subtype": "init", "session_id": session}) + "\n"
                         + json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": "x" * 900}]}})
                         + "\n" + json.dumps({"type": "result", "is_error": False, "result": "Built it; tests pass.",
                                              "session_id": session}) + "\n")
            stdout.flush()
            proc = MagicMock(returncode=0)
            proc.stdin.write = lambda brief: seen.setdefault("brief", brief)
            return proc
        off = [{"serverUrl": "https://gmailmcp.googleapis.com/mcp/v1"}]
        with patch.object(board, "project_settings", lambda root: ({"permissions": "edits"}, {})), \
                patch.object(connections, "denied", return_value=off):
            done = hand.run(self.root, job["id"], popen=run)
        self.assertEqual(done["state"], "done")
        self.assertEqual(seen["cmd"][seen["cmd"].index("--permission-mode") + 1], "acceptEdits")
        self.assertEqual(json.loads(seen["cmd"][seen["cmd"].index("--settings") + 1])["deniedMcpServers"], off,
                         "what its project has off is off for it too")
        self.assertEqual(seen["cwd"], str(self.root))
        self.assertTrue(seen["brief"].endswith("Build it."))
        self.assertIn("AGENTS.md", seen["brief"], "the project's instructions, named for its own program")
        self.assertEqual(claude.hand_session((hand.folder(self.root) / f"{job['id']}.progress.log").read_text()), session)
        note = board.notes(self.root)[-1]["text"]
        self.assertIn("which colony ran on Claude Code (claude-opus-5-5)", note)
        self.assertIn("Built it; tests pass.", note)
        long = "\n".join(l for l in hand.tail(hand.folder(self.root) / f"{job['id']}.progress.log").splitlines())
        self.assertTrue(all(len(l) < 420 for l in long.splitlines()), "a stopped run's last lines are cut short")


class LedgerTest(unittest.TestCase):
    def test_a_week_without_a_reset_time_keeps_its_last_capacity_estimate(self):
        with tempfile.TemporaryDirectory() as home, patch.dict(os.environ, COLONY_BOARD_HOME=home), \
                patch.object(pool, "week", return_value=(44, None)), patch.object(tokens, "dollars") as spent:
            self.assertIsNone(pool.holds("codex"))
            board.save_json(pool._path(), {"codex": {"dollars": 680.0}})
            self.assertEqual(pool.holds("codex"), 680.0)
            spent.assert_not_called()

    def test_spending_in_the_cut_hour_does_not_inflate_the_new_week_capacity(self):
        now = time.time()
        hour = int(now) // 3600 * 3600
        cut_hour = hour - 2 * 3600
        cut = cut_hour + 41 * 60
        resets = hour + 3 * 86400
        model = "claude-cut-test"
        with tempfile.TemporaryDirectory() as home, patch.dict(os.environ, COLONY_BOARD_HOME=home), \
                patch.object(selection.bench, "token_price", return_value=(1, 1)), \
                patch.object(pool, "week", lambda key: (30, resets) if key == "claude" else (None, None)), \
                patch.dict(tokens._PRICES, clear=True):
            state = {"files": {}, "hours": {}, "v": 3, "looked": now}
            tokens._add_model(state, cut_hour, "claude", model, 100_000_000, 0, 0, 0)
            tokens._add_model(state, cut_hour + 3600, "claude", model, 20_000_000, 0, 0, 0)
            tokens._save(state)
            (usage.folder() / "weeks.jsonl").write_text("".join(
                json.dumps(dict(p="claude", at=at, used=used, resets_at=resets)) + "\n"
                for at, used in ((cut - 60, 59), (cut, 10), (now, 30))
            ))
            self.assertEqual(pool.began("claude", now), (cut, 10))
            self.assertEqual(pool.holds("claude", now), 100.0)
            [fit] = pool.refit(now=now)
            self.assertEqual(fit[2:4], (100.0, 100.0))

    def test_a_programs_spend_is_priced_by_model(self):
        with tempfile.TemporaryDirectory() as home, patch.dict(os.environ, COLONY_BOARD_HOME=home), \
                patch.object(selection.bench, "token_price", lambda m: {"claude-opus-5-5": (4, 20), "gpt-6.2-sol": (1, 8)}.get(m)):
            hour = int(time.time()) // 3600 * 3600
            state = {"files": {}, "hours": {}, "v": 3}
            tokens._add_model(state, hour, "claude", "claude-opus-5-5", 1_000_000, 10_000_000, 1_000_000, 100_000)
            tokens._add_model(state, hour, "codex", "gpt-6.2-sol", 1_000_000, 0, 0, 1_000_000)
            tokens._save(state)
            # Opus 5.5's cache reads at a twentieth of input, every Claude write at the one-hour rate (twice input)
            self.assertAlmostEqual(tokens.dollars("claude", hour - 10), 4 + 2 + 8 + 2)
            self.assertAlmostEqual(tokens.dollars("codex", hour - 10), 1 + 8)
            self.assertEqual(tokens.dollars("claude", hour - 10, model="fable"), 0)

    def test_cache_reads_are_priced_by_model_and_writes_at_the_one_hour_rate(self):
        # R203: before, every read cost a tenth of input and Claude's writes 1.25 times it (the five-minute rate)
        prices = {"claude-fable-5-2": (8, 40), "claude-opus-5-5": (4, 20), "claude-haiku-5-5": (0.1, 0.5),
                  "gpt-6.2-sol": (1, 8)}
        reads, write = (0, 1_000_000, 0, 0), (0, 0, 1_000_000, 0)
        with patch.object(selection.bench, "token_price", prices.get), \
                patch.object(selection.bench, "cache_read", lambda m: None):         # none listed: the written tables
            tokens._PRICES.clear()
            self.assertAlmostEqual(tokens.price("claude", "claude-fable-5-2", reads), 8 * 0.1 / 4, msg="a quarter of before")
            self.assertAlmostEqual(tokens.price("claude", "claude-opus-5-5", reads), 4 * 0.1 / 2, msg="half of before")
            self.assertAlmostEqual(tokens.price("claude", "claude-haiku-5-5", reads), 0.1 * 0.1, msg="another model: as before")
            self.assertAlmostEqual(tokens.price("claude", "claude-opus-5-5", write), 4 * 2)
            self.assertAlmostEqual(tokens.price("codex", "gpt-6.2-sol", (1_000_000, 1_000_000, 1_000_000, 1_000_000)),
                                   1 + 0.1 + 1 + 8, msg="another program's model prices as before")
        tokens._PRICES.clear()

    def test_a_new_models_cache_reads_are_priced_as_the_source_lists_them(self):
        # Dec 25: Opus 5.6 and GPT-6.3 were in no table of names, and every read of theirs counted double
        entry = lambda slug, name, hit: dict(slug=slug, name=name, pricing=dict(
            price_1m_input_tokens=8, price_1m_output_tokens=40, price_1m_cache_hit_tokens=hit))
        listed = [entry("gpt-9-astra-high", "GPT-9 Astra (high)", 0.4), entry("claude-opus-9-high", "Claude Opus 9 (high)", 0.2),
                  entry("claude-opus-5-6-high", "Claude Opus 5.6 (high)", None)]
        reads = (0, 1_000_000, 0, 0)
        with patch.object(selection.bench, "snapshot", lambda: (listed, "2026-12-25")), patch.dict(tokens._PRICES, clear=True):
            self.assertAlmostEqual(tokens.price("codex", "gpt-9-astra", reads), 0.4)
            self.assertAlmostEqual(tokens.price("claude", "claude-opus-9", reads), 0.2)
            self.assertAlmostEqual(tokens.price("claude", "claude-opus-5-6", reads), 0.4, msg="none listed: the program's own table")
            self.assertEqual(providers.get("codex").cache_rates("gpt-unheard-of"), (0.1, 1.0), "neither: a tenth of the input")

    def test_figures_kept_in_the_old_prices_are_fitted_again_from_the_ledger_once(self):
        prices = {"claude-opus-5-5": (4, 20), "claude-fable-5-2": (8, 40)}
        now = time.time()
        hour = int(now) // 3600 * 3600
        resets = hour + 3 * 86400                                    # the week began four days ago
        with tempfile.TemporaryDirectory() as home, patch.dict(os.environ, COLONY_BOARD_HOME=home), \
                patch.object(selection.bench, "token_price", prices.get), \
                patch.object(pool, "week", lambda key: (50, resets) if key == "claude" else (None, None)):
            tokens._PRICES.clear()
            state = {"files": {}, "hours": {}, "v": 3}
            tokens._add_model(state, hour - 2 * 86400, "claude", "claude-opus-5-5", 0, 10_000_000, 1_000_000, 0)
            tokens._add_model(state, hour - 86400, "claude", "claude-fable-5-2", 0, 10_000_000, 0, 0)
            tokens._save(state)
            usage.folder().mkdir(parents=True, exist_ok=True)
            pool._path().write_text(json.dumps({"claude": {"dollars": 999.0, "at": now, "used": 50}}))
            (usage.folder() / "weeks.jsonl").write_text(
                json.dumps({"p": "claude", "at": now - 3600, "used": 49, "resets_at": resets}) + "\n"
                + json.dumps({"p": "claude", "at": now - 15 * 86400, "used": 99, "resets_at": resets - 14 * 86400}) + "\n")
            (usage.folder() / "own-weeks.json").write_text(json.dumps({"claude": {
                "fable": {"first": now - 30 * 86400, "last": now - 3600, "dollars": 500.0},
                "opus": {"first": now - 30 * 86400, "last": now - 15 * 86400, "dollars": 700.0}}}))
            spent = 10 * 4 * 0.05 + 4 * 2 + 10 * 8 * 0.025          # $2 of Opus reads, $8 of its writes, $2 of Fable's
            rows = {r[1]: r for r in pool.refit()}
            self.assertEqual(rows["what claude's week holds"][2:4], (999.0, round(spent * 100 / 50, 2)))
            self.assertEqual(rows["what claude's fable week held"][2:4], (500.0, 2.0))
            self.assertEqual(rows["what claude's opus week held"][2:4], (700.0, None), "its counts are gone: left")
            self.assertIn("no longer holds", rows["what claude's opus week held"][4])
            self.assertEqual(json.loads(pool._path().read_text())["claude"]["dollars"], 999.0, "a dry run writes nothing")
            pool.refit(write=True)
            self.assertEqual(json.loads(pool._path().read_text())["claude"]["dollars"], round(spent * 100 / 50, 2))
            self.assertEqual(usage.own_weeks()["claude"]["fable"]["dollars"], 2.0)
            self.assertEqual(usage.own_weeks()["claude"]["opus"]["dollars"], 700.0)
            again = pool.refit(write=True)
            self.assertTrue(all(r[2] == r[3] for r in again if r[3] is not None), "a second run changes nothing")
        tokens._PRICES.clear()

    @patch.dict(os.environ, COLONY_BOARD_HOME="/nonexistent-colony-test-home")
    def test_claude_consoles_get_the_helper_hook_beside_the_shell_one(self):
        entries = providers.hook_entries(providers.get("claude"))["PreToolUse"]
        self.assertEqual({e["matcher"] for e in entries}, {"Bash", "Agent|Task", "SendMessage"})
        self.assertEqual(providers.get("codex").hand_command("m", "low", "/w", "/o", "plan")[:2], ["codex", "exec"])


if __name__ == "__main__":
    unittest.main()
