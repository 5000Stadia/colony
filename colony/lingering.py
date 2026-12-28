"""Lingering: background work a project left running that has gone quiet is named to it once, by rule, with no model.

A command an agent put in the background, or a helper it started, can outlive its use: a waiter whose run ended
elsewhere, a test server, a helper stuck on nothing. Age says nothing about it (Bookflow's suites run 4-6 hours, a
builder helper 10), so colony watches what each does. A command is quiet while it and everything it started gain no
CPU time and write nothing (to its output file, a pipe, anywhere: the kernel counts each process's writes, and its
wake-ups to itself are told apart from output); a
helper is quiet while its own transcript is not written and no command of the project's is stirring. Once something has been quiet two hours and the agent has sat idle half an hour (with
nothing typed in its box and no one looking at it), colony types one line into its console naming what is quiet,
so the agent stops what is done and leaves what is meant to stay. Each thing is named once, ever: that memory is the
project's lingering.jsonl. What holds a due reload of its console is named sooner, quiet or not (holds_reload): a
loop that looks for a file every two seconds writes each time it looks, even to /dev/null, so it never goes quiet.
Reading costs no tokens: /proc and file times, every five minutes.
PROVIDER: each program's commands(pane) and helpers: Claude Code's shell snapshot, its rows under the box and their
transcripts; Codex's app-server children (on a pipe or a terminal of their own) and its thread store.
"""
import os
import re
import time
from collections import Counter, defaultdict
from pathlib import Path

from . import board, console

QUIET = 2 * 3600             # seconds without CPU or output before it is named
IDLE = 30 * 60               # the agent idle this long first: one waiting on a run it is watching is not interrupted
EVERY = 5 * 60               # how often it looks
HOLD = 10 * 60               # a due reload held this long, by nothing at work, has what holds it named
STIR = 2.0                   # CPU seconds gained between looks that count as work (a resting server takes less)
PROC = Path("/proc")
_seen, _idle, _looked = {}, {}, [0.0]
_held = {}                   # console -> {since: held with no helper at work, cpu: {key: CPU seconds at the last look}}


def _fields(pid):
    return (PROC / str(pid) / "stat").read_text().rsplit(")", 1)[1].split()


def _stat(pid):
    """(start time, CPU seconds so far) of a process, from /proc, or None once it is gone."""
    try:
        f = _fields(pid)
        return int(f[19]), (int(f[11]) + int(f[12])) / os.sysconf("SC_CLK_TCK")
    except (OSError, ValueError, IndexError):
        return None


def _output(pid):
    """The file its output goes to, if a file: Claude Code writes a background command's to its task's file."""
    try:
        out = os.readlink(f"/proc/{pid}/fd/1")
        return out if os.path.isfile(out) else None
    except OSError:
        return None


def _pane(name):
    import subprocess
    pane = subprocess.run(["tmux", "display", "-p", "-t", name, "#{pane_pid}"], capture_output=True, text=True).stdout.strip()
    return int(pane) if pane.isdigit() else None


def _cmdline(pid):
    try:
        return (PROC / str(pid) / "cmdline").read_bytes().decode(errors="replace").replace("\0", " ").strip()
    except OSError:
        return ""


_io = {}                     # (pid, its start) -> [bytes written, write calls, bytes counted as output]


def _written(pid):
    """Bytes a process has written so far as output, wherever to, from /proc: a pipe's progress shows without reading
    it. A program's wake-ups to itself are not output: between two looks, writes of exactly 8 bytes each (an eventfd)
    or 1 each (a pipe to itself) are left out. A Codex run stuck waiting on its input made 12 such writes a minute and
    nothing else (measured 2026-11-09), so by the bytes alone it never looked quiet: four of Bookflow's sat 20 hours
    unnamed."""
    try:
        io = dict(l.split(": ") for l in Path(f"/proc/{pid}/io").read_text().splitlines())
        wrote, calls, start = int(io["wchar"]), int(io["syscw"]), (_stat(pid) or (0,))[0]
    except (OSError, KeyError, ValueError):
        return 0
    if len(_io) > 4000:
        for k in [k for k in _io if (_stat(k[0]) or (None,))[0] != k[1]]:
            del _io[k]
    was = _io.get((pid, start))
    if not was:
        _io[(pid, start)] = [wrote, calls, wrote]
        return wrote
    grew, by = wrote - was[0], calls - was[1]
    if grew and not (by > 0 and grew in (by, 8 * by)):
        was[2] += grew
    was[0], was[1] = wrote, calls
    return was[2]


