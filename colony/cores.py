"""One pool of the machine's cores for every project's test runs (R239).

`colony run [--cpus N] [--short] -- CMD...` takes N cores, then becomes CMD. A separate process holds the lock
files until CMD exits, however it exits. There is no persistent service.

Long runs leave RESERVE cores to short ones (a check that holds up a merge). Short runs that need more than
the reserve take turns with long runs. Long runs keep the cores they gather while waiting for the rest. A short
run takes all its cores at once or none, so the two kinds never each hold part of what the other waits for.
Once it has its cores, a run waits while the machine has less than FLOOR of memory free (R278): the pool doesn't
count memory, but a run started on a machine already short is the first the kernel may kill. A run inside a run
(COLONY_CPUS already set) has its parent's cores and goes straight on. Where the pool can't be reached, the command runs anyway: the pool must never stop a test.
"""
import argparse
import fcntl
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

RESERVE = 2          # cores long runs leave to short ones
POLL = 2.0           # seconds between looks while waiting
FLOOR = 4 << 30      # bytes of memory free before a run starts (R278)
MEM_PATIENCE = 15 * 60   # seconds a run waits for memory before it starts anyway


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


def _record(f, info):
    f.seek(0)
    f.truncate()
    f.write(json.dumps(info) + "\n")
    f.flush()


def said(who):
    """How a held core is named: its run's label, and that the run is still gathering cores where it is."""
    label = who.get("label") or (f"PID {who['pid']}" if who.get("pid") else "Unknown run")
    return label + (f" (not started: waiting until it has {who['waiting']})" if who.get("waiting") else "")


def take(n, short=False, where=None, cores=None, label="", patience=None, say=None, before=0):
    """Hold n cores of the pool (clamped to what a run of this kind may have): the open files that hold them, once
    held, or None if patience (seconds) runs out first. say(text) hears once that the run is waiting. before: the seconds
    it had already waited in a queue of its project's own, kept beside the pool's own wait in the log."""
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
    owner = os.environ.get("COLONY_PROJECT")
    info = dict(pid=os.getpid(), label=label, at=time.time())
    if owner:
        info.update(project=os.path.realpath(owner), start=_started(os.getpid()))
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
                        # Dec 27, 2026: a core gathered by a waiting run still named the run that had ended there.
                        if not short:
                            _record(f, dict(info, waiting=n))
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
        _record(f, dict(info, at=time.time()))
    row = dict(at=round(time.time()), cpus=n, short=short, waited=round(time.monotonic() - start, 1),
               label=label, project=os.path.basename(os.environ.get("COLONY_PROJECT") or os.getcwd()))
    _log(where, dict(row, before=round(before, 1)) if before > 0 else row)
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
    """[(core, {pid, label, at, and waiting: the cores it needs, until it has them})] for each core a run holds now."""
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


def _started(pid):
    """Process birth tick, unchanged through exec and reparenting."""
    try:
        fields = Path(f"/proc/{pid}/stat").read_bytes().rsplit(b")", 1)[1].split()
        return int(fields[19]) if fields[0] != b"Z" else None
    except (OSError, ValueError, IndexError):
        return None


def _owners(where):
    """Read existing records without competing for free cores. Several cores can belong to one run.
    A core file survives its lock, so never count a name or a recycled pid alone."""
    owners = {}
    for path in where.glob("core[0-9]*"):
        try:
            with path.open("r") as f:
                row = json.load(f)
                pid, start, project = row["pid"], row["start"], row["project"]
                if row.get("waiting") or not start or not isinstance(pid, int) or pid in owners or start != _started(pid):
                    continue
                try:
                    fcntl.flock(f, fcntl.LOCK_SH | fcntl.LOCK_NB)
                except BlockingIOError:
                    owners[pid] = project
        except (OSError, KeyError, ValueError, TypeError):
            continue
    return owners


_owner_lock = threading.Lock()
_owner_sample = (None, 0, {})


def running(root):
    """Pool commands still running for this exact project even if their launching shell has exited."""
    global _owner_sample
    where = folder()
    with _owner_lock:
        last, at, owners = _owner_sample
        now = time.monotonic()
        if where != last or not 0 <= now - at < 0.5:
            owners = _owners(where)
            _owner_sample = where, now, owners
    return list(owners.values()).count(os.path.realpath(root)) if owners else 0


def free():
    """The machine's available memory in bytes (Linux's MemAvailable), or None where it can't be read."""
    try:
        with open("/proc/meminfo") as fh:
            for line in fh:
                if line.startswith("MemAvailable:"):
                    return int(line.split()[1]) * 1024
    except (OSError, ValueError, IndexError):
        pass
    return None


def headroom():
    """An advisory snapshot, never a reservation. Load also sees work outside the pool."""
    memory = free()
    count = total()
    if memory is None or memory <= FLOOR or os.getloadavg()[0] >= count:
        return ""
    spare = len(set(pool(False, count)) - {i for i, _ in held(cores=count)})
    if not spare:
        return ""
    return f"{spare} unreserved test slot{'s' if spare != 1 else ''} free, {memory >> 30} GiB available"


