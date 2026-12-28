"""Work a network drop stopped, set going again once the network is back, with no tokens.

An agent program retries a failed request for a while and then gives up (Claude Code after about six minutes): each
helper it had running is reported failed, and the agent's own turn ends on the same error, as does each turn those
reports start while the network is still down. Then nothing is left to start a turn, and an outage of two hours costs
the night (holo-emitter, 2026-10-07: four helpers lost between 1:13 and 1:17 AM, the network back by 3:05, nothing
moved until the person typed "Continue" at 7:59 and the agent resumed each helper itself). So once a console sits idle
on a turn a network error ended, and the network answers again, the watcher types one nudge, as the person did. Each
program reads its own transcript (network_stop in providers.py); this decides when.

Never while the person has something typed there or a question waits on them, nor while the safe pause holds the
project, the person has paused it, its lead is changing or its context is being refreshed. At any hour: this is work,
not a question. Once per loss; a nudge whose turn the network stops again waits longer before the next.

A console can also freeze mid-work, and then shows "working" until the person looks. It counts as frozen only on
positive evidence: the timer on its live working line (elapsed in providers.py) reads the same for FROZEN seconds on
the same process, and its conversation's file hasn't changed meanwhile. It is then restarted in the same conversation (with whatever its program runs the turn in apart
from the console: unfreeze in providers.py) and told to carry on, at most RESTARTS times a day;
after that the person is told in a notice on the board. A screen whose working line isn't recognised is never touched.
"""
import json
import socket
import subprocess
import threading
import time
from pathlib import Path

from . import board, console, context, hours, lead, providers, work

GRACE = 120              # seconds a stop stands before colony steps in: a person at the console has the first move
RETRY = 300              # the wait before nudging again when the last nudge's turn was stopped too; it doubles...
LONGEST = 2 * 3600       # ...up to this
PROBE = 60               # seconds between checks that the network answers, while something waits on it
FROZEN = 15 * 60         # seconds a working line's timer stands still before the console counts as frozen
RESTARTS = 3             # restarts of a frozen console a day; past them, the person is told instead
_scans, _probes, _timers = {}, {}, {}


def _stopped(g):
    """The person paused the version under way. An agent's own mark that its work waits on something (a run, a restart)
    isn't that, and holds back no word that what it had running stopped: on Dec 27 each project that parked for a
    restart had marked it so, and sat 50 minutes untold."""
    return g.get("paused") and not g.get("paused_by")


def records():
    try:
        return json.loads((board.home() / "recovery.json").read_text())
    except (OSError, ValueError):
        return {}


def reachable(host):
    """Whether `host` took a connection when last tried, in the last two minutes. A check that is due runs apart,
    so the watcher never waits on a network that is down; until one answers, the network counts as down. Nothing
    is sent: a connection to its port 443, opened and closed."""
    probe = _probes.setdefault(host, {"at": 0.0, "ok": False, "busy": False})
    if not probe["busy"] and time.time() - probe["at"] >= PROBE:
        probe["busy"] = True
        threading.Thread(target=_probe, args=(host, probe), daemon=True).start()
    return probe["ok"] and time.time() - probe["at"] < 2 * PROBE


def _probe(host, probe):
    try:
        socket.create_connection((host, 443), timeout=10).close()
        ok = True
    except OSError:
        ok = False
    probe.update(ok=ok, at=time.time(), busy=False)


def stop(root):
    """What a network drop stopped in the project's console, as its program reports it, or None; read afresh only
    once its transcript has changed."""
    s, program = context.session(root), providers.of(root)
    if not s or s.get("provider") != providers.key(program) or not providers.supplies(program, "network_stop"):
        return None
    try:
        st = Path(s["path"]).stat()
    except (OSError, KeyError, TypeError):
        return None
    seen = (st.st_size, st.st_mtime_ns)
    if _scans.get(s["path"], (None,))[0] != seen:
        _scans[s["path"]] = (seen, program.network_stop(s["path"]))
    return _scans[s["path"]][1]


def nudge(found, helpers):
    """The words typed into the console: the helpers the drop stopped that no nudge has named, else the turn."""
    if helpers:
        one = len(helpers) == 1
        names = "; ".join(f"{h['name']} ({h['id']})" for h in helpers)
        return (f"[colony] {'A helper' if one else f'{len(helpers)} helpers'} stopped on a network error at "
                f"{hours.at_clock(helpers[0]['at'])}: {names}. The network is back: resume or relaunch "
                f"{'it' if one else 'them'} and carry on.")
    return (f"[colony] Your turn stopped on a network error at {hours.at_clock(found['at'])} ({found['error']}). "
            "The network is back: carry on where you were.")