def _entry(pid, what):
    st = _stat(pid)
    if not st:
        return None
    family = console._descendants(pid, recent=True)
    cpu = sum((_stat(p) or (0, 0))[1] for p in family)
    return {"pid": pid, "start": st[0], "cpu": cpu, "wrote": sum(_written(p) for p in family), "what": what, "out": _output(pid)}


def commands(root, name):
    """The background commands a console runs: [{pid, start, cpu, what, out}], each with all it started, as its
    program runs them (PROVIDER: commands(pane))."""
    from . import providers
    pane = _pane(name)
    p = providers.of(root)
    return [c for c in (p.commands(pane) if pane else []) if c]


def claude_commands(pane):
    """Claude Code runs each command in a bash that sources its shell snapshot and evals the command."""
    out = []
    for pid in console._descendants(pane, recent=True):
        cmd = _cmdline(pid)
        if "/shell-snapshots/snapshot-" in cmd:
            m = re.search(r"eval '(.*?)' < /dev/null && pwd", cmd, re.S) or re.search(r"eval '(.*)", cmd, re.S)
            out.append(_entry(pid, (m.group(1).replace("'\"'\"'", "'") if m else cmd).strip()))
    return out


def codex_commands(pane):
    """Codex's app-server runs each command as its own child, in a session of its own with nothing on its input;
    or on a terminal of its own (a command run with one); its servers (MCP) it talks to through their input. Their
    output is a pipe the app-server reads: not read here, since that would take it, but the bytes written count."""
    out = []
    try:
        own_tty = os.readlink(f"/proc/{pane}/fd/0")
    except OSError:
        own_tty = None
    # The inline console owns its shells directly. The remote client instead starts a long-lived
    # app-server, which must never be counted as one of its own commands.
    host = re.compile(r"(?:\S*/)?codex (?:app-server|(?:--no-daemon )?--no-alt-screen)(?: |$)")
    for server in (p for p in console._descendants(pane, recent=True) if host.match(_cmdline(p))):
        for pid in console._descendants(server, recent=True)[1:]:
            try:
                f = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
                own, parent = int(f[3]) == pid, int(f[1]) == server       # its session's leader, the server's child
                given = os.readlink(f"/proc/{pid}/fd/0")
                quiet_input = given == "/dev/null" or (given.startswith("/dev/pts/") and given != own_tty)
            except (OSError, ValueError, IndexError):
                continue
            if own and parent and quiet_input:
                out.append(_entry(pid, _cmdline(pid)))           # its output, a pipe, is no file: None
    return out


def _mtime(path):
    try:
        return os.path.getmtime(path) if path else 0
    except OSError:
        return 0


def quiet(root, name, now, snap):
    """What this console runs behind that has been quiet QUIET or longer: [{key, kind, what, since}]. A command first
    seen (the board just started) counts as stirring: it is watched a full QUIET before it can be named."""
    from . import chat, context
    found, stirring = [], False
    for c in commands(root, name):
        key = f"cmd:{c['pid']}:{c['start']}"
        was, wrote = _seen.get((name, key)), (_mtime(c["out"]), c.get("wrote", 0))
        if not was or c["cpu"] - was["cpu"] >= STIR or wrote != was["wrote"]:
            _seen[(name, key)] = was = {"cpu": c["cpu"], "wrote": wrote, "since": now}
            stirring = True
        was["cpu"] = c["cpu"]
        if now - was["since"] >= QUIET:
            task = Path(c["out"]).stem if c["out"] else ""
            found.append({"key": key, "kind": "command", "what": c["what"], "task": task, "since": was["since"]})
    helping = chat.helpers(snap)
    if helping and not stirring:
        # each helper's own transcript where its program names it (Codex), else all of the session's (Claude Code's)
        s = context.session(root)
        subs = Path(s["path"]).with_suffix("") / "subagents" if s and s.get("path") else None
        files = list(subs.glob("agent-*.jsonl")) if subs and subs.is_dir() else []
        every = max((_mtime(f) for f in files), default=0)
        for h in helping:
            last = _mtime(h["transcript"]) if h.get("transcript") else every
            if last and now - last >= QUIET:
                found.append({"key": f"helper:{h['name']}:{h['what']}", "kind": "helper", "what": h["what"] or h["name"],
                              "name": h["name"], "since": last})
    return found


