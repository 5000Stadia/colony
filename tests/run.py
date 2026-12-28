#!/usr/bin/env python3
"""Colony's whole test suite, run in several processes at once so it finishes in a few minutes.

    python3 tests/run.py            # every tests/test_*.py, in parallel
    python3 tests/run.py -j 4       # four workers (default: from the machine's cores and free memory)
    python3 tests/run.py tests.test_lead tests.test_vision   # only these modules
    python3 tests/run.py --browser  # only the tests that need Chrome and Playwright, which the plain run skips

It runs the same tests as `python3 -m unittest tests.test_board ...`: each module, or each chunk of a long module
(contiguous runs of its tests, split where its measured time would otherwise set the wall time), runs in its own
process, longest first. Every test already keeps its state to itself (a temporary board home, tmux sessions named
from that home or the process id, ports bound to 0), so processes do not meet. One line per part, the failures'
output in full, then what was skipped, and exit status 0 only if every part passed. Successful test times are cached
separately for each browser and native Codex configuration to balance the next run.

--browser needs bubblewrap, and says where Playwright (its node package) and Chrome are from COLONY_TEST_PLAYWRIGHT and
COLONY_TEST_CHROME, or "playwright" and "chrome" in ~/.config/colony/browser-tests.json: two folders, mounted in /opt
for the run alone. The Console's own test also wants a folder with the terminal's three pinned files (xterm.js, xterm.css,
addon-fit.js): COLONY_TEST_XTERM, or "xterm" there; without it that test is skipped, and counted as such.
"""
import argparse
import ast
import fcntl
import json
import math
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MARK = "@@colony-run@@ "
GUESS = 0.7            # seconds per test when a test has no recorded time
MAX_PART = 120.0
BROWSER_GUESS = 20.0
NATIVE_GUESS = 30.0
CACHE = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "colony"


def modules():
    return sorted(f"tests.{p.stem}" for p in (ROOT / "tests").glob("test_*.py"))


def ids(module):
    """The test ids of a module, in the order unittest runs them."""
    out = []

    def walk(suite):
        for t in suite:
            if isinstance(t, unittest.TestSuite):
                walk(t)
            else:
                out.append(t.id())
    walk(unittest.defaultTestLoader.loadTestsFromName(module))
    return out


def workers():
    """One per free core (cores the machine isn't already busy with: the live board, its consoles, helpers' test runs
    and the voice share it, and a suite crowding them starved its own timed tests), but no more than free memory allows
    (about 600 MB each: a test process and what it starts); at least three."""
    cores = os.cpu_count() or 2
    try:
        cores = max(3, cores - round(os.getloadavg()[0]))
    except OSError:
        pass
    try:
        avail = next(int(line.split()[1]) for line in open("/proc/meminfo") if line.startswith("MemAvailable:")) // 1024
    except (OSError, StopIteration, ValueError):
        avail = 4096
    return max(1, min(cores, avail // 600, 12))


def git_config():
    """The shared git settings of the repository this checkout belongs to, or None outside one."""
    try:
        common = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "--path-format=absolute", "--git-common-dir"],
                                capture_output=True, text=True, timeout=10).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None
    path = Path(common) / "config" if common else None
    return path if path and path.exists() else None


def browser_tests(module):
    """Find browser-gated cases even when the gate is open and unittest leaves no marker on the method."""
    path = ROOT.joinpath(*module.split(".")).with_suffix(".py")
    try:
        source = ast.parse(path.read_bytes())
    except (OSError, SyntaxError):
        return set()
    return {
        f"{module}.{cls.name}.{case.name}"
        for cls in source.body if isinstance(cls, ast.ClassDef)
        for case in cls.body if isinstance(case, ast.FunctionDef)
        if any(isinstance(node, ast.Constant) and node.value == "COLONY_BROWSER_TEST"
               for decorator in case.decorator_list for node in ast.walk(decorator))
    }


def _browser_told():
    try:
        told = json.loads((Path.home() / ".config/colony/browser-tests.json").read_text())
    except (OSError, ValueError):
        told = {}
    return told if isinstance(told, dict) else {}