def tick(root):
    """Nudge the project's console once about what a network drop stopped there, when that is safe: the words
    typed, or None."""
    if board.restore_held():
        return None
    found = stop(root)
    if not found:
        return None
    rows = records()
    mine = rows.get(str(root), {})
    done, now = set(mine.get("nudged", [])), time.time()
    if found["key"] in done or now - found["at"] < GRACE:
        return None
    g = lead.info(root)
    if (work.held(root) or _stopped(g) or g.get("handoff") or context.refreshing(root)
            or board.asks(root)):
        return None
    name = console.session_name(root)
    from . import hibernate
    # asleep (R142) it is idle for this: the nudge wakes it in its own conversation (console.type_into)
    if not hibernate.asleep(root) and (console.snapshot(root, lines=1)["state"] != "idle" or console.drafting(name)):
        return None
    # A nudge whose turn the network stopped again, with no reply since, waits before the next: longer each time.
    streak = mine.get("streak", 0) if found["ok_at"] <= mine.get("at", 0) else 0
    if streak and now - mine["at"] < min(LONGEST, RETRY * 2 ** (streak - 1)):
        return None
    if not reachable(providers.of(root).api_host):
        return None
    helpers = [h for h in found["helpers"] if h["key"] not in done]
    text = nudge(found, helpers)
    if not console.type_into(name, text):
        return None                                 # someone is typing there: tried again next time
    keys = mine.get("nudged", []) + [found["key"]] + [h["key"] for h in helpers]
    rows[str(root)] = {"nudged": keys[-100:], "at": now, "streak": streak + 1}
    board.home().mkdir(parents=True, exist_ok=True)
    (board.home() / "recovery.json").write_text(json.dumps(rows, indent=1))
    return text


def _process(name):
    """The console's process as (pid, start time): a pid the system reuses later is another process."""
    pane = subprocess.run(["tmux", "display", "-p", "-t", name, "#{pane_pid}"], capture_output=True, text=True).stdout.strip()
    try:
        return pane, Path(f"/proc/{pane}/stat").read_text().rsplit(")", 1)[1].split()[19]
    except (OSError, IndexError):
        return None


def _frozen_path():
    return board.home() / "frozen.json"


def _conversation(root):
    """The console's conversation and where its program writes it: (id, (size, mtime)), or None."""
    s = context.session(root)
    try:
        st = Path(s["path"]).stat()
        return s["id"], (st.st_size, st.st_mtime_ns)
    except (OSError, KeyError, TypeError):
        return None


def frozen(root, now=None):
    """Restart the project's console if it froze mid-work, or carry on one restarted earlier: what was done, or None."""
    if board.restore_held():
        return None
    now = now or time.time()
    name, key = console.session_name(root), str(root)
    try:
        rows = json.loads(_frozen_path().read_text())
    except (OSError, ValueError):
        rows = {}
    mine = rows.get(key, {"restarts": []})
    g = lead.info(root)
    if (work.held(root) or _stopped(g) or g.get("handoff") or context.refreshing(root)
            or board.asks(root)):
        _timers.pop(key, None)
        return None
    talk = _conversation(root)
    # Restarted: once it is back at its prompt, it is told to carry on, in the conversation it was restarted in and
    # within the hour; past that, or in another conversation, the word is dropped. Until then its timer is still
    # watched, so a console that comes back frozen is restarted again, and counted.
    if mine.get("tell"):
        if not talk or talk[0] != mine.get("conversation") or now > mine.get("tell_until", 0):
            mine = rows[key] = dict(mine, tell=None)
            _frozen_path().write_text(json.dumps(rows, indent=1))
        elif console.snapshot(root, lines=1)["state"] == "idle" and not console.drafting(name) \
                and console.type_into(name, mine["tell"]):
            rows[key] = dict(mine, tell=None)
            _frozen_path().write_text(json.dumps(rows, indent=1))
            return "told to carry on"
    program = providers.of(root)
    screen = console.screen(name)
    shown = program.elapsed(screen) if program.classify(screen) == "working" else None
    proc = _process(name) if shown else None
    if not shown or not proc or not talk:
        _timers.pop(key, None)
        return None
    # Frozen means nothing moved at all: the timer, the process, and the conversation its program writes (a turn
    # that is still writing it is alive, whatever its screen shows).
    seen, now_seen = _timers.get(key), (shown, proc, talk)
    if not seen or seen["seen"] != now_seen:
        _timers[key] = {"seen": now_seen, "since": now}
        return None
    if now - seen["since"] < FROZEN or console.drafting(name):
        return None
    _timers.pop(key, None)
    recent = [t for t in mine["restarts"] if now - t < 86400]
    if len(recent) >= RESTARTS:
        if not mine.get("told") or now - mine["told"] >= 86400:
            board.notice(f"{root.name}'s console froze mid-work again (its timer stood at {shown} for "
                         f"{FROZEN // 60} minutes) after {RESTARTS} restarts in a day, so colony left it as it is. "
                         "Open its console on the board to look.")
            rows[key] = dict(mine, restarts=recent, told=now)
            _frozen_path().write_text(json.dumps(rows, indent=1))
            return "the person told"
        return None
    # What runs the turn apart from the console (Codex's app host) is stopped too if it froze; one that still
    # answers keeps its turn, the console is only reconnected to it, and nothing needs saying.
    stopped = program.unfreeze(root)
    console.reload(root, name)
    rows[key] = dict(mine, restarts=recent + [now], conversation=talk[0], tell_until=now + 3600, tell=(
        f"[colony] Your console froze mid-work (its timer stood at {shown} for {FROZEN // 60} minutes), so colony "
        "restarted it in this conversation. Whatever was running then was stopped: check what it left, and carry on "
        "where you were.") if stopped else None)
    board.home().mkdir(parents=True, exist_ok=True)
    _frozen_path().write_text(json.dumps(rows, indent=1))
    return "restarted"