# --- Left behind: what a console that has ended still runs.
#
# A console's systemd scope (console.contained) normally keeps the processes it started, even detached ones. The
# desktop can move a test browser's parent to an app scope while its children stay in the console's scope. Their
# parent links and matching test profiles identify the split. What a program keeps on purpose past its console
# (Provider.keeps: a Codex app host its restarted console reconnects to) is not left behind. Seen on two looks an hour
# apart before it counts, so a console ending as colony looks is not one. A project's own are named to it once, as its
# quiet work is; those of a project no longer on the board, or of no project colony can tell, are the person's:
# colony doctor and the board list them, with Stop (their choice, 2026-10-28: "Tell, and list the rest").
# Found 2026-10-28: 15 scopes, 1.3 GB, the oldest from Oct 3 (old Claude Code and Codex processes, trial servers).
LOOK = 3600                  # seconds between looks
_left = {"at": 0.0, "seen": set(), "found": []}


def _cgroup(file):
    try:
        return file.read_text().strip().splitlines()[-1].split(":", 2)[2]
    except (OSError, IndexError):
        return ""


def _scopes():
    """{scope's cgroup: [pids]} for this user's console and desktop app scopes."""
    mine, out = f"/user@{os.getuid()}.service/", {}
    for f in PROC.glob("[0-9]*/cgroup"):
        cg = _cgroup(f)
        unit = cg.rsplit("/", 1)[-1]
        if mine in cg and unit.endswith(".scope") and unit.startswith(("run-", console.UNIT, "app-")):
            out.setdefault(cg, []).append(int(f.parent.name))
    return out


def _browser_profile(pid, *, child=False):
    """A Chromium executable and its temporary test profile, as identified from /proc."""
    from . import maintenance
    proc = PROC / str(pid)
    try:
        exe = (proc / "exe").readlink()
        if exe.name not in ("chrome", "chromium", "chrome-headless-shell"):
            return None
        cmd = (proc / "cmdline").read_bytes().decode(errors="replace").rstrip("\0")
        # Chrome can rewrite argv as one space-delimited process title. Keep spaces in profile paths.
        args = cmd.split("\0")[1:] if "\0" in cmd else re.split(r"\s+(?=--)", cmd)[1:]
        worker = any(a.startswith("--type=") for a in args)
        headless = exe.name == "chrome-headless-shell" or any(a == "--headless" or a.startswith("--headless=") for a in args)
        if worker != child or not (child or headless):
            return None
        profile = next((Path(a.removeprefix("--user-data-dir=")) for a in args if a.startswith("--user-data-dir=")), None)
        if profile is not None and profile.is_absolute():
            profile = profile.resolve()
            if any(base in profile.parents for base in (Path("/tmp"), Path("/var/tmp"), maintenance.SAFE)):
                return exe, profile
    except (OSError, ValueError, RuntimeError):
        pass
    return None


def _moved_browsers(scopes, protected):
    """Browser roots and their app-scope processes, grouped by the console scope with matching children."""
    apps, originals = {}, {}
    for cg, pids in scopes.items():
        unit = cg.rsplit("/", 1)[-1]
        if unit.startswith(("run-", console.UNIT)):
            originals[cg] = pids
        elif match := re.fullmatch(r"app-.+-(\d+)\.scope", unit):
            pid = int(match[1])
            if pid not in pids or protected.intersection(pids):
                continue
            st, profile = _stat(pid), _browser_profile(pid)
            if st and profile:
                apps[pid] = (cg, pids, st[0], profile)
    if not apps:
        return {}

    children, sources = defaultdict(list), defaultdict(set)
    app_members = {cg: pids for cg, pids, _, _ in apps.values()}
    for cg, pids in (originals | app_members).items():
        for pid in pids:
            try:
                parent = int(_fields(pid)[1])
            except (OSError, ValueError, IndexError):
                continue
            children[parent].append((cg, pid))
            if cg in originals and parent in apps and _browser_profile(pid, child=True) == apps[parent][3]:
                sources[parent].add(None if pid in protected else cg)

    found = defaultdict(dict)
    for pid, owners in sources.items():
        if len(owners) != 1 or None in owners:
            continue
        original = next(iter(owners))
        cg, pids, start, _ = apps[pid]
        family, pending = set(), [pid]
        while pending:
            p = pending.pop()
            if p in family:
                continue
            family.add(p)
            pending.extend(child for scope, child in children[p] if scope in (original, cg))
        procs = {}
        for p in family.intersection(pids):
            st = _stat(p)
            if st and _cgroup(PROC / str(p) / "cgroup") == cg:
                procs[p] = st
        if procs.get(pid, (None,))[0] == start:       # the root still belongs to the app scope, with the same identity
            found[original][pid] = procs
    return found


