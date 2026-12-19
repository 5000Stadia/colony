"""This computer at a glance (R209): CPU, memory and disk, each split by project, colony itself, everything else and
free, read from Linux's own accounts with no model.

Each console runs in a systemd scope of its own (console.contained), so a project's CPU and memory are its scopes'
counters: everything its agent and helpers start counts to it, even what has already ended. The board's own unit is
colony itself. Another unit of this user whose processes work in a project's folder counts to that project (a test
server it started apart from its console); the rest of the machine is everything else. Memory is what a unit holds
that the machine can't take back (anonymous, shared and kernel memory): file cache is free memory put to use, and
counts with free, as the machine's own "available" does. Disk is each project's folder (less any project's folder
inside it), conversations and temporary storage, counted in the background at the lowest priority. Shared temp
entries are assigned only when one project is identified. A temporary file may still be in active use.
"""
import json
import os
import re
import shutil
import stat
import subprocess
import threading
import time
from pathlib import Path

from . import board, console
from .codex_transfer import atomic_json

CG, PROC = Path("/sys/fs/cgroup"), Path("/proc")
COLONY = ("colony", "Colony itself")
SOON = 2.0                   # seconds: a look sooner than this after the last gives the same reading
STALE = 60.0                 # seconds: a last look older than this is not averaged over; two samples are taken
DISK_EVERY = 30 * 60         # how often disk is counted
SHARED_EVERY = 3 * 3600     # deep scans of unchanged shared test folders can take many minutes
_last, _lock = {}, threading.Lock()
_disk_running = threading.Event()


def base():
    """This user's systemd tree (cgroup v2), or None where there is none: then there is no card."""
    b = CG / "user.slice" / f"user-{os.getuid()}.slice" / f"user@{os.getuid()}.service"
    return b if (b / "cgroup.procs").exists() else None


def _read(path):
    try:
        return Path(path).read_text()
    except OSError:
        return ""


def _units(b):
    """Every scope and service under this user's tree: a unit's counters hold everything under it."""
    out = []
    for d, dirs, _ in os.walk(b):
        if d != str(b) and d.endswith((".scope", ".service")):
            out.append(Path(d))
            dirs[:] = []
    return out


def _owner(unit, own, names, folders):
    """Whose a unit is: a console's scope by its session, the board's unit colony's, another by the folder its
    processes work in (the deepest project folder holding it: a project's folder can sit inside another's)."""
    if unit.name == own:
        return COLONY
    named = re.match(re.escape(console.UNIT) + r"(.+)-\d+\.scope$", unit.name)
    if named:
        root = names.get(named.group(1))
        return ("project", root) if root else None
    for pid in _read(unit / "cgroup.procs").split():
        try:
            cwd = os.readlink(PROC / pid / "cwd")
        except OSError:
            continue
        held = [(len(str(f)), r) for f, r in folders if board.path_within(cwd, f)]
        if held:
            return ("project", max(held, key=lambda x: x[0])[1])
    return None


def _held(unit):
    """Memory a unit holds that can't be taken back: anonymous, shared and the kernel's for it."""
    stat = dict(line.split(" ", 1) for line in _read(unit / "memory.stat").splitlines() if " " in line)
    try:
        if "kernel" in stat:
            return int(stat.get("anon", 0)) + int(stat.get("shmem", 0)) + int(stat["kernel"])
        return max(0, int(_read(unit / "memory.current") or 0) - int(stat.get("file", 0)) + int(stat.get("shmem", 0)))
    except ValueError:
        return 0


def _used_usec(unit):
    m = re.search(r"^usage_usec (\d+)", _read(unit / "cpu.stat"), re.M)
    return int(m.group(1)) if m else 0


def _sample(roots):
    """The machine's CPU time so far and each unit's, with memory by owner as it is now."""
    b = base()
    f = [int(x) for x in _read(PROC / "stat").split("\n", 1)[0].split()[1:9]]
    if len(f) < 5:
        return None
    tick = os.sysconf("SC_CLK_TCK")
    info = {k: int(v.split()[0]) * 1024 for k, v in (line.split(":", 1) for line in _read(PROC / "meminfo").splitlines() if ":" in line)}
    own = _read(PROC / "self" / "cgroup").strip().splitlines()
    own = own[-1].rsplit("/", 1)[-1] if own else ""
    names = {console.session_name(r): r for r in roots}
    folders = [(board.workdir(r), r) for r in roots]
    cpu, mem = {}, {}
    for unit in _units(b) if b else ():
        try:
            inode = unit.stat().st_ino
        except FileNotFoundError:
            continue
        who = _owner(unit, own, names, folders)
        cpu[unit, inode] = (who, _used_usec(unit))
        if who:
            mem[who] = mem.get(who, 0) + _held(unit)
    return dict(at=time.time(), total=sum(f) / tick, idle=(f[3] + f[4]) / tick, cpu=cpu, mem=mem,
                ram=info.get("MemTotal", 0), free=info.get("MemAvailable", 0))


