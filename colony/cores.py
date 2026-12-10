"""One pool of the machine's cores for every project's test runs (R239).

`colony run [--cpus N] [--short] -- CMD...` takes N cores, then becomes CMD. A separate process holds the lock
files until CMD exits, however it exits. There is no persistent service.

Long runs leave RESERVE cores to short ones (a check that holds up a merge). Short runs that need more than
the reserve take turns with long runs. Long runs keep the cores they gather while waiting for the rest. A short
run takes all its cores at once or none, so the two kinds never each hold part of what the other waits for.
A run inside a run (COLONY_CPUS already set) has its parent's cores and
goes straight on. Where the pool can't be reached, the command runs anyway: the pool must never stop a test.
"""
import argparse
import fcntl
import json
import os
import subprocess
import sys
import time
from pathlib import Path

RESERVE = 2          # cores long runs leave to short ones
POLL = 2.0           # seconds between looks while waiting


def folder():
    """The pool's folder: one per machine user, beside the board's home."""
    from . import board
    return Path(os.environ.get("COLONY_CORES_DIR") or board.home() / "cores")


def total():
    return os.cpu_count() or 1


def pool(short, cores=None):
    """The cores a run of this kind may take, in the order it tries them: short runs the reserve first."""
    cores = cores or total()
    reserve = min(RESERVE, cores - 1)
    return list(range(cores)) if short else list(range(reserve, cores))


def _try(where, i):
    f = open(where / f"core{i}", "a+")
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return f
    except BlockingIOError:
        f.close()
        return None


def take(n, short=False, where=None, cores=None, label="", patience=None, say=None):
    """Hold n cores of the pool (clamped to what a run of this kind may have): the open files that hold them, once
    held, or None if patience (seconds) runs out first. say(text) hears once that the run is waiting."""
    where = Path(where or folder())
    where.mkdir(parents=True, exist_ok=True)
    cores = cores or total()
    order = pool(short, cores)
    n = max(1, min(n, len(order)))
    # Dec 10, 2026: a three-core check could miss every gap between 14-core suites.
    # Give it a turn with the suites, leaving checks that fit the reserve their own turn.
    reserve = min(RESERVE, cores - 1)
    fits_reserve = short and n <= reserve
    turn = open(where / ("short.turn" if fits_reserve else "long.turn"), "a+")
    start = time.monotonic()
    held = {}
    try:
        fcntl.flock(turn, fcntl.LOCK_EX)
        told = False
        while True:
            for i in order:
                if len(held) >= n:
                    break
                if i not in held:
                    f = _try(where, i)
                    if f:
                        held[i] = f
            if len(held) >= n:
                break
            # Dec 10, 2026: a check wider than the shared cores can also wait on the reserve.
            # Let suites gather cores while even a completely free shared pool couldn't start this check.
            needs_reserve = short and n > cores - reserve + sum(i < reserve for i in held)
            if short:                                    # all at once or none
                for f in held.values():
                    f.close()
                held = {}
            if patience is not None and time.monotonic() - start >= patience:
                for f in held.values():
                    f.close()
                return None
            if say and not told:
                say(f"waiting for {n} {'core' if n == 1 else 'cores'} of the machine's pool: other runs hold "
                    f"{len(busy(where, order, held))} of the {len(order)} a {'short' if short else 'long'} run may use")
                told = True
            if needs_reserve:
                fcntl.flock(turn, fcntl.LOCK_UN)
            time.sleep(POLL)
            if needs_reserve:
                fcntl.flock(turn, fcntl.LOCK_EX)
    finally:
        fcntl.flock(turn, fcntl.LOCK_UN)
        turn.close()
    for f in held.values():
        f.seek(0)
        f.truncate()
        f.write(json.dumps({"pid": os.getpid(), "label": label, "at": time.time()}) + "\n")
        f.flush()
    _log(where, dict(at=round(time.time()), cpus=n, short=short, waited=round(time.monotonic() - start, 1),
                     label=label, project=os.path.basename(os.environ.get("COLONY_PROJECT") or os.getcwd())))
    return list(held.values())