# --- The machine restarted, and every console ended with it, mid-work or not. Colony keeps, as it goes, which consoles
# run and which are at work; the first time the watcher runs on a new boot, each console that was running comes back in
# its own conversation, one a minute and only with memory to spare (all at once, ten consoles reading their
# conversations back ran the machine out, 2026-10-28), and one that was at work is told once, when it is back at its
# prompt, that the machine restarted and to carry on (the person, 2026-10-28: "all of its Tailscale and other
# continuation elements of projects to continue, which is probably just a gentle message nudge to the project"). One
# that was idle comes back idle: carry-on wakes it if it has work it can start. With autostart.py, after a power cut too.
# From cold (this, or colony started again after `colony stop`), only the projects that took a turn in the day before
# colony last ran, or that something keeps awake, come back; the rest start asleep (hibernate.cold, R142).
BOOT = Path("/proc/sys/kernel/random/boot_id")
EVERY_BACK = 60          # seconds between consoles brought back
TELL_FOR = 3 * 3600      # seconds after the restart within which one that was at work is told


def _boot():
    try:
        return BOOT.read_text().strip()
    except OSError:
        return ""


def _boot_path():
    return board.home() / "boot.json"


def _booted_at():
    """When this machine started, as a clock time ("7:42 AM")."""
    try:
        at = int(next(l for l in Path("/proc/stat").read_text().splitlines() if l.startswith("btime")).split()[1])
    except (OSError, StopIteration, ValueError, IndexError):
        return "just now"
    return time.strftime("%I:%M %p", time.localtime(at)).lstrip("0")


_looked = set()          # the board homes this process has looked at: its first look is the one a start is read from


def _from_cold(back, on, ran, now):
    """From cold, only the projects active in the day before colony last ran, or kept awake, come back running; the
    rest are recorded asleep (hibernate.sleep_cold), and their next word wakes them (R142). Those to bring back, and
    how many sleep."""
    from . import hibernate
    keep, slept = [], 0
    for r in back:
        if hibernate.asleep(on[r]):
            continue                          # it fell asleep as colony stopped: it stays so, its record as it was
        try:
            if hibernate.cold(on[r], ran) is None and hibernate.sleep_cold(on[r], now):
                slept += 1
                continue
        except Exception:
            pass                              # one project's trouble: it comes back, as before
        keep.append(r)
    return keep, slept


def _at_work(rec):
    """The projects mid-work as colony last ran, by the watcher's own record of them."""
    try:
        w = json.loads((board.home() / "working.json").read_text())
    except (OSError, ValueError):
        return set()
    return set(w.get("roots") or []) if rec.get("at", 0) - w.get("at", 0) < 300 else set()