def reading(roots, *, totals=False):
    """{cpu, mem, disk}: each {whole, parts [(owner, amount)], rest, free}; owners ("project", root) or colony's.
    CPU in shares of the whole machine, over the time since the last look; memory and disk in bytes. None where this
    system keeps no such accounts, unless totals also allows the host counters alone."""
    if not totals and base() is None:
        return None
    with _lock:
        now, prev = _sample(roots), _last.get("sample")
        if now is None:
            return None
        if prev and now["at"] - prev["at"] < SOON and _last.get("said"):
            return dict(_last["said"], disk=disk(roots))
        if not prev or now["at"] - prev["at"] > STALE:
            time.sleep(0.25)
            prev, now = now, _sample(roots)
            if now is None:
                return None
        span = max(now["total"] - prev["total"], 1e-9)
        busy = max(0.0, 1 - (now["idle"] - prev["idle"]) / span)
        # Dec 10, 2026: an exited scope's old total canceled its replacement's CPU time.
        # Take deltas per cgroup before adding them up. A new cgroup's baseline is zero.
        parts = {}
        for unit, (who, used) in now["cpu"].items():
            if who:
                _, before = prev["cpu"].get(unit, (None, 0))
                parts[who] = parts.get(who, 0) + max(0, used - before)
        cpu = _whole(1.0, [(who, used / (span * 1e6)) for who, used in parts.items()], busy)
        cpu["cores"] = os.cpu_count()
        mem = _whole(now["ram"], list(now["mem"].items()), now["ram"] - now["free"])
        _last.update(sample=now, said=dict(cpu=cpu, mem=mem))
    return dict(cpu=cpu, mem=mem, disk=disk(roots))


def _whole(whole, parts, used):
    """A bar's parts: owners' amounts, biggest first with colony's after the projects, the rest of the used, and free."""
    parts = sorted(((w, v) for w, v in parts if v > 0), key=lambda x: (x[0] == COLONY, -x[1]))
    mine = sum(v for _, v in parts)
    return dict(whole=whole, parts=parts, rest=max(0.0, used - mine), free=max(0.0, whole - max(used, mine)))


# --- disk: counted in the background, kept between restarts
def _saved():
    return board.home() / "computer-disk.json"


def disk(roots):
    """The last disk count, {whole, parts, rest, free, at}, its free and used as they are now; a new count started in
    the background when it is old. Before the first, parts are empty and at is None."""
    try:
        st = os.statvfs(Path.home())
    except OSError:
        return None
    whole = st.f_blocks * st.f_frsize
    used = (st.f_blocks - st.f_bfree) * st.f_frsize
    available = max(0, min(st.f_bfree, st.f_bavail)) * st.f_frsize
    try:
        got = json.loads(_saved().read_text())
    except (OSError, ValueError):
        got = {}
    if time.time() - got.get("at", 0) > DISK_EVERY and not _disk_running.is_set():
        _disk_running.set()
        threading.Thread(target=_count, args=(list(roots),), daemon=True).start()
    rows = {str(r): r for r in roots}
    parts = [(("project", rows[k]), v) for k, v in (got.get("projects") or {}).items() if k in rows]
    parts += [(COLONY, got["colony"])] if got.get("colony") else []
    # An older folder count can exceed the entire disk's live usage after a cleanup.
    # Keep the filesystem totals authoritative until the next scheduled count.
    if sum(v for _, v in parts) > used:
        parts = []
    out = _whole(whole, parts, used)
    if parts and "temporary" in got:
        amounts = got["temporary"]
        out["temporary"] = {who: min(v, amounts.get(str(who[1]), 0)) for who, v in parts if who != COLONY}
        unknown = got.get("unassigned", 0)
        if 0 < unknown <= out["rest"]:
            out["unassigned"] = unknown
            out["rest"] -= unknown
    out["reserved"] = whole - used - available
    out["free"] = available
    out["at"] = got.get("at")
    return out


def _sizes(paths, *, shared=False):
    """{path: bytes on disk}: folders by du at the lowest priority (each in full, a folder inside another too), files
    by their own blocks."""
    out, folders = {}, []
    for p in paths:
        try:
            st = os.stat(p)
        except OSError:
            continue
        if shared or os.path.isdir(p):
            folders.append(str(p))
        else:
            out[str(p)] = st.st_blocks * 512
    if folders and shutil.which("du"):
        low = (["nice", "-n", "19"] if shutil.which("nice") else []) + (["ionice", "-c", "3"] if shutil.which("ionice") else [])
        # Nested project roots each need their full size. Disjoint shared entries can deduplicate hard links.
        cmd = low + ["du", "-s", "-x", "-B1", "-0", "--files0-from=-"]
        if not shared:
            cmd.append("-l")
        said = subprocess.run(cmd, input=os.fsencode("\0".join(folders)), capture_output=True).stdout
        for line in os.fsdecode(said).split("\0"):
            n, _, p = line.partition("\t")
            if n.isdecimal():
                out[p] = int(n)
    return out


