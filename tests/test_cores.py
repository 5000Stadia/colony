"""The machine's shared pool of cores for test runs (R239, colony/cores.py)."""
import fcntl
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from colony import cores

ROOT = Path(__file__).resolve().parent.parent


class Pool(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.where = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)

    def take(self, n, short=False, patience=0.1):
        got = cores.take(n, short=short, where=self.where, cores=6, label=f"t{n}", patience=patience)
        if got:
            self.addCleanup(lambda: [f.close() for f in got])
        return got

    def test_a_long_run_takes_its_cores_and_leaves_the_reserve(self):
        got = self.take(3)
        self.assertEqual(len(got), 3)
        self.assertEqual([i for i, _ in cores.held(self.where, cores=6)], [2, 3, 4])
        self.assertEqual(cores.held(self.where, cores=6)[0][1]["label"], "t3")

    def test_a_long_run_asks_at_most_what_long_runs_may_have(self):
        self.assertEqual(len(self.take(99)), 4)            # six cores, two kept for short runs

    def test_a_second_run_waits_while_the_cores_are_held(self):
        first = self.take(3)
        self.assertIsNone(self.take(2))                    # one long core left, two wanted
        for f in first:
            f.close()
        self.assertEqual(len(self.take(2)), 2)

    def test_a_waiting_long_run_gives_back_what_it_gathered_when_it_gives_up(self):
        self.take(3)
        self.assertIsNone(self.take(2))
        self.assertEqual(len(cores.held(self.where, cores=6)), 3)

    def test_a_short_run_goes_ahead_of_long_runs_on_the_reserve(self):
        self.take(4)
        self.assertIsNone(self.take(1))
        self.assertEqual(len(self.take(2, short=True)), 2)
        self.assertEqual(sorted(i for i, _ in cores.held(self.where, cores=6)), [0, 1, 2, 3, 4, 5])

    def test_a_short_run_takes_all_its_cores_at_once_or_none(self):
        self.take(4)
        self.take(1, short=True)
        self.assertIsNone(self.take(2, short=True))        # one free: it holds nothing while it waits
        self.assertEqual(len(cores.held(self.where, cores=6)), 5)

    def test_a_wide_short_check_gets_a_turn_between_suites_without_blocking_small_checks(self):
        with self.take(4)[0] as first_core, open(self.where / "long.turn", "a+") as next_turn:
            def between_polls(_):
                with self.assertRaises(BlockingIOError):
                    fcntl.flock(next_turn, fcntl.LOCK_EX | fcntl.LOCK_NB)
                small = self.take(2, short=True, patience=0)
                self.assertEqual(len(small), 2)
                for f in small:
                    f.close()
                first_core.close()  # enough for the short check as soon as it polls

            with patch.object(cores.time, "sleep", side_effect=between_polls):
                check = self.take(3, short=True)
            self.assertEqual(len(check), 3)
            fcntl.flock(next_turn, fcntl.LOCK_EX | fcntl.LOCK_NB)  # the next suite may now gather cores

    def test_a_short_check_waiting_for_the_reserve_leaves_shared_cores_to_suites(self):
        small = self.take(2, short=True)
        with open(self.where / "long.turn", "a+") as next_turn:
            def between_polls(_):
                fcntl.flock(next_turn, fcntl.LOCK_EX | fcntl.LOCK_NB)
                fcntl.flock(next_turn, fcntl.LOCK_UN)
                for f in small:
                    f.close()

            with patch.object(cores.time, "sleep", side_effect=between_polls):
                self.assertEqual(len(self.take(5, short=True)), 5)

    def test_waiting_is_said_once(self):
        self.take(4)
        heard = []
        cores.take(1, where=self.where, cores=6, patience=cores.POLL * 1.5, say=heard.append)
        self.assertEqual(len(heard), 1)
        self.assertIn("waiting for 1 core", heard[0])

    def test_each_run_is_logged_with_its_wait(self):
        self.take(2)
        row = (self.where / "runs.jsonl").read_text().splitlines()[-1]
        self.assertIn('"cpus": 2', row)
        self.assertIn('"waited"', row)
        self.assertIn('"project"', row, "whose run it was, for the week's reading of core-hours queued")