def browser_places():
    """The Playwright package and Chrome folders this machine names for the browser tests, or what is missing."""
    told = _browser_told()
    playwright = Path(os.environ.get("COLONY_TEST_PLAYWRIGHT") or told.get("playwright") or "/nowhere")
    chrome = Path(os.environ.get("COLONY_TEST_CHROME") or told.get("chrome") or "/nowhere")
    if not shutil.which("bwrap"):
        return None, "bubblewrap (bwrap) is not installed"
    if not (playwright / "package.json").is_file():
        return None, f"no Playwright package at {playwright}"
    if not (chrome / "chrome").is_file():
        return None, f"no Chrome at {chrome}"
    return (playwright.resolve(), chrome.resolve()), None


def in_browser_mounts(places, cmd):
    """The command with Playwright and Chrome where the tests look for them, and everything else read-only but /tmp and the
    temporary folder in use (a console's own is outside /tmp)."""
    playwright, chrome = places
    CACHE.mkdir(parents=True, exist_ok=True)
    kept = os.environ.get("COLONY_TEST_ARTIFACTS") or tempfile.mkdtemp(prefix="colony-browser-tests-")
    xterm = os.environ.get("COLONY_TEST_XTERM") or _browser_told().get("xterm")
    return ["bwrap", "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc", "--bind", "/tmp", "/tmp",
            "--bind", tempfile.gettempdir(), tempfile.gettempdir(), "--bind", kept, kept, "--bind", str(CACHE), str(CACHE), "--tmpfs", "/opt",
            "--ro-bind", str(playwright.parent), "/opt/node_modules",          # with the packages it needs beside it
            "--symlink", f"/opt/node_modules/{playwright.name}", "/opt/colony-test-playwright",
            "--ro-bind", str(chrome), "/opt/colony-test-chrome",
            "--setenv", "COLONY_BROWSER_TEST", "1", "--setenv", "COLONY_TEST_ARTIFACTS", kept,
            *(["--setenv", "COLONY_TEST_XTERM", str(xterm)] if xterm else []), *cmd]


def left_out(skipped, browsers):
    """The closing line's word on tests that did not run: a pass that skipped the browser tests has not checked them."""
    if not skipped:
        return ""
    waiting = len(set(skipped) & browsers)
    return (f", {len(skipped)} skipped" +
            (f" ({waiting} need a browser: python3 tests/run.py --browser)" if waiting else ""))


def plan(mods, times, jobs, browser=False, native=False, only=False):
    """Parts to run: each module whole, or split into contiguous chunks when it is long next to the rest.
    `only`: just the browser tests, and any module that fails to import, to say why."""
    tests = {m: ids(m) for m in mods}
    browsers = set().union(*(browser_tests(m) for m in mods)) if browser else set()
    if only:
        tests = {m: [t for t in ts if t in browsers or not t.startswith(m + ".")] for m, ts in tests.items()}

    def cost(test):
        if test in times:
            return times[test]
        if test in browsers:
            return BROWSER_GUESS
        if native and test.startswith("tests.test_codex_remote.NativeRemoteTest."):
            return NATIVE_GUESS
        return GUESS

    total = sum(cost(t) for ts in tests.values() for t in ts)
    target = min(MAX_PART, max(total / jobs / 1.5, 15.0))
    parts = []
    for m, ts in tests.items():
        if not ts:
            continue
        span = sum(cost(t) for t in ts)
        k = max(1, min(len(ts), math.ceil(span / target)))
        broken = any(not t.startswith(m + ".") for t in ts)          # one that fails to import runs whole, to say why
        if k == 1 or broken:
            parts.append((m, ts if only and not broken else [m], span))
            continue
        share, chunks, chunk, acc = min(target, span / k), [], [], 0.0
        for t in ts:                     # a chunk closes before the test that would take it past its share
            if chunk and acc + cost(t) > share:
                chunks.append((chunk, acc))
                chunk, acc = [], 0.0
            chunk.append(t)
            acc += cost(t)
        chunks.append((chunk, acc))
        parts += [(f"{m} [{i}/{len(chunks)}]", c, a) for i, (c, a) in enumerate(chunks, 1)]
    return sorted(parts, key=lambda p: -p[2])


def event(**fields):
    # Tests may print to stdout without ending the line.
    print("\n" + MARK + json.dumps(fields), flush=True)