def _shared_owners(roots, folder, names):
    """Reuse the sweep's reference rules. A registered worktree links a test run to its repository
    even before the run is old enough for the daily sweep. Never guess from a filename prefix."""
    from . import maintenance, scratch
    notes = {root: maintenance._notes(root) for root in roots}
    owners = {name: set(refs) for name, refs in maintenance._temp_citations(folder, names, notes).items()}

    def claim(path, root):
        if str(path).startswith(folder + "/"):
            name = str(path)[len(folder) + 1:].split("/", 1)[0]
            if name in names:
                owners.setdefault(name, set()).add(root)

    projects = {os.path.realpath(root): root for root in roots}
    for lease in scratch.leases():
        if lease["project"] in projects:
            claim(lease["path"], projects[lease["project"]])
    for root in roots:
        tree = board.workdir(root)
        repo = maintenance._repository(tree) if (tree / ".git").is_file() else os.path.realpath(tree / ".git")
        if not repo:
            continue
        for marker in (Path(repo) / "worktrees").glob("*/gitdir"):
            try:
                linked = Path(marker.read_text().strip())
                if linked.name == ".git" and linked.is_relative_to(folder) and linked.is_file() and not linked.is_symlink():
                    if maintenance._repository(linked.parent) == repo:
                        claim(linked, root)
            except (OSError, ValueError):
                continue
    return {name: str(next(iter(rs))) for name, rs in owners.items() if len(rs) == 1}


def _shared(roots, folders, device):
    """Reconcile names every count. Reuse a deep measurement only for the same unchanged top-level
    entry, with a time limit because changes further inside need not touch that directory."""
    from . import maintenance
    if maintenance.TEMP.parent.stat().st_dev != device:
        return {}, 0
    folder, entries = maintenance.shared_entries(roots, folders, maintenance._mounts(), {})
    owners = _shared_owners(roots, folder, entries)
    cache = board.home() / "computer-temp.json"
    try:
        previous = json.loads(cache.read_text())
    except (OSError, ValueError):
        previous = {}
    now, kept, pending = time.time(), {}, []
    for name, st in entries.items():
        if stat.S_ISLNK(st.st_mode):
            continue
        old = previous.get(name)
        if old and old[:2] == [st.st_ino, st.st_ctime_ns] and now - old[2] < SHARED_EVERY:
            kept[name] = old
        else:
            pending.append(os.path.join(folder, name))
    for path, size in _sizes(pending, shared=True).items():
        name = os.path.basename(path)
        st = entries[name]
        kept[name] = [st.st_ino, st.st_ctime_ns, now, size]
    if kept != previous:
        atomic_json(cache, kept)
    totals = {}
    for name, row in kept.items():
        owner = owners.get(name)
        totals[owner] = totals.get(owner, 0) + row[-1]
    unknown = totals.pop(None, 0)
    return totals, unknown


def _count(roots):
    """Charge every counted path to its nearest owner, keeping temporary bytes within project totals."""
    from . import maintenance, providers as pv
    try:
        device = Path.home().stat().st_dev
        owned = {board.home(): ("colony", False)}
        for prov in pv.PROVIDERS.values():
            try:
                for r, paths in prov.kept(roots).items():
                    for path in paths:
                        owned[Path(path)] = (str(r), False)
            except Exception:
                pass
        folders = maintenance._folders(roots)
        for r, paths in folders.items():
            for path in sorted(map(Path, paths), key=lambda p: len(p.parts)):
                if not any(owned.get(parent) == (str(r), True) for parent in path.parents):
                    owned[path] = (str(r), True)
        for r in roots:
            tree = board.workdir(r)
            if tree == Path(r) or tree not in owned:
                owned[tree] = (str(r), False)
        paths = []
        for path in owned:
            try:
                if path.stat().st_dev == device and not path.is_symlink():
                    paths.append(str(path))
            except OSError:
                continue
        sizes = _sizes(paths)
        # Subtract only immediate counted children, even for a project nested in another project.
        net = sizes.copy()
        for name, size in sizes.items():
            for parent in Path(name).parents:
                if str(parent) in net:
                    net[str(parent)] -= size
                    break
        totals, temporary = {}, {}
        for name, size in net.items():
            owner, temp = owned[Path(name)]
            totals[owner] = totals.get(owner, 0) + max(0, size)
            if temp:
                temporary[owner] = temporary.get(owner, 0) + max(0, size)
        shared, unknown = _shared(roots, folders, device)
        for owner, size in shared.items():
            totals[owner] = totals.get(owner, 0) + size
            temporary[owner] = temporary.get(owner, 0) + size
        atomic_json(_saved(), dict(at=time.time(), colony=totals.pop("colony", 0), projects=totals,
                                   temporary=temporary, unassigned=unknown))
    except Exception:                                      # a folder gone mid-count: the next look counts again
        pass
    finally:
        _disk_running.clear()
