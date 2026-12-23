"""Each project's own trends, put to its agent once and gently (R365). Made-up projects and logs only."""
import argparse
import io
import json
import os
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from colony import board, cli, mail, monitor, short, trends, warning_signs

HOUR = 3600
D = date(2026, 3, 20)           # the last complete day in these tests, unless one says otherwise


def at(day, hour=12, minute=0):
    """A local time on a day: the rule counts local days."""
    return datetime(day.year, day.month, day.day, hour, minute).timestamp()


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.home = self.base / "home"
        env = patch.dict(os.environ, {"COLONY_BOARD_HOME": str(self.home)})
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("COLONY_CORES_DIR", None)
        self.cores = self.home / "cores"
        self.cores.mkdir(parents=True)
        self.root, self.other = self.project("garden"), self.project("orchard")
        self.projects(self.root, self.other)
        self.running = True
        self.patch(short, "spending", lambda root: self.running)
        self.patch(trends, "_looked", None)

    def patch(self, *a):
        p = patch.object(*a)
        p.start()
        self.addCleanup(p.stop)

    def project(self, name):
        root = self.base / name
        (root / ".board").mkdir(parents=True)
        return root

    def projects(self, *roots):
        board.save_registry(dict(roots=[], projects=[str(r) for r in roots], settings={"messaging": False}))

    def write(self, name, rows):
        with open(self.cores / name, "a") as f:
            f.writelines((r if isinstance(r, str) else json.dumps(r)) + "\n" for r in rows)

    def runs(self, day, n, project="garden", waited=0.0):
        """n runs on a day, that waited this many hours between them."""
        self.write("runs.jsonl", [dict(at=at(day), cpus=1, waited=waited * HOUR / n, project=project)] * n)

    def days(self, *counts, last=D, **kw):
        """Runs a day, ending with the last day."""
        for i, n in enumerate(reversed(counts)):
            if n:
                self.runs(last - timedelta(days=i), n, **kw)

    def began(self, day):
        """The log begins on a day, with another project's run."""
        self.runs(day, 1, project="orchard")

    def ends(self, day=D, project="garden"):
        return trends.daily(trends.read_logs(), project, day)

    def tick(self, day=D, hour=9):
        """A look on the morning after a day."""
        return trends.tick(at(day + timedelta(days=1), hour))

    def told(self, root=None):
        return [n for n in board.notes(root or self.root) if n.get("kind") == "trend"]

    def reading(self, root=None, over=("friction",), **rates):
        p = {"rates": rates, "concerns": [{"kind": k, "text": "", "signals": []} for k in over]}
        path = self.home / "warnings" / "report.json"
        path.parent.mkdir(exist_ok=True)
        path.write_text(json.dumps({"made": "", "projects": {str(root or self.root): p}}))
        warning_signs._kept.clear()