def _a_console(unit):
    """Whether a scope was a console's: named as one, or, from before they were named, a shell's as console.contained
    starts one (sh -c the console's command)."""
    import subprocess
    if unit.startswith(console.UNIT):
        return True
    try:
        said = subprocess.run(["systemctl", "--user", "show", "-p", "Description", "--value", unit],
                              capture_output=True, text=True).stdout
    except OSError:
        return False                              # no systemctl to ask: only a named scope is told for sure
    return bool(re.match(r"(\S*/)?sh -c ", said))


def _ports():
    """{pid: ["127.0.0.1:8812", ...]} of what listens, from ss."""
    import subprocess
    out = {}
    try:
        said = subprocess.run(["ss", "-ltnpH"], capture_output=True, text=True).stdout
    except OSError:
        return out
    for line in said.splitlines():
        cols = line.split()
        for pid in re.findall(r"pid=(\d+)", line):
            out.setdefault(int(pid), []).append(cols[3] if len(cols) > 3 else "")
    return out


def _since(start):
    """When a process started, in epoch seconds, from its start in clock ticks since boot."""
    try:
        boot = int(next(l for l in Path("/proc/stat").read_text().splitlines() if l.startswith("btime")).split()[1])
    except (OSError, StopIteration, ValueError, IndexError):
        return 0
    return boot + start / os.sysconf("SC_CLK_TCK")


def _rss(pid):
    try:
        return int(Path(f"/proc/{pid}/statm").read_text().split()[1]) * os.sysconf("SC_PAGE_SIZE")
    except (OSError, ValueError, IndexError):
        return 0


def _panes():
    """The pids of every console's pane: a scope holding one still has its console."""
    import subprocess
    try:
        said = subprocess.run(["tmux", "list-panes", "-a", "-F", "#{pane_pid}"], capture_output=True, text=True).stdout
    except OSError:
        said = ""
    return {int(p) for p in said.split() if p.isdigit()}


def _cwd(pid):
    try:
        return os.readlink(f"/proc/{pid}/cwd")
    except OSError:
        return ""


def left(seats=None, only=None):
    """What consoles that have ended left running: [{key, unit, root, what, more, rss, ports, since, cwd, pids}], one
    for each such scope. root: the project it was left by, while that is on the board (else None). only: that
    project's alone."""
    from . import work
    if seats is None:
        roots = list(board.projects())
        shared = Counter(str(board.workdir(p)) for p in roots)
        seats = {"names": {console.session_name(p): p for p in roots},
                 # a folder two projects work in tells neither's apart: only a named scope says whose
                 "dirs": [(str(board.workdir(p)), p) for p in roots if shared[str(board.workdir(p))] == 1]}
    panes, kept, scopes = _panes(), work.apart(), _scopes()
    moved = _moved_browsers(scopes, panes | kept)
    ports, out = None, []
    for cg, pids in scopes.items():
        unit = cg.rsplit("/", 1)[-1]
        if not unit.startswith(("run-", console.UNIT)):
            continue
        rest = [p for p in pids if p not in kept]
        if not rest or panes & set(pids):
            continue
        procs = [(p, _stat(p)) for p in rest]
        procs = sorted([(p, st) for p, st in procs if st], key=lambda x: x[1][0])
        if not procs:
            continue
        named = re.match(re.escape(console.UNIT) + r"(.+)-\d+\.scope$", unit)
        # named, its session says whose; from before, its folder, exactly (a project folder can sit inside another's,
        # as colony's projects/ do): what can't be told is the person's, never named to the wrong agent
        cwds = {_cwd(p) for p, _ in procs}
        root = seats["names"].get(named.group(1)) if named else next((r for d, r in seats["dirs"] if d in cwds), None)
        if only is not None and (root is None or Path(root).resolve() != Path(only).resolve()):
            continue
        if not _a_console(unit):
            continue
        browsers = moved.get(cg, {})
        procs = sorted(procs + [entry for tree in browsers.values() for entry in tree.items()], key=lambda x: x[1][0])
        ports = _ports() if ports is None else ports
        top = max(procs, key=lambda x: (bool(ports.get(x[0])), _rss(x[0])))[0]      # named by its server, else its largest
        cwd = _cwd(top)
        out.append({"key": f"left:{unit}", "unit": unit, "root": root, "what": _cmdline(top) or "?", "more": len(procs) - 1,
                    "rss": sum(_rss(p) for p, _ in procs), "ports": [a for p, _ in procs for a in ports.get(p, [])],
                    "since": _since(procs[0][1][0]), "cwd": cwd, "pids": [[p, st[0]] for p, st in procs],
                    "browsers": sorted(browsers)})
    return out