def rebooted(now=None):
    """Keep the record of what runs, and after a restart bring it back: what was done this pass, or None."""
    if board.restore_held():
        return None
    now = now or time.time()
    boot = _boot()
    if not boot:
        return None
    try:
        was = _boot_path().read_text()
        rec = json.loads(was)
    except (OSError, ValueError):
        was, rec = "", {}
    on = {str(p): p for p in board.projects() if p.exists()}
    did = None
    ran = rec.get("at")                       # when colony last ran: the watcher stamps this record each minute it runs
    home = str(board.home())
    first = home not in _looked
    _looked.add(home)
    asked = first and board.stopped_path().exists()       # `colony stop` ended it: whoever stopped it knows
    if asked:
        board.stopped_path().unlink(missing_ok=True)
    if first and rec.get("boot") == boot and rec.get("running") \
            and not any(console.running(console.session_name(on[r])) for r in rec["running"] if r in on):
        # colony started again after it was stopped, the machine still up: every console it had ended with it (a warm
        # `colony restart` keeps them, so one at least still runs). From cold as after a restart. One that was at
        # work is told, unless `colony stop` did it: on Dec 27 all ended at once unasked, and what ran outside the
        # consoles ran on, so an agent told nothing could start it a second time.
        at_work = set() if asked else _at_work(rec)
        back = [r for r in rec["running"] if r in on]
        text = (f"[colony] Colony and every console ended unasked at about {time.strftime('%H:%M', time.localtime(ran or now))}, "
                "and colony started yours again in this conversation. The machine stayed up, so some of your helpers, "
                "commands and servers may still be running and others ended: look at which before you start any again, "
                "then carry on where you were.")
        rec = {"boot": boot, "running": back, "back": back, "back_at": 0, "since": now, "tell": {}}
        back, slept = _from_cold(back, on, ran, now)
        rec.update(running=back, back=back, tell={r: text for r in back if str(Path(r).resolve()) in at_work})
        did = f"started again: {len(back)} to bring back, {slept} asleep"
    if rec.get("boot") and rec["boot"] != boot:
        at_work = _at_work(rec)
        back = [r for r in rec.get("running", []) if r in on]
        text = (f"[colony] This machine restarted ({_booted_at()}), and colony started your console again in this "
                "conversation. Everything that was running then stopped with it: commands, helpers, servers. Check what "
                "was left mid-way and carry on where you were.")
        back, slept = _from_cold(back, on, ran, now)
        rec = {"boot": boot, "running": back, "back": back, "back_at": 0, "since": now,
               "tell": {r: text for r in back if str(Path(r).resolve()) in at_work}}
        did = f"restarted: {len(back)} to bring back, {slept} asleep"
    rec["boot"] = boot
    back = [r for r in rec.get("back", []) if r in on]
    if back and now - rec.get("back_at", 0) >= EVERY_BACK:
        root = on[back[0]]
        if console.running(console.session_name(root)):
            back.pop(0)
        elif console.room():
            console.ensure(root)
            back.pop(0)
            rec["back_at"] = now
            did = f"brought back {root.name}"
    rec["back"] = back
    tell = {r: t for r, t in (rec.get("tell") or {}).items() if r in on and now - rec.get("since", now) < TELL_FOR}
    for r, text in list(tell.items()):
        root, name = on[r], console.session_name(on[r])
        g = lead.info(root)
        if r in back or not console.running(name) or work.held(root) or _stopped(g) or g.get("handoff") \
                or context.refreshing(root) or board.asks(root):
            continue
        if console.age(name) > 20 and console.snapshot(root, lines=1)["state"] == "idle" and not console.drafting(name) \
                and console.type_into(name, text):
            tell.pop(r)
            did = f"told {root.name} to carry on"
    rec["tell"] = tell
    # what runs now, and what is still to come back: the record a restart is read from
    if now - rec.get("at", 0) >= 60 or did:
        rec["running"] = sorted(set(back) | {r for r, p in on.items() if console.running(console.session_name(p))})
        rec["at"] = now
    if json.dumps(rec, indent=1) != was:            # written as it changes, not at every look
        board.home().mkdir(parents=True, exist_ok=True)
        _boot_path().write_text(json.dumps(rec, indent=1))
    return did


def tick_all():
    """Every project's console. One's trouble stops no other's, nor the rest of the watcher's round."""
    if board.restore_held():
        return
    from . import machine
    for step in (machine.tick, rebooted):     # the machine's own restart: parked first, then brought back
        try:
            step()
        except Exception:
            pass
    for p in board.projects():
        if p.exists():
            for check in (tick, frozen):
                try:
                    check(p)
                except Exception:
                    pass