class DailyTest(Base):
    def test_two_days_mean_against_the_median_of_the_seven_before(self):
        self.began(D - timedelta(days=20))
        self.days(900, 10, 100, 100, 100, 100, 900, 10, 200, 400)    # the first lies outside the seven
        self.assertEqual(self.ends()["runs"], (300, 100, True), "three times is enough")

    def test_under_three_times_or_not_over_the_floor_is_left_alone(self):
        self.began(D - timedelta(days=20))
        self.days(100, 100, 100, 100, 100, 100, 100, 299, 299)
        self.assertEqual(self.ends()["runs"], (299, 100, False))
        self.days(*[10] * 7, 200, 200, project="orchard")
        self.assertEqual(self.ends(project="orchard")["runs"], (200, 10, False), "at the floor is not over it")
        self.days(0, 1, project="orchard")
        self.assertTrue(self.ends(project="orchard")["runs"][2])

    def test_hours_waited_and_run_have_floors_of_their_own(self):
        self.began(D - timedelta(days=20))
        self.write("ran.jsonl", [dict(at=at(D - timedelta(days=20)), ran=1, project="orchard")])
        for i in range(9):
            hours = 21 if i < 2 else 7
            self.runs(D - timedelta(days=i), 2, waited=hours)
            self.write("ran.jsonl", [dict(at=at(D - timedelta(days=i)), ran=hours * HOUR, project="garden")])
        got = self.ends()
        self.assertEqual([(round(got[n][0]), round(got[n][1]), got[n][2]) for n in ("runs", "waited", "ran")],
                         [(2, 2, False), (21, 7, True), (21, 7, True)])

    def test_the_wait_counts_a_projects_own_queue_too(self):
        self.began(D - timedelta(days=20))
        self.days(*[1] * 7, 0, 0)
        self.write("runs.jsonl", [dict(at=at(D), waited=2 * HOUR, before=40 * HOUR, project="garden")])
        self.assertEqual(self.ends()["waited"], (21, 0, True))

    def test_a_project_taking_work_up_again_has_no_usual_to_leave(self):
        self.began(D - timedelta(days=20))
        self.days(5, 5, 5, 0, 0, 0, 0, 0, 544)
        self.assertEqual(self.ends()["runs"], (272, 0, False), "at work on three of the seven days")
        self.days(1, 0, 0, 0, 0, 0)
        self.assertEqual(self.ends()["runs"], (272, 1, True), "on four")

    def test_a_day_is_the_local_one_from_midnight_to_midnight(self):
        self.began(D - timedelta(days=20))
        row = lambda t: dict(at=t, waited=0, project="garden")
        self.write("runs.jsonl", [row(at(D - timedelta(days=1), 0)), row(at(D, 23, 59)),
                                  row(at(D - timedelta(days=1), 0) - 1), row(at(D + timedelta(days=1), 0))])
        self.assertEqual(self.ends()["runs"][0], 1, "two of the four fall in the two days")

    def test_today_is_not_read_until_it_is_complete(self):
        self.began(D - timedelta(days=20))
        self.days(*[1] * 9)
        self.runs(D + timedelta(days=1), 900)
        self.assertEqual(self.tick(hour=23), [])
        self.assertEqual([r["type"] for r in self.tick(D + timedelta(days=1), hour=0)], ["told"])

    def test_five_of_the_seven_days_must_lie_after_the_log_began(self):
        self.began(D - timedelta(days=7))           # its own first day is part of a day: five whole ones follow it
        self.days(1, 1, 1, 1, 400, 400)
        self.assertEqual(self.ends()["runs"], (400, 1, True), "days without a run count as none")
        self.assertNotIn("runs", self.ends(D - timedelta(days=1)))
        self.assertNotIn("ran", self.ends(), "a log that isn't there says nothing")

    def test_bad_lines_and_lines_without_a_project_are_passed_over(self):
        self.write("runs.jsonl", ["{half a li", "[]", "7", "", '{"at": "noon", "waited": 0, "project": "garden"}',
                                  '{"at": 1e99, "waited": 0, "project": "garden"}', dict(at=at(D), waited=None, project="garden"),
                                  dict(at=at(D - timedelta(days=30)), waited=0), dict(at=at(D), waited=0, project=["x"])])
        with open(self.cores / "runs.jsonl", "ab") as f:
            f.write(b"\xff\xfe\n")
        self.assertEqual(self.ends(), {}, "none of these begins the log")
        self.began(D - timedelta(days=20))
        self.days(400, 400)
        self.assertEqual(self.ends()["runs"][:2], (400, 0))

    def test_no_logs_and_no_reading_is_quiet(self):
        self.cores.rmdir()
        self.assertEqual(self.tick(), [])