def worker(names):
    """Inside one process: run these tests, report the outcome and each test's time on a marked line."""
    sys.path.insert(0, str(ROOT))
    suite = unittest.defaultTestLoader.loadTestsFromNames(names)

    class Timed(unittest.TextTestResult):
        def startTest(self, test):
            self._began = time.monotonic()
            self._passed = False
            event(start=test.id())
            super().startTest(test)

        def addSuccess(self, test):
            super().addSuccess(test)
            self._passed = True

        def stopTest(self, test):
            super().stopTest(test)
            elapsed = round(time.monotonic() - self._began, 3) if self._passed else None
            event(finish=test.id(), time=elapsed)

    result = unittest.TextTestRunner(stream=sys.stderr, verbosity=1, resultclass=Timed).run(suite)
    event(run=result.testsRun, ok=result.wasSuccessful(), failures=len(result.failures),
          errors=len(result.errors), skipped=[t.id() for t, _ in result.skipped], unexpected=len(result.unexpectedSuccesses))
    return 0 if result.wasSuccessful() else 1


def launch(part, limit):
    """One part in its own process (and process group, so a part that hangs past `limit` is ended with all it started)."""
    label, names, _ = part
    began = time.monotonic()
    proc = subprocess.Popen([sys.executable, str(Path(__file__).resolve()), "--worker", *names], cwd=ROOT,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, start_new_session=True)
    try:
        out, err = proc.communicate(timeout=limit)
    except subprocess.TimeoutExpired:
        os.killpg(proc.pid, signal.SIGKILL)
        out, err = proc.communicate()
        err += f"\n[tests/run.py] ended after {limit}s: this part did not finish"
    p = subprocess.CompletedProcess(proc.args, proc.returncode, out, err)
    wall = time.monotonic() - began
    report, active, times, finished = None, None, {}, 0
    for line in p.stdout.splitlines():
        if not line.startswith(MARK):
            continue
        try:
            entry = json.loads(line[len(MARK):])
        except ValueError:                    # a kill can interrupt a write
            continue
        if "start" in entry:
            active = entry["start"]
        elif "finish" in entry:
            active = None
            finished += 1
            if entry["time"] is not None:
                times[entry["finish"]] = entry["time"]
        elif "run" in entry:
            report = entry
    return label, p, report, wall, active, times, finished


def read_times(path):
    try:
        times = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    return times if isinstance(times, dict) else {}