def holders(top=3):
    """[(name, bytes)]: what holds the most memory now, by project (the COLONY_PROJECT its processes run for) or, for
    processes outside any project, by command."""
    out = {}
    for pid in os.listdir("/proc"):
        if not pid.isdigit():
            continue
        try:
            with open(f"/proc/{pid}/status") as fh:
                rss = next((int(line.split()[1]) * 1024 for line in fh if line.startswith("VmRSS:")), 0)
            if not rss:
                continue
            with open(f"/proc/{pid}/environ", "rb") as fh:
                env = dict(v.split(b"=", 1) for v in fh.read().split(b"\0") if b"=" in v)
            project = env.get(b"COLONY_PROJECT", b"").decode(errors="replace")
            with open(f"/proc/{pid}/comm") as fh:
                name = os.path.basename(project) if project else fh.read().strip()
        except (OSError, ValueError):
            continue
        out[name] = out.get(name, 0) + rss
    return sorted(out.items(), key=lambda x: -x[1])[:top]


def wait_for_memory(say, floor=FLOOR, patience=MEM_PATIENCE, look=free, poll=POLL):
    """Wait while the machine has less than floor bytes free, saying so once with what holds the most; True once there
    is room, False if patience ran out first (the run then starts anyway: the pool must never stop a test)."""
    # Dec 12, 2026: another project's 27 GB probe left 3 GB of 39 free beside a release run.
    # The kernel killed runs for memory, and a test killed that way reads as a failure.
    start, told = time.monotonic(), False
    while True:
        got = look()
        if got is None or got >= floor:
            return True
        if time.monotonic() - start >= patience:
            say(f"memory stayed short for {patience / 60:.0f} min ({got / 2**30:.1f} GB free); starting anyway")
            return False
        if not told:
            big = ", ".join(f"{n} {b / 2**30:.1f} GB" for n, b in holders())
            say(f"waiting for memory: {got / 2**30:.1f} GB free, and a run starts with {floor / 2**30:.0f} GB"
                + (f"; holding the most: {big}" if big else ""))
            told = True
        time.sleep(poll)


def _log(where, row):
    """Each run's wait, for the reading of whether the pool pays (R239)."""
    try:
        with open(where / "runs.jsonl", "a") as f:
            f.write(json.dumps(row) + "\n")
    except OSError:
        pass


def _watch_command(files, row):
    """Hold files until this process, which becomes the command, ends; then write row to ran.jsonl with how long it ran.
    runs.jsonl keeps each run's wait: what a project's runs add up to showed nowhere (Dec 23, 2026)."""
    # Dec 10, 2026: a failing shell left its background server holding inherited locks.
    # A pidfd follows this process through exec and releases the watcher even on SIGKILL.
    open_pidfd = getattr(os, "pidfd_open", None)
    if open_pidfd is None:
        raise OSError("this system cannot watch the command's lifetime")
    pidfd = open_pidfd(os.getpid())
    watch = """import json
import select
import sys
import time

start = time.monotonic()

poll = select.poll()
poll.register(int(sys.argv[1]), select.POLLIN)
poll.poll()
row = dict(json.loads(sys.argv[3]), ran=round(time.monotonic() - start, 1))
with open(sys.argv[2], "a") as f:
    f.write(json.dumps(row) + "\\n")
"""
    try:
        return subprocess.Popen(
            [sys.executable, "-I", "-S", "-c", watch, str(pidfd), str(folder() / "ran.jsonl"), json.dumps(row)],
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
    ap.add_argument("--waited", type=float, default=0, metavar="SECONDS", help="what it already waited in a queue of the "
                    "project's own, for the pool's log")
    ap.add_argument("--status", action="store_true", help="which cores are held now, and by what")
    ap.add_argument("cmd", nargs=argparse.REMAINDER, help="-- then the command")
    a = ap.parse_args(argv)
    cmd = a.cmd[1:] if a.cmd[:1] == ["--"] else a.cmd
    if a.status:
        got = held()
        print(f"{len(got)} of {total()} cores held" + (":" if got else "."))
        for i, who in got:
            print(f"  core {i}: {said(who)} (pid {who.get('pid', '?')})")
        return 0
    if not cmd:
        ap.error("give the command after --")
    say = lambda text: print(f"colony run: {text}", file=sys.stderr, flush=True)
    watcher = None
    if not os.environ.get("COLONY_CPUS"):
        label = a.label or f"{Path.cwd().name}: {' '.join(cmd)[:80]}"
        start = time.monotonic()
        try:
            files = take(a.cpus, short=a.short, label=label, say=say, before=a.waited)
        except OSError as err:
            say(f"the pool can't be reached ({err}); running without it")
            files = []
        wait_for_memory(say)
        if files:
            row = dict(at=round(time.time()), cpus=len(files), short=a.short, label=label,
                       project=os.path.basename(os.environ.get("COLONY_PROJECT") or os.getcwd()))
            try:
                watcher = _watch_command(files, row)
            except OSError as err:
                say(f"the pool can't be reached ({err}); running without it")
            finally:
                for f in files:
                    f.close()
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
