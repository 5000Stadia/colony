"""Restarting the machine, or shutting it down, with the projects parked first, at no token cost of colony's own.

The person, 2026-10-28: "an option to restart from a colony function, not from an agent, but token free, which does a
bit of a round Robin request to notify projects, and to ask projects to inform a response that restart is OK. So the
projects have a chance to park their stuff. Also, with a further notification that if it doesn't get parked within the
next hour that it will force a restart. Then when the function gets an all clear then the system can restart. And if
it doesn't get an all clear, it restarts in an hour anyways."

Only the person starts one (colony reboot, or Settings), never an agent. Each project whose console runs, in turn, a
minute apart: one idle with nothing running is clear as it is, unasked; one at work is asked to park, the words typed
into its console so it reads them within its turn: let what runs finish or stop it at a clean point, commit, start
nothing new, then say so with colony noted. It is parked once it says so, or once its turn has ended with nothing left
running (as closing a project reads it). All parked, the machine restarts; at the hour, regardless. Cancel stops it,
and those asked hear so. After the restart, autostart.py starts colony and recovery.rebooted brings each console back.

The weekly one (R380) is the person's standing setting, `restart_weekly`. It looks for a gap early on Monday, then on each
morning after it until one is found, and cuts nothing off: no one is asked while a long run holds cores, and with a
project not parked at the hour, or one that says "wait", it is called off until the next morning. No gap all week: it
says so and waits for the next. A week the machine was restarted in anyway, or shortly before, needs none.
"""
import json
import secrets
import subprocess
import time
from pathlib import Path

from . import board, console

WITHIN = 3600                # seconds the projects have to park before the machine restarts regardless
EVERY = 60                   # seconds between one project asked and the next
SETTLE = 2                   # looks idle with nothing running, a minute after the ask, that count as parked
MORNING = (5.5, 8)           # the hours a weekly restart may begin between: after the night's checks and Monday's readings
FRESH = 3 * 86400            # a machine started this shortly before the week's first morning needs no weekly restart
LONG = 20 * 60               # a run that has held cores this long is one the weekly restart waits out unasked


def _path():
    return board.home() / "machine.json"


def state():
    """The restart under way, or None: {mode, started, by, queue, asked, parked, ...}."""
    try:
        s = json.loads(_path().read_text())
    except (OSError, ValueError):
        return None
    return None if s.get("done") and not s.get("failed") else s


def _save(s):
    board.home().mkdir(parents=True, exist_ok=True)
    _path().write_text(json.dumps(s, indent=1))


def clock(t):
    return time.strftime("%I:%M %p", time.localtime(t)).lstrip("0")


def start(off=False, within=WITHIN, now=None, weekly=False):
    """Begin: every project whose console runs is in the queue, in the board's order. The one under way, if any."""
    now = now or time.time()
    s = state()
    if s and not s.get("failed"):
        return s
    queue = [str(p) for p in board.projects() if p.exists() and console.running(console.session_name(p))]
    s = {"mode": "off" if off else "restart", "started": now, "by": now + within, "queue": queue, "asked": {},
         "asked_when": {}, "asked_at": 0, "parked": {}, "looks": {}, **({"weekly": True} if weekly else {})}
    _save(s)
    return s


def cancel():
    """Stop it: each project asked hears that it can carry on. What was cancelled, or None."""
    s = state()
    if not s:
        return None
    _call_off(s, "The person cancelled the machine's restart: carry on as before.")
    return s


def _call_off(s, text, quiet=True):
    """The one under way ends without a restart, and each project asked hears why."""
    _path().unlink()
    for root in s["asked"]:
        if Path(root).exists():
            board.add_note(Path(root), None, text, author="colony", quiet=quiet)


def _weekly_path():
    return board.home() / "restart-weekly.json"


def _tried():
    try:
        return json.loads(_weekly_path().read_text())
    except (OSError, ValueError):
        return {}


def _booted():
    """When this machine started, or None where it can't be told."""
    try:
        return int(next(l for l in Path("/proc/stat").read_text().splitlines() if l.startswith("btime")).split()[1])
    except (OSError, StopIteration, ValueError, IndexError):
        return None


def _long_run(now):
    """A run holding cores for a while now, by its label, or colony's own night's check; "" with neither."""
    from . import cores, maintenance
    if maintenance.running():
        return "the night's check"
    return next((cores.said(r) for _, r in cores.held() if not r.get("waiting") and now - (r.get("at") or 0) > LONG), "")


def weekly(now=None):
    """Begin the week's restart in a gap, where the person's setting asks for one. What was done, or None."""
    now = now or time.time()
    if not board.registry()["settings"].get("restart_weekly"):
        return None
    t = time.localtime(now)
    hour, day = t.tm_hour + t.tm_min / 60, time.strftime("%Y-%m-%d", t)
    monday = time.mktime((t.tm_year, t.tm_mon, t.tm_mday - t.tm_wday, 0, 0, 0, 0, 0, -1))
    booted, tried = _booted(), _tried()
    if booted is None or booted > monday - FRESH:
        return None
    if hour >= MORNING[1]:
        if t.tm_wday == 6 and tried.get("told") != day:
            board.notice("This week's restart of the computer found no morning without a long run or a project at work, so "
                         "it was skipped. The next try is on Monday. Settings can restart it sooner.")
            _weekly_path().write_text(json.dumps(dict(tried, told=day)))
        return None
    if hour < MORNING[0] or tried.get("day") == day or _long_run(now):
        return None
    board.home().mkdir(parents=True, exist_ok=True)
    _weekly_path().write_text(json.dumps(dict(tried, day=day)))
    start(now=now, weekly=True)
    return "the week's restart began"