class TellingTest(Base):
    def setUp(self):
        super().setUp()
        self.began(D - timedelta(days=30))

    def test_one_low_note_names_the_figures_and_how_to_answer(self):
        self.days(*[100] * 7, 400, 500)
        [row] = self.tick()
        [n] = self.told()
        self.assertTrue(n["low"] and n["quiet"], "it wakes no one")
        self.assertEqual((n["author"], n["id"]), ("colony", row["id"]))
        for said in ("450 a day on average over Mar 19 and Mar 20", "the usual before that was 100 a day",
                     "different way of working", "output, its quality or its efficiency",
                     '"the number is right for this work" is a full answer', f'`colony noted {n["id"]} "'):
            self.assertIn(said, n["text"])
        self.assertNotIn("garden", n["text"])
        self.assertEqual(self.told(self.other), [])
        self.assertEqual(self.tick(hour=10), [], "said once")
        self.assertEqual(len(self.told()), 1)

    def test_several_share_a_note_largest_first(self):
        self.days(*[100] * 7, 400, 400)                                          # 4 times
        self.write("runs.jsonl", [dict(at=at(D), waited=100 * HOUR, project="garden")])      # from none
        self.reading(friction=[0.9, 0.1], cost=[2e6, 1.5e6])                     # 9 times; the cost is no concern
        [row] = self.tick()
        self.assertEqual([x["number"] for x in row["numbers"]], ["waited", "friction", "runs"])
        [n] = self.told()
        self.assertIn("before that there were usually none", n["text"])
        self.assertIn("Repairs and corrections: 0.90 for each item started or finished", n["text"])
        self.assertNotIn("Tokens", n["text"])

    def test_the_slow_numbers_come_from_the_saved_reading_never_rebuilt(self):
        self.reading(over=("cost",), cost=[9.04e6, 3e6])
        with patch.object(warning_signs, "build", side_effect=AssertionError):
            self.tick()
        self.assertIn("Tokens for each finished item: 9.0M over the last four weeks; the usual before that was 3.0M",
                      self.told()[0]["text"])

    def test_a_reading_saved_before_it_held_the_numbers_is_left_alone(self):
        self.reading()
        self.assertEqual(self.tick(), [])

    def test_one_note_in_seven_days_and_what_waits_is_kept_as_held_back(self):
        self.days(*[100] * 7, 400, 400)
        self.tick()
        self.reading(friction=[0.9, 0.1])
        [row] = self.tick(D + timedelta(days=1))
        self.assertEqual((row["type"], row["why"]), ("held", "a note went in the last seven days"))
        self.assertEqual([x["number"] for x in row["numbers"]], ["friction"])
        self.assertEqual(self.tick(D + timedelta(days=2)), [], "kept once while it stands")
        self.assertEqual([r["type"] for r in self.tick(D + timedelta(days=7), hour=8)], ["later"], "an hour short of a week")
        said = [r for r in self.tick(D + timedelta(days=7), hour=9) if r["type"] == "told"]
        self.assertEqual([x["number"] for x in said[0]["numbers"]], ["friction"])
        self.assertEqual(len(self.told()), 2)

    def test_told_again_only_at_half_as_high_again(self):
        self.reading(friction=[1.0, 0.2])
        self.tick()
        week = D + timedelta(days=8)
        self.reading(friction=[1.49, 0.2])
        self.assertFalse([r for r in self.tick(week) if r["type"] != "later"])
        self.reading(friction=[1.5, 0.2])
        self.assertEqual([r["type"] for r in self.tick(week, hour=11)], ["told"])
        self.reading(friction=[2.0, 0.2])
        self.assertFalse([r for r in self.tick(week + timedelta(days=8)) if r["type"] in ("told", "held")],
                         "measured from the last time it was told")

    def test_told_afresh_after_seven_days_under_and_not_after_six(self):
        for under, again in ((6, 1), (7, 2)):
            with self.subTest(under=under):
                root = self.project(f"meadow{under}")
                self.projects(root)
                trends.state_path().unlink(missing_ok=True)
                self.reading(root, friction=[1.0, 0.2])
                self.tick()
                self.reading(root, over=(), friction=[0.2, 0.2])
                for i in range(1, under + 1):
                    self.tick(D + timedelta(days=i))
                    self.tick(D + timedelta(days=i), hour=15)         # a second look in a day is no second day
                self.reading(root, friction=[1.0, 0.2])
                self.tick(D + timedelta(days=under + 1))
                self.assertEqual(len(self.told(root)), again)

    def test_a_crossing_starts_the_seven_days_again(self):
        self.reading(friction=[1.0, 0.2])
        self.tick()
        for i in range(1, 12):
            self.reading(over=("friction",) if i == 5 else (), friction=[1.0, 0.2])
            self.tick(D + timedelta(days=i))
        self.reading(friction=[1.0, 0.2])
        self.tick(D + timedelta(days=12))
        self.assertEqual(len(self.told()), 1)

    def test_days_the_board_was_down_are_read_from_the_logs(self):
        self.days(*[100] * 7, 400, 400)
        self.tick()
        self.days(*[100] * 9, 400, 400, last=D + timedelta(days=11))
        got = self.tick(D + timedelta(days=11))
        self.assertEqual([r["type"] for r in got if r["type"] in ("told", "held")], ["told"])

    def test_paused_archived_or_not_running_is_held_back_and_told_once_it_runs(self):
        self.days(*[100] * 7, 400, 400)
        self.running = False
        [row] = self.tick()
        self.assertEqual((row["type"], row["why"]), ("held", "no running agent"))
        self.running = True
        with patch.object(board, "paused", return_value={"at": ""}):
            self.assertEqual(self.tick(hour=10), [], "held back already")
        self.assertEqual([r["type"] for r in self.tick(hour=11)], ["told"])

    def test_paused_and_archived_say_so(self):
        self.days(*[100] * 7, 400, 400)
        with patch.object(board, "paused", return_value={"at": ""}):
            self.assertEqual(self.tick()[0]["why"], "paused")
        trends.state_path().unlink()
        self.projects(self.other)
        board._archived(self.root, {"at": "", "why": ""})
        self.assertEqual(self.tick()[0]["why"], "archived")
        self.assertEqual(self.told(), [])

    def test_a_folder_name_two_projects_share_says_nothing(self):
        twin = self.project("elsewhere/garden")
        self.days(*[100] * 7, 400, 400)
        self.projects(self.root, twin)
        self.assertEqual(self.tick(), [])
        self.projects(self.root)
        board._archived(twin, {"at": "", "why": ""})
        self.assertEqual([r["project"] for r in self.tick(hour=10)], [str(self.root)], "an archived one starts no runs")

    def test_one_projects_trouble_never_stops_the_rest(self):
        for name in ("garden", "orchard"):
            self.days(*[100] * 7, 400, 400, project=name)
        real = board.add_note

        def add(root, *a, **kw):
            if root == self.root:
                raise OSError("no room")
            return real(root, *a, **kw)
        with patch.object(board, "add_note", add):
            self.assertEqual([r["project"] for r in self.tick()], [str(self.other)])
        self.assertEqual([r["project"] for r in self.tick(hour=10)], [str(self.root)], "tried again at the next look")