def save_times(path, seen):
    if not seen:
        return
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.with_suffix(".lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            fresh = path.with_suffix(".tmp")
            fresh.write_text(json.dumps({**read_times(path), **seen}, sort_keys=True))
            fresh.replace(path)
    except OSError:
        pass


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("modules", nargs="*", help="test modules (default: every tests/test_*.py)")
    ap.add_argument("-j", "--jobs", type=int, default=int(os.environ.get("COLONY_TEST_JOBS") or 0) or None,
                    help="worker processes (default: from cores and free memory; or COLONY_TEST_JOBS)")
    ap.add_argument("--timeout", type=int, default=480, help="seconds before a part is ended as failed (default 480)")
    ap.add_argument("--browser", action="store_true", help="only the tests that need Chrome and Playwright")
    ap.add_argument("--short", action="store_true", help="a merge waits on it: ahead of long runs in the pool of cores")
    ap.add_argument("--worker", nargs="+", help=argparse.SUPPRESS)
    args = ap.parse_args(argv)
    if args.worker:
        return worker(args.worker)
    sys.path.insert(0, str(ROOT))
    os.chdir(ROOT)
    wants_mounts = args.browser and not os.environ.get("COLONY_BROWSER_TEST")
    if wants_mounts:
        places, missing = browser_places()
        if missing:
            print(f"The browser tests did not run: {missing} (see the top of tests/run.py)")
            return 2
    jobs = args.jobs or workers()
    if not os.environ.get("COLONY_CPUS"):
        # through the machine's pool of cores (R239), as every project's runs go: run outside it, a suite here (and each
        # helper's) took cores a release run had waited its turn for (flowSmith's report, Dec 10)
        from colony import cores
        try:                                 # as many as are free now, so it starts at once where it can
            jobs = args.jobs or max(2, min(jobs, cores.total() - cores.RESERVE - len(cores.held())))
        except OSError:
            pass
        os.execv(sys.executable, [sys.executable, "-c", "import sys; from colony import cores; sys.exit(cores.main(sys.argv[1:]))",
                                  "--cpus", str(jobs), *(["--short"] if args.short else []),
                                  "--label", f"colony {'browser tests' if args.browser else 'suite'} ({ROOT.name})", "--",
                                  sys.executable, str(Path(__file__).resolve()), "-j", str(jobs),
                                  "--timeout", str(args.timeout), *(["--browser"] if args.browser else []), *args.modules])
    if wants_mounts:
        cmd = in_browser_mounts(places, [sys.executable, str(Path(__file__).resolve()), "-j", str(jobs),
                                         "--timeout", str(args.timeout), "--browser", *args.modules])
        os.execvp(cmd[0], cmd)
    # Nothing of the console it was started from reaches a test: an inherited $TMUX sent console tests to the person's
    # own tmux server (R259's notes), and COLONY_PROJECT points the CLI at a real project. Their tmux servers run in a
    # folder of this run's own.
    for name in ("TMUX", "TMUX_PANE", "COLONY_PROJECT", "COLONY_CONSOLE", "COLONY_HAND"):
        os.environ.pop(name, None)
    if not os.environ.get("TMUX_TMPDIR"):
        os.environ["TMUX_TMPDIR"] = tempfile.mkdtemp(prefix="colony-suite-tmux-")
    # one named but missing sent tmux to the outer server, and process-tree tests lost their fixtures (R259's notes)
    os.makedirs(os.environ["TMUX_TMPDIR"], exist_ok=True)
    # Use the native suite's own version gate, including versions admitted on this machine.
    unittest.defaultTestLoader.loadTestsFromName("tests.test_codex_remote.NativeRemoteTest")
    native_tests = sys.modules.get("tests.test_codex_remote")
    native_case = getattr(native_tests, "NativeRemoteTest", None)
    browser = bool(os.environ.get("COLONY_BROWSER_TEST"))
    native = native_case is not None and not getattr(native_case, "__unittest_skip__", False)
    path = CACHE / f"test-times-browser-{int(browser)}-native-{int(native)}.json"
    mods = args.modules or modules()
    parts = plan(mods, read_times(path), jobs, browser=browser, native=native, only=args.browser)
    if not parts:
        print("No tests to run")
        return 2
    jobs = min(jobs, len(parts)) or 1
    print(f"{len(parts)} parts on {jobs} workers", flush=True)
    began, failed, ran, seen, skipped = time.monotonic(), [], 0, {}, []
    # This checkout's git settings, which no test may touch: on Dec 10 one wrote core.bare and its fixture's name into
    # colony's own, and git stopped working in it. A change is named with the parts that had finished by then.
    config = git_config()
    before, done = (config.read_bytes() if config else None), []
    with ThreadPoolExecutor(max_workers=jobs) as pool:
        for fut in as_completed([pool.submit(launch, p, args.timeout) for p in parts]):
            label, p, report, wall, active, times, finished = fut.result()
            seen.update(times)
            done.append(label)
            if config and before is not None and config.read_bytes() != before:
                print(f"BAD {config} changed during the run, by the time {', '.join(done)} had finished: "
                      "a test reached this checkout's repository", flush=True)
                failed.append((f"git settings ({config})", subprocess.CompletedProcess([], 1, "", "")))
                before = None
            if report:
                ran += report["run"]
                skipped += report["skipped"]
                bad = report["failures"] + report["errors"] + report["unexpected"]
                ok = report["ok"] and p.returncode == 0
                status = "OK" if ok else f"FAILED ({report['failures']} failures, {report['errors']} errors)"
                skip = f", {len(report['skipped'])} skipped" if report["skipped"] else ""
                print(f"{'ok ' if ok else 'BAD'} {label:<34} {report['run']:4d} tests{skip} {wall:7.1f}s  {status}", flush=True)
            else:
                ok, bad = False, 1
                ran += finished
                where = f", running {active}" if active else ""
                print(f"BAD {label:<34} {finished:4d} tests {wall:7.1f}s  "
                      f"FAILED (exit {p.returncode}, no report{where})", flush=True)
            if not ok or bad:
                failed.append((label, p))
    for label, p in failed:
        print(f"\n{'=' * 70}\nFAILED: {label} (exit {p.returncode})\n{'=' * 70}")
        print(p.stderr.rstrip())
        out = "\n".join(line for line in p.stdout.splitlines() if not line.startswith(MARK)).strip()
        if out:
            print(f"--- stdout ---\n{out}")
    save_times(path, seen)
    wall = time.monotonic() - began
    print(f"\nRan {ran} tests in {wall:.1f}s on {jobs} workers: " + ("OK" if not failed else f"FAILED ({len(failed)} parts)")
          + left_out(skipped, set() if browser else set().union(*(browser_tests(m) for m in mods))))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