def look(now):
    """Every LOOK: what was left behind on this look and the one before it (a console ending as colony looks is not
    one). Kept for the board and the naming."""
    if now - _left["at"] < LOOK:
        return _left["found"]
    _left["at"] = now
    try:
        groups = left()
    except Exception:
        return _left["found"]
    _left["found"] = [g for g in groups if g["key"] in _left["seen"]]
    _left["seen"] = {g["key"] for g in groups}
    return _left["found"]


def unowned():
    """What was left behind by no project on the board: the person's, with Stop."""
    return [g for g in _left["found"] if g["root"] is None]


def stop(key, wait=3.0, group=None):
    """Stop what was left behind in one scope, as it was listed: each process still the one listed (its start
    unchanged: a pid since given to something else is left alone), TERM, then KILL. Whether all of it is gone."""
    import signal
    g = group or next((g for g in _left["found"] if g["key"] == key), None) or next((g for g in left() if g["key"] == key), None)
    if not g:
        return True
    live = lambda: [p for p, start in g["pids"] if (_stat(p) or (None,))[0] == start]
    for sig in (signal.SIGTERM, signal.SIGKILL):
        for p in live():
            try:
                os.kill(p, sig)
            except OSError:
                pass
        deadline = time.time() + wait
        while live() and time.time() < deadline:
            time.sleep(0.1)
    _left["found"] = [x for x in _left["found"] if x["key"] != key]
    return not live()


def stop_all(root):
    """Stop everything a project's consoles left running, as it comes off the board (archived, closed, taken off):
    no agent is left to stop it and no one watches it (the person, 2026-10-28: "make sure that archive automatically
    closes running elements"). What its program keeps on purpose goes by Provider.let_go, once at rest. What was
    stopped."""
    return [g["what"] for g in left(only=root) if stop(g["key"], group=g)]


def told(root):
    return {r["key"] for r in board.read(root, "lingering.jsonl") if r.get("key")}


def line(items, now):
    """The one line typed into its console."""
    ago = lambda t: board.took(now - t)

    def one(i):
        if i["kind"] == "helper":
            return f"helper {i['name']} \"{board.short(i['what'], 60)}\" (its transcript silent {ago(i['since'])})"
        if i["kind"] == "left":
            more = f" and {i['more']} more" if i["more"] else ""
            on = f", listening on {', '.join(i['ports'])}" if i["ports"] else ""
            roots = i.get("browsers", [])
            browsers = (f", test browser PID{'s' if len(roots) > 1 else ''} " + ", ".join(map(str, roots))) if roots else ""
            return (f"`{board.short(' '.join(i['what'].split()), 80)}`{more} (pid {i['pids'][0][0]}, running {ago(i['since'])}, "
                    f"{i['rss'] // 2**20} MB{browsers}{on})")
        task = f", task {i['task']}" if i["task"] else ""
        return f"`{board.short(' '.join(i['what'].split()), 80)}` (no CPU or output for {ago(i['since'])}{task})"
    quiet = [i for i in items if i["kind"] != "left"]
    gone = [i for i in items if i["kind"] == "left"]
    said = (["Still running in the background and quiet: " + "; ".join(one(i) for i in quiet)] if quiet else []) + \
        (["Left running by consoles of yours that have since ended: " + "; ".join(one(i) for i in gone)] if gone else [])
    return ("[colony] " + ". ".join(said) + ". Stop what is done or forgotten; if one is meant to stay or waits on "
            "work still going elsewhere, leave it: it won't be named again.")