def words(s, nid):
    """What a project at work is asked."""
    by, off = clock(s["by"]), s["mode"] == "off"
    if s.get("weekly"):
        return (f"[colony] The person is restarting this machine, by {by} at the latest. Park your work: it is their "
                f"weekly restart, and it cuts nothing off. Let what is running finish, commit what works, start nothing new. "
                f"Then say it is safe: colony noted {nid} \"parked: where things stand\". With a run that would have to "
                f"start over and can't end by {by}: colony noted {nid} \"wait: what runs, and until when\", and it is tried "
                f"another morning. Afterwards colony brings this console back, in this conversation.")
    what, then = ("shutting this machine down", "shuts down") if off else ("restarting this machine", "restarts")
    return (f"[colony] The person is {what}, by {by} at the latest. Park your work: let what is running finish, or stop "
            f"it at a clean point; commit what works; start nothing new. Then say it is safe: colony noted {nid} "
            f"\"parked: where things stand\". If it isn't parked by {by}, the machine {then} anyway and whatever is still "
            f"running stops. Afterwards colony brings this console back, in this conversation.")


def _at_rest(root):
    """Nothing of the project's in flight: its turn ended, nothing at work behind its console, its program runs nothing
    apart, and no helper handed to another program still runs here (a restart cuts those off too)."""
    from . import work
    w = work.of(root)
    if w.live and w.snap["state"] != "idle":
        return False                                     # mid-turn, or a choice on its screen
    return not w.busy


def _power(mode):
    """Restart the machine, or shut it down: its own systemctl, then sudo where the person allows it unasked. The
    error, or None."""
    cmd = ["systemctl", "poweroff" if mode == "off" else "reboot"]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode:
        r = subprocess.run(["sudo", "-n", *cmd], capture_output=True, text=True)
    return (r.stderr or r.stdout or "it refused").strip()[:300] if r.returncode else None


def tick(now=None):
    """Called by the watcher: the next project asked, who is parked counted, and the machine restarted once all are or
    the hour is up. What was done, or None."""
    s = state()
    if not s:
        return weekly(now)
    if s.get("failed"):
        return None
    now = now or time.time()
    on, did = {str(p): p for p in board.projects()}, None
    for r in s["queue"]:
        if r in s["parked"]:
            continue
        p = on.get(r)
        if p is None or not console.running(console.session_name(p)):
            s["parked"][r] = "not running"
            continue
        nid = s["asked"].get(r)
        if not nid:
            if _at_rest(p):
                s["parked"][r] = "idle, nothing running"
            elif now - s["asked_at"] >= EVERY:
                # a note, so its answer (colony noted) is kept with it; typed at once, so an agent at work reads it within
                # its turn, and marked handed over, so its hooks don't hand it over again
                nid = "n" + secrets.token_hex(4)
                text = words(s, nid)
                board.append(p, "notes.jsonl", {"type": "note", "id": nid, "at": board.now(), "author": "colony",
                                                "anchor": None, "text": text, "kind": "park"})
                if console.type_into(console.session_name(p), text):
                    board.append(p, "notes.jsonl", {"type": "delivered", "of": nid, "at": board.now()})
                s["asked"][r], s["asked_when"][r], s["asked_at"] = nid, now, now
                did = f"asked {p.name} to park"
            continue
        note = next((n for n in board.notes(p) if n["id"] == nid), None)
        if s.get("weekly") and note and (note.get("reply") or "").lower().startswith("wait"):
            _call_off(s, f"The weekly restart waits for another morning: {p.name} has a run going. Carry on as before.", quiet=False)
            return "called off"
        if note and note.get("addressed_at"):
            s["parked"][r] = note.get("reply") or "parked"
            continue
        settled = now - s["asked_when"].get(r, now) >= EVERY and _at_rest(p)
        s["looks"][r] = s["looks"].get(r, 0) + 1 if settled else 0
        if s["looks"][r] >= SETTLE:
            s["parked"][r] = "its turn ended with nothing running"
    clear = all(r in s["parked"] for r in s["queue"])
    if s.get("weekly") and not clear and now >= s["by"]:
        _call_off(s, "The weekly restart waits for another morning: not every project could stop. Carry on as before.", quiet=False)
        return "called off"
    if clear or now >= s["by"]:
        s.update(done=now, why="all parked" if clear else "the hour was up")
        _save(s)
        err = _power(s["mode"])
        if err:
            s["failed"] = err
            _save(s)
            action = "shut down" if s["mode"] == "off" else "restart"
            board.notice(f"Colony couldn't {action} the computer ({err}). "
                         f"Check that your work is saved before you {action} manually.")
        return "restarting" if not err else "failed"
    _save(s)
    return did


def line(now=None):
    """The board's line while one is under way: how many are parked, by when."""
    s = state()
    if not s:
        return ""
    if s.get("failed"):
        return f"Colony couldn't {'shut down' if s['mode'] == 'off' else 'restart'} the computer ({s['failed']})."
    what = "Shutdown" if s["mode"] == "off" else "Restart"
    done = sum(r in s["parked"] for r in s["queue"])
    total = len(s["queue"])
    return f"{what} by {clock(s['by'])} · {done} of {total} project{'s' if total != 1 else ''} ready"