class Memory(unittest.TestCase):
    """A run waits to start while the machine is short of memory (R278)."""

    def test_a_run_waits_while_memory_is_short_and_says_what_holds_it_once(self):
        said, readings = [], iter([1 << 30, 2 << 30, 3 << 30, 5 << 30])
        with patch.object(cores, "holders", return_value=[("Probe", 27 << 30)]):
            got = cores.wait_for_memory(said.append, floor=4 << 30, patience=60, look=lambda: next(readings), poll=0)
        self.assertTrue(got)
        self.assertEqual(len(said), 1)
        self.assertIn("1.0 GB free", said[0])
        self.assertIn("Probe 27.0 GB", said[0])

    def test_a_run_with_room_starts_at_once_and_says_nothing(self):
        said = []
        self.assertTrue(cores.wait_for_memory(said.append, floor=4 << 30, look=lambda: 8 << 30, poll=0))
        self.assertEqual(said, [])

    def test_memory_short_too_long_or_unreadable_still_lets_the_run_start(self):
        said = []
        with patch.object(cores, "holders", return_value=[]):
            self.assertFalse(cores.wait_for_memory(said.append, floor=4 << 30, patience=0.05, look=lambda: 1 << 30,
                                                   poll=0.01))
        self.assertIn("starting anyway", said[-1])
        self.assertTrue(cores.wait_for_memory(said.append, look=lambda: None, poll=0))

    def test_holders_names_projects_by_the_project_their_processes_run_for(self):
        p = subprocess.Popen(["sleep", "30"], env=dict(os.environ, COLONY_PROJECT="/x/SomeProject"))
        self.addCleanup(p.wait)
        self.addCleanup(p.kill)
        time.sleep(0.1)
        self.assertIn("SomeProject", dict(cores.holders(top=10_000)))


class Command(unittest.TestCase):
    """colony run itself: it becomes its command, which holds the cores until it exits."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.env = dict(os.environ, COLONY_CORES_DIR=self.tmp.name, COLONY_BOARD_HOME=self.tmp.name,
                        PYTHONPATH=str(ROOT))
        self.env.pop("COLONY_CPUS", None)

    def run_(self, *args, env=None, **kw):
        return subprocess.run([sys.executable, "-m", "colony", "run", *args], env=env or self.env, cwd=self.tmp.name,
                              capture_output=True, text=True, timeout=60, **kw)

    def test_the_exit_status_and_core_count_are_the_commands(self):
        got = self.run_("--cpus", "2", "--", "sh", "-c", "echo $COLONY_CPUS; exit 3")
        self.assertEqual(got.returncode, 3)
        self.assertEqual(got.stdout.strip(), "2")

    def test_a_background_server_cannot_keep_the_commands_cores(self):
        got = self.run_("--", "sh", "-c", "sleep 30 </dev/null >/dev/null 2>&1 & echo $!; exit 3")
        pid = int(got.stdout)
        self.addCleanup(os.kill, pid, signal.SIGKILL)
        self.assertEqual(got.returncode, 3)
        self.assert_cores_are_released()
        os.kill(pid, 0)

    def assert_cores_are_released(self):
        for _ in range(50):
            if not cores.held(self.tmp.name):
                return
            time.sleep(0.02)
        self.assertEqual(cores.held(self.tmp.name), [])

    def test_the_cores_come_back_when_the_command_is_killed(self):
        p = subprocess.Popen([sys.executable, "-m", "colony", "run", "--cpus", "3", "--", "sleep", "30"],
                             env=self.env, cwd=self.tmp.name)
        self.addCleanup(p.kill)
        for _ in range(100):
            if len(cores.held(self.tmp.name)) == 3:
                break
            time.sleep(0.1)
        self.assertEqual(len(cores.held(self.tmp.name)), 3)
        self.assertEqual(cores.held(self.tmp.name)[0][1]["pid"], p.pid)   # the command itself holds them
        p.kill(); p.wait()
        self.assert_cores_are_released()

    def test_a_run_inside_a_run_goes_straight_on(self):
        hold = cores.take(cores.total(), short=True, where=self.tmp.name, patience=1)
        self.addCleanup(lambda: [f.close() for f in hold])
        got = self.run_("--", "true", env=dict(self.env, COLONY_CPUS="2"))
        self.assertEqual(got.returncode, 0)

    def test_without_the_pool_the_command_still_runs(self):
        got = self.run_("--", "echo", "ran", env=dict(self.env, COLONY_CORES_DIR="/proc/no-pool-here"))
        self.assertEqual(got.stdout.strip(), "ran")
        self.assertIn("running without it", got.stderr)

    def test_status_lists_the_cores_held(self):
        hold = cores.take(2, where=self.tmp.name, label="a suite", patience=1)
        self.addCleanup(lambda: [f.close() for f in hold])
        got = self.run_("--status")
        self.assertIn(f"2 of {cores.total()} cores held", got.stdout)
        self.assertIn("a suite", got.stdout)

    def test_status_reports_an_empty_pool_before_the_first_run(self):
        where = Path(self.tmp.name) / "new-pool"
        got = self.run_("--status", env=dict(self.env, COLONY_CORES_DIR=str(where)))
        self.assertEqual(got.returncode, 0, got.stderr)
        self.assertEqual(got.stdout.strip(), f"0 of {cores.total()} cores held.")
        self.assertFalse(where.exists())


if __name__ == "__main__":
    unittest.main()