class RecordTest(Base):
    def setUp(self):
        super().setUp()
        self.began(D - timedelta(days=30))
        self.days(*[100] * 7, 400, 400)
        [self.row] = self.tick()

    def test_the_answer_and_the_same_number_7_and_14_days_later_are_kept_once(self):
        board.append(self.root, "notes.jsonl", {"type": "addressed", "of": self.row["id"], "at": board.now(),
                                                "text": "ran only the tests touched"})
        [said] = self.tick(hour=10)
        self.assertEqual((said["type"], said["of"], said["text"]), ("answer", self.row["id"], "ran only the tests touched"))
        self.days(60, 80, last=D + timedelta(days=7))
        self.assertEqual(self.tick(D + timedelta(days=6)), [])
        [later] = self.tick(D + timedelta(days=9))
        self.assertEqual((later["days"], later["numbers"]), (7, {"runs": 70}), "that day's, though read later")
        self.assertEqual(self.tick(D + timedelta(days=9), hour=10), [])
        [later] = self.tick(D + timedelta(days=14))
        self.assertEqual((later["days"], later["numbers"]), (14, {"runs": 0}))
        out = trends.text(at(D + timedelta(days=14)))
        for line in ("1 suggested, 0 held back", "Commands run through `colony run`: 400 a day, usual 100 a day",
                     "answered: ran only the tests touched", "7 days later: Commands run through `colony run`: 70 a day",
                     "14 days later: Commands run through `colony run`: 0 a day"):
            self.assertIn(line, out)
        self.assertIn("0 suggested", trends.text(at(D + timedelta(days=16))), "nothing heard of it since")

    def test_a_number_that_cannot_be_read_later_says_so(self):
        (self.cores / "runs.jsonl").unlink()
        [later] = self.tick(D + timedelta(days=7))
        self.assertEqual(later["numbers"], {"runs": None})
        self.assertIn("no reading", trends.text(0))

    def test_friction_prints_it_only_in_colonys_own_full_list(self):
        self.reading(friction=[0.9, 0.1])
        self.tick(D + timedelta(days=1))
        self.tick(D + timedelta(days=7))
        for own in (self.root, self.other):
            said = io.StringIO()
            with (patch.object(board, "root_of", return_value=self.root), redirect_stdout(said),
                  patch.object(board, "colony_project", return_value=own),
                  patch.object(warning_signs, "friction", return_value=[]),
                  patch.object(mail, "open_ideas", return_value=[])):
                cli.cmd_friction(argparse.Namespace(since="2026-03-01"))
            self.assertEqual("Trends watched since" in said.getvalue(), own == self.root)
            if own == self.root:
                self.assertIn("not answered yet", said.getvalue())
                self.assertIn("[held back: a note went in the last seven days; told 03-27, n", said.getvalue())


class WatcherTest(Base):
    def test_it_looks_at_most_once_an_hour_and_never_in_the_suite(self):
        with patch.object(trends, "tick", return_value=[]) as look:
            trends.check(1000)
            look.assert_not_called()
            with patch.dict(os.environ):
                os.environ.pop("COLONY_TEST_FORBIDS")
                for t in (1000, 1000 + HOUR - 1, 1000 + HOUR):
                    trends.check(t)
            self.assertEqual([c.args[0] for c in look.call_args_list], [1000, 1000 + HOUR])

    def test_the_watcher_calls_it_and_is_never_stopped_by_it(self):
        self.projects()
        with (patch.object(trends, "check", side_effect=RuntimeError("no")) as look,
              patch.object(warning_signs, "check"), patch.object(board, "working_now") as after):
            monitor.Watcher().events()
        look.assert_called_once()
        after.assert_called_once()

    def test_a_reading_keeps_the_numbers_whether_or_not_they_are_a_concern(self):
        now = time.time()
        this = date.fromisoformat(warning_signs.week(now))
        weeks = {(this - timedelta(weeks=i)).isoformat(): {"written": 1, "started": 1, "finished": 1} for i in range(12)}
        cost = {w: {"weighted": 1000} for w in weeks}
        rates = {}
        self.assertEqual(warning_signs.concerns({"weeks": weeks, "signals": []}, {}, cost, now, rates), [])
        self.assertEqual(rates, {"friction": [0, 0], "cost": [1000, 1000]})


if __name__ == "__main__":
    unittest.main()