def holds_reload(root, name, why, idle, snap, now=None):
    """Called by the watcher while a reload is due and only what runs behind this console holds it, idle since `idle`:
    once that has lasted HOLD, one line tells its agent what it is, once for each process. While a helper is at work,
    or a run still computes, whoever started it (its end wakes them), nothing is said. Nothing is ever stopped. Found Dec 21:
    a finished helper's loop, waiting for a file that could never come, held a reload for hours unsaid."""
    from . import providers, work
    now = time.time() if now is None else now
    if work.held(root):
        return
    h = _held.setdefault(name, {"since": now, "cpu": {}})
    h["since"] = max(h["since"], idle)
    items = [dict(c, key=f"cmd:{c['pid']}:{c['start']}") for c in commands(root, name)]
    named = {r.get("key") for r in board.read(root, "lingering.jsonl") if r.get("kind") == "reload"}
    items = [i for i in items if i["key"] not in named]
    if not items:
        h["since"] = now
        return
    by = providers.of(root).starters(root, name, items, snap, now)
    was, h["cpu"] = h["cpu"], {i["key"]: i["cpu"] for i in items}
    if by is None or any(i["cpu"] - was.get(i["key"], i["cpu"]) >= STIR for i in items):
        h["since"] = now
        return
    if now - h["since"] >= HOLD and console.type_into(name, held_line(items, by, why, now - h["since"], now)):
        for i in items:
            board.append(root, "lingering.jsonl", {"at": board.now(), "key": i["key"], "kind": "reload", "what": i["what"][:200]})


def held_line(items, by, why, held, now):
    """The one line that says what holds a console's reload, who started it and where to read it."""
    from . import usage

    def one(i):
        since, who = _since(i["start"]), by.get(i["pid"])
        said = f"`{board.short(i['what'], 300)}` (pid {i['pid']}, started {usage.when(since)}, {board.took(now - since)} ago"
        if who:
            ended = f"finished {usage.when(who['ended'])}" if who["ended"] else "has gone silent without finishing"
            said += f", by your helper \"{board.short(who['what'], 60)}\" ({who['name']}), which {ended}; its transcript: {who['record']}"
        else:
            said += "; no helper's record shows starting it"
        return said + (f"; output: {i['out']}" if i["out"] else "") + ")"
    return (f"[colony] This console is due to reload ({why}), and for {board.took(held)} only this has held it: "
            + "; ".join(one(i) for i in items) + ". Colony will not cut it off. If it is still useful, leave it and the "
            "reload waits; if it is left over, stop it and end your turn, and the reload follows. It won't be named again.")


def tick(now=None):
    """Called by the watcher: name, once, the quiet background work of each project idle long enough."""
    from . import work
    now = time.time() if now is None else now
    if now - _looked[0] < EVERY:
        return
    _looked[0] = now
    behind = look(now)
    for root in board.projects():
        if not root.exists():
            continue
        name, key = console.session_name(root), str(root)
        try:
            if not console.running(name):
                _idle.pop(key, None)
                continue
            snap = console.snapshot(root, lines=4)
            items, state = quiet(root, name, now, snap), snap["state"]
            items += [dict(g, kind="left", key=g["key"] + (":browsers" if g.get("browsers") else ""))
                      for g in behind if g["root"] == root]
        except Exception:
            continue
        if state != "idle" or console.drafting(name) or console.attached(name):
            _idle.pop(key, None)
            continue
        first = _idle.setdefault(key, now)
        if now - first < IDLE or work.held(root):
            continue
        fresh = [i for i in items if i["key"] not in told(root)]
        if fresh and console.type_into(name, line(fresh, now)):
            for i in fresh:
                board.append(root, "lingering.jsonl", {"at": board.now(), "key": i["key"], "kind": i["kind"], "what": i["what"][:200]})