def busy(where, order, mine=()):
    """The cores of order that another run holds."""
    out = []
    for i in order:
        if i in mine:
            continue
        f = _try(Path(where), i)
        if f:
            fcntl.flock(f, fcntl.LOCK_UN)
            f.close()
        else:
            out.append(i)
    return out


def held(where=None, cores=None):
    """[(core, {pid, label, at})] for each core a run holds now."""
    where = Path(where or folder())
    out = []
    try:
        locked = busy(where, range(cores or total()))
    except FileNotFoundError:
        return []  # Dec 10, 2026: status can be asked before the first run creates the pool.
    for i in locked:
        try:
            out.append((i, json.loads((where / f"core{i}").read_text() or "{}")))
        except (OSError, ValueError):
            out.append((i, {}))
    return out


def _log(where, row):
    """Each run's wait, for the reading of whether the pool pays (R239)."""
    try:
        with open(where / "runs.jsonl", "a") as f:
            f.write(json.dumps(row) + "\n")
    except OSError:
        pass


def _watch_command(files):
    # Dec 10, 2026: a failing shell left its background server holding inherited locks.
    # A pidfd follows this process through exec and releases the watcher even on SIGKILL.
    open_pidfd = getattr(os, "pidfd_open", None)
    if open_pidfd is None:
        raise OSError("this system cannot watch the command's lifetime")
    pidfd = open_pidfd(os.getpid())
    watch = """import select
import sys

poll = select.poll()
poll.register(int(sys.argv[1]), select.POLLIN)
poll.poll()
"""
    try:
        return subprocess.Popen(
            [sys.executable, "-I", "-S", "-c", watch, str(pidfd)],
            pass_fds=(pidfd, *(f.fileno() for f in files)), start_new_session=True,
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
    finally:
        os.close(pidfd)


def main(argv):
    ap = argparse.ArgumentParser(prog="colony run", description="Run a command on cores of the machine's shared pool: "
                                 "it waits until they are free, then holds them until it exits (R239).")
    ap.add_argument("--cpus", type=int, default=1, help="cores it uses: its worker count (default 1)")
    ap.add_argument("--short", action="store_true", help="a short check that holds up a merge: it goes ahead of long runs")
    ap.add_argument("--label", default="", help="what it is, for the pool's list (default: the folder and command)")
    ap.add_argument("--status", action="store_true", help="which cores are held now, and by what")
    ap.add_argument("cmd", nargs=argparse.REMAINDER, help="-- then the command")
    a = ap.parse_args(argv)
    cmd = a.cmd[1:] if a.cmd[:1] == ["--"] else a.cmd
    if a.status:
        got = held()
        print(f"{len(got)} of {total()} cores held" + (":" if got else "."))
        for i, who in got:
            print(f"  core {i}: {who.get('label') or '?'} (pid {who.get('pid', '?')})")
        return 0
    if not cmd:
        ap.error("give the command after --")
    say = lambda text: print(f"colony run: {text}", file=sys.stderr, flush=True)
    watcher = None
    if not os.environ.get("COLONY_CPUS"):
        label = a.label or f"{Path.cwd().name}: {' '.join(cmd)[:80]}"
        start = time.monotonic()
        try:
            files = take(a.cpus, short=a.short, label=label, say=say)
            try:
                watcher = _watch_command(files)
            finally:
                for f in files:
                    f.close()
        except OSError as err:
            say(f"the pool can't be reached ({err}); running without it")
            files = []
        waited = time.monotonic() - start
        if waited >= 60:
            say(f"took {len(files)} {'core' if len(files) == 1 else 'cores'} after {waited / 60:.0f} min")
        os.environ["COLONY_CPUS"] = str(len(files) or a.cpus)
    try:
        os.execvp(cmd[0], cmd)
    except OSError as err:
        if watcher is not None:
            watcher.terminate()
            watcher.wait()
        say(f"{cmd[0]}: {err.strerror}")
        return 127
