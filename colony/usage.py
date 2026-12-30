"""Each agent program's usage limits (its 5-hour and weekly windows), read without spending a token, and the
safe pause colony calls when one runs low, so no work is cut off mid-task by the limit itself: at the threshold (98% by default, the person's call; per project too) each
project on that program is told on its next turn, not woken, to wind down and tell the person where things stand
and their options; once the window resets, it is woken to carry on.

PROVIDER: Codex writes limits into its session files as it works. Claude Code reports them through its status
line (colony statusline) and in the event stream of helpers running without a console.
"""
import json
import os
import re
import threading
import time
from pathlib import Path

from . import board

WINDOWS = {300: "5-hour", 10080: "weekly"}
NAMES = {"five_hour": "5-hour", "seven_day": "weekly"}
RESUME_MARGIN = 2                         # percentage points; ignore rounding near the pause threshold
CREDIT_STOP = 99                          # % of a window at which a program that runs on, past its limit, on the person's
                                          # credits pauses its projects, whatever the safe pause: what they land finishes
                                          # inside the window. Codex did run on, drawing credits, at its weekly limit on
                                          # Oct 31 and Nov 13 to 19: work begun or landed at 100%. Credits stay unspent


def folder():
    return board.home() / "usage"


def _answered(path, size=1 << 20):
    """When a Claude Code conversation last had an answer from its model, by its transcript's end; None if none there."""
    try:
        with open(path, "rb") as fh:
            fh.seek(max(0, os.fstat(fh.fileno()).st_size - size))
            lines = fh.read().splitlines()
    except (OSError, TypeError):
        return None
    for raw in reversed(lines):
        if b'"assistant"' not in raw:
            continue
        try:
            event = json.loads(raw)
        except ValueError:
            continue
        if (isinstance(event, dict) and event.get("type") == "assistant"
                and (event.get("message") or {}).get("model") != "<synthetic>"):
            return _stamp(event.get("timestamp"))
    return None


def record_claude(payload, *, observed_at=None):
    """Claude Code's limits, from its status line or a timestamped helper event.

    PROVIDER: each console hands over the limits of its own last answer, so one idle for days still says what the week
    stood at then (Dec 6: 0, 26 and 36 from idle consoles between readings of 50, read as a cut, placed builds on the
    other program). A report counts as of its conversation's last change, and one older than the reading kept is
    passed over."""
    limits = payload.get("rate_limits") or {}
    windows = {NAMES[k]: {"used": v["used_percentage"], "resets_at": v["resets_at"]}
               for k, v in limits.items() if k in NAMES and v and v.get("used_percentage") is not None}
    if windows:
        now = time.time()
        if observed_at is not None:
            seen = min(observed_at, now)
        else:
            try:
                seen = min(Path(payload["transcript_path"]).stat().st_mtime, now)
            except (KeyError, TypeError, OSError):
                seen = now
        path = folder() / "claude.json"
        from . import pool
        with board.board_lock("claude-usage"):
            try:
                kept = json.loads(path.read_text())
                if seen < kept.get("seen", kept.get("at", 0)):
                    return
                previous = kept.get("windows") or {}
                # Dec 22: a prompt reaching a console idle since before the person's reset made its old 98 look newer
                # than the 0 just read. Dec 26: two idle consoles' files, touched with no new answer, put 10 and 22
                # between readings of 25, and every lead was told five times in four hours that the week was short,
                # then not. A leap up or any fall in the same window counts only from an answer given since.
                if observed_at is None and any(
                        n in previous and not 0 <= w["used"] - previous[n]["used"] < pool.RESET_DROP
                        and abs((w.get("resets_at") or 0) - (previous[n].get("resets_at") or 0)) <= 3600
                        for n, w in windows.items()):
                    answered = _answered(payload.get("transcript_path"))
                    if answered and answered < kept.get("seen", kept.get("at", 0)):
                        return
            except (OSError, ValueError, AttributeError, KeyError, TypeError):
                previous = {}
            # Typing into an idle console can give its last answer a new timestamp. A small
            # dip in the same exhausted window cannot restart paused projects or helpers.
            # Keep ordinary safe-pause thresholds and substantial manual resets independent.
            for name, old in previous.items():
                reset = old.get("resets_at")
                if observed_at is not None and name not in windows and reset and reset > now:
                    windows[name] = old  # a partial helper reading cannot clear a different window's hold
                if old.get("used") != 100 or not reset or reset <= now:
                    continue
                new = windows.get(name)
                if not new or (abs((new.get("resets_at") or reset) - reset) <= 3600
                               and 0 < 100 - new["used"] < pool.RESET_DROP):
                    windows[name] = old
            board.save_json(path, {"at": now, "seen": seen, "windows": windows, "raw": limits})


def codex_live():
    """Codex's limits asked of a running Codex server (no tokens), when one is up: fresh even while every console idles.
    Asked at most every half minute: every page shows them, and asking takes a moment."""
    key, t = str(board.home()), time.time()
    if key in _live and t - _live[key][0] < 30:
        return _live[key][1]
    got = _codex_live()
    _live[key] = (t, got)
    return got


_live = {}


def _codex_live():
    from . import codex_remote
    from .codex_rpc import Client, RPCError
    for home in sorted((h for h in board.codex_homes().glob("*") if h.is_dir()),
                       key=lambda h: h.stat().st_mtime, reverse=True):
        if not codex_remote.alive(home):
            continue
        try:
            with Client(codex_remote.socket_for(home), timeout=2) as client:
                limits = client.call("account/rateLimits/read", {}).get("rateLimits") or {}
        except (OSError, RPCError, ValueError):
            continue
        windows = {}
        for w in (limits.get("primary"), limits.get("secondary")):
            if w and WINDOWS.get(w.get("windowDurationMins")) and w.get("usedPercent") is not None:
                windows[WINDOWS[w["windowDurationMins"]]] = {"used": w["usedPercent"], "resets_at": w.get("resetsAt")}
        if windows:
            return {"at": time.time(), "windows": windows, "credits": _credits(limits.get("credits"))}
    return None


_files = {}


def codex(home=None):
    """Codex's limits, from the newest session file that reports them, across every Codex home colony runs (each
    project's own, and the person's): its rate limits are the account's, whichever home wrote them. Only each file's
    end is read, since sessions grow large. Across every home, looked for at most every half minute, as codex_live
    asks: a page asks three times, and each look dated every session file (4,700 of them, 2 s a look, Nov 29)."""
    if home:
        return _codex(home)
    key, t = str(board.home()), time.time()
    if key in _files and t - _files[key][0] < 30:
        return _files[key][1]
    got = _codex(None)
    _files[key] = (t, got)
    return got


def _codex(home):
    from .providers import get
    homes = [Path(home)] if home else [Path(get("codex").config_home()),
                                        *(h for h in board.codex_homes().glob("*") if h.is_dir())]
    files = [f for h in homes if (h / "sessions").exists() for f in (h / "sessions").glob("*/*/*/*.jsonl")]
    best = None
    for f in sorted(files, key=lambda f: f.stat().st_mtime, reverse=True)[:8]:
        try:
            with f.open("rb") as handle:
                handle.seek(max(0, f.stat().st_size - TAIL))
                lines = handle.read().decode(errors="replace").splitlines()
        except OSError:
            continue
        for line in reversed(lines):
            if '"rate_limits"' not in line:
                continue
            try:
                e = json.loads(line)
            except ValueError:
                continue
            found = _find(e, "rate_limits")
            if not isinstance(found, dict):
                continue
            windows = {}
            for w in (found.get("primary"), found.get("secondary")):
                if w and WINDOWS.get(w.get("window_minutes")) and w.get("used_percent") is not None:
                    windows[WINDOWS[w["window_minutes"]]] = {"used": w["used_percent"], "resets_at": w.get("resets_at")}
            if windows:
                # the report's own time, not its file's: a session written to lately can hold only an old report
                # (Nov 18: a file written that evening last reported on Nov 12, and Codex, spent, read as 0%)
                at = _stamp(e.get("timestamp")) or f.stat().st_mtime
                if not best or at > best["at"]:
                    best = {"at": at, "windows": windows, "credits": _credits(found.get("credits"))}
                break
    return best


def _credits(c):
    """Whether, past its limit, the program carries on on the person's credits: its report says they have some. PROVIDER:
    Codex reports {has_credits, balance} (its server: hasCredits), and on Oct 31 and Nov 13 to 19 it ran on, drawing
    them, with no question asked."""
    return bool(c.get("has_credits") or c.get("hasCredits")) if c else None


def on_credits(key):
    """Whether a program's latest report says it would run on, past its limit, on the person's credits."""
    return bool((reading(key) or {}).get("credits"))


def credits_setting():
    """Past a program's limit, where it would carry on on the person's credits: "stop" (colony pauses what runs there
    just short of it, each piece of work kept to carry on at the reset) or "use" (it carries on, drawing them). Their
    call, a setting since Nov 24; stop unless they say use."""
    return "use" if board.registry()["settings"].get("credits") == "use" else "stop"


def uses_credits(key):
    """Whether this program carries on past its limit on credits the person chose to use: 100% of a week is then no
    end to its work. A limit of theirs below 100 still holds."""
    return credits_setting() == "use" and on_credits(key)


def stops_short(key, now=None):
    """Whether colony stops a program's work short of its limit: past it, the program would run on the person's
    credits, they have set colony not to spend them, and no --full mark says they reset it right there."""
    return stop_point(key, now) == CREDIT_STOP


def stop_point(key, now=None, *, credits=None):
    """The share of a window at which a program's builds pause (hand.py): its credit stop where colony stops short of
    the person's credits; none where it carries on on them; else the limit itself, where the program stops them."""
    from . import pool
    if credits is None:
        credits = on_credits(key)
    if not credits:
        return 100
    return CREDIT_STOP if credits_setting() == "stop" and not pool.full(key, now) else None


def builds_stop(key, now=None, margin=0, *, report=None):
    """Why a program's builds pause now, in a few words, or None: a window at its stop point, not yet reset. margin:
    points below the point that still count, so a pause holds until a window falls clearly below it."""
    from . import providers
    now = time.time() if now is None else now
    report = reading(key) if report is None else report
    if not report:
        return None
    point = stop_point(key, now, credits=bool(report.get("credits")))
    if point is None:
        return None
    for window, v in report["windows"].items():
        used, resets = v.get("used"), v.get("resets_at")
        if used is not None and used >= point - margin and not (resets and resets <= now):
            return (f"{providers.get(key).label} is at {used:g}% of its {window} usage limit"
                    + (", and past its limit it would draw on the person's credits, which they have set colony not "
                       "to spend" if point == CREDIT_STOP else ""))
    return None


def _stamp(text):
    from datetime import datetime
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()
    except (AttributeError, ValueError):
        return None


TAIL = 1 << 20                              # bytes read from a session's end: its latest reports are there


def _find(x, key):
    if isinstance(x, dict):
        if key in x:
            return x[key]
        for v in x.values():
            got = _find(v, key)
            if got is not None:
                return got
    return None


def reading(key):
    """A program's latest report, as it was made: {at, windows}, or None."""
    if key == "claude":
        try:
            report = json.loads((folder() / "claude.json").read_text())
            # Dec 10: an idle console reprinted its 70% reading after 12 hours. Date it by the conversation
            # change recorded by the status line, so receipt of a reprint cannot make it fresh for turbo.
            return dict(report, at=report["seen"]) if "seen" in report else report
        except (OSError, ValueError):
            return None
    return (codex_live() or codex()) if key == "codex" else None


def read(key, raw=False):
    """A program's windows now: {name: {used, resets_at}}; a window past its reset reads as unused (raw: as
    last reported)."""
    got = reading(key)
    if not got:
        return {}
    if raw:
        return got["windows"]
    now = time.time()
    return {w: dict(v, used=0 if v.get("resets_at") and v["resets_at"] <= now else v["used"])
            for w, v in got["windows"].items()}


WEEKS_KEPT = 45 * 86400                   # how far back the record of each week's use reaches (R191: a job's week at its start)


def log_weeks(now=None):
    """At each usage check: each program's week, a line each time it moves (its use or its reset), so what a week
    stood at when a job began can be read later (R191; Codex's own helpers start with no hook to note it then)."""
    from . import providers
    now = time.time() if now is None else now
    path, kept = folder() / "weeks.jsonl", {}
    try:
        lines = [json.loads(x) for x in path.read_text().splitlines() if x.strip()]
    except (OSError, ValueError):
        lines = []
    for x in lines:
        kept[x.get("p")] = x
    new = []
    for key in providers.PROVIDERS:
        w = read(key, raw=True).get("weekly") or {}
        if w.get("used") is None:
            continue
        last = kept.get(key)
        if not last or last.get("used") != w["used"] or last.get("resets_at") != w.get("resets_at"):
            new.append({"p": key, "at": round(now), "used": w["used"], "resets_at": w.get("resets_at")})
    if not new and not (lines and lines[0].get("at", now) < now - WEEKS_KEPT - 86400):
        return new
    folder().mkdir(parents=True, exist_ok=True)
    keep = [x for x in lines if x.get("at", 0) >= now - WEEKS_KEPT] + new
    tmp = path.with_suffix(".tmp")
    tmp.write_text("".join(json.dumps(x) + "\n" for x in keep))
    tmp.replace(path)
    return new


def weeks_log():
    """The weeks' record, read: [{p, at, used, resets_at}], oldest first; None where there is none."""
    try:
        lines = (folder() / "weeks.jsonl").read_text().splitlines()
    except OSError:
        return None
    out = []
    for raw in lines:
        try:
            out.append(json.loads(raw))
        except ValueError:
            continue
    return out


def week_at(key, when, log=False):
    """A program's week as it stood at a time: (percent used, when it resets), from the last line before it; a week
    already past its reset then reads as unused. (None, None) where the record doesn't reach back that far. log: the
    record as weeks_log read it, for a caller asking of many times at once."""
    log = weeks_log() if log is False else log
    if log is None:
        return None, None
    best = None
    for x in log:
        if x.get("p") == key and x.get("at", 0) <= when:
            best = x
    if not best or when - best["at"] > 7 * 86400:
        return None, None
    resets = best.get("resets_at")
    return (0 if resets and resets <= when else best["used"]), resets


def session_threshold():
    """The share of a 5-hour session window at which projects pause: colony's safe_pause_session (99 by default, the
    person's call); None is off, leaving the window to the safe pause itself."""
    try:
        t = float(board.registry()["settings"].get("safe_pause_session") or 0)
    except (TypeError, ValueError):
        return None
    return t if 0 < t <= 100 else None


def limit(window, t):
    """The threshold a window pauses at: the safe pause's (the project's own, else colony's), a 5-hour window never
    later than the session's. Safe pause off is off for both: the person chose to keep going past the limit."""
    s = session_threshold() if window == "5-hour" else None
    return min(t, s) if t and s else t


def threshold(root=None):
    """The percentage of a window at which projects pause: the project's own, else colony's; None is off."""
    s = board.project_settings(root)[0] if root else board.registry()["settings"]
    try:
        t = float(s.get("safe_pause") or 0)
    except (TypeError, ValueError):
        return None
    return t if 0 < t <= 100 else None


def week_limits(root):
    """The week limits that hold for a project (R168): {program: percent} for each program it could build on, the
    share of that program's week past which it starts nothing new there. Its own for a program where it has one (off:
    none), else colony's. A project's agent can run another program's builds, so every usable program is counted."""
    from . import providers

    def kept(value):
        try:
            return board.week_shares(value or {})
        except ValueError:
            return {}
    own, everyone = kept(board.project_settings(root)[1].get("week_pause")), kept(board.registry()["settings"].get("week_pause"))
    out = {}
    for k, x in providers.PROVIDERS.items():
        n = own.get(k, own.get("*"))
        n = everyone.get(k, everyone.get("*")) if n is None else n
        if n and providers.usable(x) and not (n >= 100 and uses_credits(k)):
            out[k] = n
    return out


def weeks_past(limits, clock):
    """The weekly windows at their limit or past it, of the programs in limits ({program: percent}), named by
    program: {"codex weekly": {used, resets_at, program, limit}}."""
    out = {}
    for k, pct in limits.items():
        v = read(k, raw=True).get("weekly") or {}
        if v.get("used") is not None and v["used"] >= pct and not (v.get("resets_at") and v["resets_at"] <= clock):
            out[f"{k} weekly"] = dict(v, program=k, limit=pct)
    return out


def limits_line(root):
    """What a project's agent hears each turn while another program than its own is past its week limit: nothing
    new starts there, and its own program carries on. (Its own program past its limit pauses the project: check().)"""
    from . import pool, providers
    mine = providers.key(providers.of(root))
    now = time.time()
    preferred = pool.worker_priority(root, now)
    past = weeks_past({k: n for k, n in week_limits(root).items() if k not in (mine, preferred)}, now)
    line = " ".join(
        f"Week limit: {providers.PROVIDERS[v['program']].label} is past {v['limit']:g}% of its week, the limit the person "
        f"set (at {v['used']:g}%; it resets {when(v.get('resets_at'))}). Start nothing new on it until then: what is "
        "already running there finishes, and the rest of your work carries on here. Changing the limit is theirs."
        for v in past.values())
    if only := pool.workers_only(root, now):
        line += (f" New helpers may use only {providers.get(only).label} until 99%, reset or the deadline. "
                 "Start by tier. Wait if no comparable helper is available. Leave running workers and leads in place.")
    elif preferred:
        plan = pool.early_mark(preferred, now, expire=False)
        end = (f"Colony tracks the remaining resets through {when(plan['expires'])}."
               if plan and plan.get("expires") else
               "Ends when that week resets or reaches its limit." if pool.lean(now) else "Ends at 99%, reset or the deadline.")
        line += (f" Temporary instruction from the person: prefer {providers.get(preferred).label} for new helpers "
                 "where the tier is comparable and project settings allow. Keep the lead in place. Start by tier "
                 f"so Colony checks pins, exceptions and limits each time. {end}")
    return line.strip()


def over(key, pct):
    """The window of a program at or past pct, the one that resets last: (name, {used, resets_at}) or None."""
    hit = [(w, v) for w, v in read(key).items() if v["used"] >= pct]
    return max(hit, key=lambda x: x[1].get("resets_at") or 0) if hit else None


def when(ts):
    return time.strftime("%a %b %-d, %-I:%M %p", time.localtime(ts)) if ts else "when it resets"


def line(key):
    """A program's usage in a few words, for the board."""
    ws = read(key)
    return " · ".join(f"{w} {v['used']:g}%" + (f", resetting {when(v['resets_at'])}" if v["used"] and v.get("resets_at") else "")
                      for w, v in sorted(ws.items(), key=lambda x: x[0] != "weekly"))


def paused():
    try:
        return json.loads((folder() / "paused.json").read_text())
    except (OSError, ValueError):
        return {}


def turn_hold(root, *, key=None, now=None, person=False):
    """Why a new turn must wait. Only automatic turns wait for Throttle."""
    from . import providers, throttle
    clock = time.time() if now is None else now
    if not person and (why := throttle.reason(root, clock)):
        return why
    provider = providers.get(key) if key else providers.of(root)
    key = providers.key(provider)
    latest = reading(key) or {}
    held = paused().get(str(root), {})
    if held.get("provider") != key:
        held = {}
    credits = latest.get("credits")
    point = stop_point(key, clock, credits=bool(held.get("credits")) if credits is None else credits)
    if point is None:
        return ""
    saved = {w: v for w, v in (held.get("windows") or {}).items() if not v.get("program")}
    windows = saved | latest.get("windows", {})
    blocking = [(w, v) for w, v in windows.items() if v.get("used") is not None and v["used"] >= point
                and (not v.get("resets_at") or v["resets_at"] > clock)]
    if not blocking:
        return ""
    window, v = max(blocking, key=lambda entry: entry[1].get("resets_at") or float("inf"))
    why = f"{provider.label} is at {v['used']:g}% of its {window} usage limit"
    if point == CREDIT_STOP:
        why += " and Credits is set to Stop"
    return why + (f". Resets {when(v['resets_at'])}." if v.get("resets_at") else ". Waiting for a usage reset.")


def week_lifted(prov, week, held, latest):
    """Why a week pause ended before its week reset (a project, Nov 18: told the week had reset when the person had
    raised its limit): the limit raised above what is used, or the reading fallen below it."""
    used, before = latest.get('used'), max((v.get('limit') or 0) for v in held)
    if before and week > before:
        return (f"this project's week limit for {prov.label} is now {week:g}%, up from {before:g}%"
                + (f", above the {used:g}% used" if used is not None else ""))
    return (f"{prov.label}'s week reads {used:g}% used now, below this project's {week:g}% limit" if used is not None
            else f"{prov.label}'s week no longer reads past this project's {week:g}% limit")


LOOK_EVERY = 1800           # seconds between looks at a week that stands at its limit
_looks = {}                 # when each program was last asked


def _apart(look):
    threading.Thread(target=look, daemon=True).start()


def look_again(now=None, start=None):
    """Ask a program whose week stands at its limit, its last word half an hour old, where the week is now. Claude Code
    says so only with an answer, and with everything on it paused none comes: a week made larger (a bigger plan, a
    reset) would go unseen until the week's own end, the person's messages held with it. The programs asked."""
    from . import providers
    now = time.time() if now is None else now
    asked = []
    for key, prov in providers.PROVIDERS.items():
        if not providers.supplies(prov, "look"):
            continue
        report = reading(key) or {}
        week = report.get("windows", {}).get("weekly") or {}
        if ((week.get("used") or 0) < min(CREDIT_STOP, threshold() or 100) or (week.get("resets_at") or 0) <= now
                or now - max(report.get("at") or 0, _looks.get(key, 0)) < LOOK_EVERY):
            continue
        _looks[key] = now
        (start or _apart)(prov.look)
        asked.append(key)
    return asked


def check():
    """Pause at the threshold; resume after reset or a clear drop in every blocking window. Returns
    what changed, as (project, "paused"|"resumed")."""
    from . import pool, providers
    was, now, changed, checked = paused(), {}, [], {}
    roots = board.projects()
    clock = time.time()

    def reset(value):
        return bool(value.get('resets_at') and value['resets_at'] <= clock)

    for p in roots:
        if not p.exists():
            continue
        prov = providers.of(p)
        key, t = providers.key(prov), threshold(p)
        previous = was.get(str(p))
        held = (previous.get('windows') or {previous['window']: {'resets_at': previous.get('resets_at')}}
                if previous and previous['provider'] == key else {})
        raw = read(key, raw=True)
        spends = stops_short(key, clock)                   # past its limit it would draw the person's credits
        uses = not spends and uses_credits(key)

        def lim(window):
            x = limit(window, t)
            if spends:                                     # never at the limit itself, safe pause off or not
                return min(x, CREDIT_STOP) if x else CREDIT_STOP
            return None if uses and x and x >= 100 else x  # past it, it carries on on the credits they chose to use

        blocking = {w: v for w, v in raw.items() if lim(w) and not reset(v) and v['used'] >= lim(w)}
        week = week_limits(p).get(key)                     # its own program's week limit pauses it; another's doesn't
        blocking.update(weeks_past({key: week}, clock) if week else {})
        for window, saved in held.items():
            if saved.get('program'):                       # a program's week (week_pause): held until it resets
                latest = read(saved['program'], raw=True).get('weekly') or {}
                if saved['program'] == key and week and not reset(saved) and not reset(latest) and not (
                        latest.get('used') is not None and latest['used'] <= max(0, week - RESUME_MARGIN)):
                    blocking.setdefault(window, dict(saved, **latest))
                continue
            if not lim(window):
                continue
            latest = raw.get(window, {})
            # Missing telemetry or a missing reset timestamp is not evidence of a reset.
            if reset(saved) or reset(latest):
                continue
            if latest.get('used') is not None and latest['used'] <= max(0, lim(window) - RESUME_MARGIN):
                continue
            retained = dict(saved, **latest)
            retained['resets_at'] = latest.get('resets_at') or saved.get('resets_at')
            blocking.setdefault(window, retained)
        if blocking:
            window, v = max(blocking.items(), key=lambda x: x[1].get('resets_at') or 0)
            now[str(p)] = {"provider": key, "window": window, "resets_at": v.get("resets_at"),
                           "windows": blocking, "active": previous.get("active", True) if previous else True,
                           "since": (previous or {}).get("since", clock), "credits": spends,
                           **({"interrupted": True} if (previous or {}).get("interrupted") else {})}
        checked[p] = prov, key, t, spends, previous, held, raw, week, blocking

    spent_root, destination = next_spent(roots, now, clock)
    for p, (prov, key, t, spends, previous, held, raw, week, blocking) in checked.items():
        if blocking:
            window = now[str(p)]["window"]
            v = blocking[window]
            to = destination if p == spent_root else None
            word = move_word(prov, to, blocking) if to else stop_word(prov, window, v, spends)
            if to:
                now[str(p)]["moving"] = to          # the outgoing program still holds it until the move lands
                if (previous or {}).get("moving") != to:
                    board.add_note(p, None, word, author="colony", quiet=True)
            if previous and previous.get("moving") != to and word_path(p).exists():
                tell(p, word)
            if not previous or previous['provider'] != key:
                # Only a project at work is told to wind down, and later to carry on: one idle when the limit came is
                # held all the same (nothing starts it), but told nothing, so it isn't woken to say again that nothing
                # was running (the person, of EconomyHumboldt: "It just prompts it to repeat itself. Can we reserve
                # that feature only for active projects?")
                from . import console
                active = console.snapshot(p).get("state") == "working"
                now[str(p)]["active"] = active
                past = {w: x for w, x in blocking.items() if x.get('program')}
                if not to:
                    if past and len(blocking) == len(past):
                        # the person asked to be told: idle, it is woken to tell them where things stand
                        board.add_note(p, None, week_down(p, week, past), author="colony", quiet=active)
                    elif active:
                        board.add_note(p, None, wind_down(p, prov, window, v, spends), author="colony", quiet=True)
                if active:
                    tell(p, word)
                changed.append((p, "paused"))
            elif spends and not now[str(p)].get("interrupted") and (
                    any((x.get("used") or 0) >= 100 for x in blocking.values())
                    or now[str(p)]["active"] and clock - now[str(p)]["since"] >= GRACE) and stop_turn(p, prov):
                # at the limit itself any turn still at work is stopped, one at work since the pause began a few
                # minutes after its word to stop: its conversation is kept, and at the reset it is woken to carry on
                now[str(p)].update(interrupted=True, active=True)
                board.add_note(p, None, f"Colony stopped your turn: {prov.label} reached its usage limit with you still "
                               "at work, and past it, it would draw on the person's credits, which they have set "
                               "colony not to spend. Your conversation is kept, and so is everything you changed; what "
                               "was running at that moment was cut off. " +
                               (f"You'll carry on after the move to {providers.get(to).label}." if to else
                                "At the reset you're woken to carry on."),
                               author="colony", quiet=True)
        elif previous:
            turned = held and all(reset(v) or reset(raw.get(w, {})) for w, v in held.items())
            weekly = [v for v in held.values() if v.get('program')]
            why = (f"this project now uses {prov.label}" if previous['provider'] != key
                   else ("this project no longer pauses at a share of the week" if not week
                    else "the week it paused at has reset" if all(
                        reset(v) or reset(read(v['program'], raw=True).get('weekly') or {}) for v in weekly)
                    else week_lifted(prov, week, weekly, raw.get('weekly') or {})) if weekly
                   else "this project no longer pauses at a usage limit" if not t
                   else f"{prov.label}'s usage limit has reset" if turned
                   else f"{prov.label}'s blocking usage windows have reset or fallen below their pause thresholds")
            calm = any(n.get("kind") == "turbo-end" and not n["delivered_at"] for n in board.open_notes(p))
            tell(p, None)
            if previous.get("active", True):              # it was at work when the pause came: it carries on
                board.add_note(p, None, f"Safe pause over: {why}. Carry on where you stopped" + (
                    " (colony stopped your turn at the limit: check what was running then, and run it again if you "
                    "still need it)" if previous.get("interrupted") else "") + (
                    "; turbo is over, and its note says how to go on." if calm else "."),
                    author="colony", kind="resume")
            changed.append((p, "resumed"))
    if now != was:
        folder().mkdir(parents=True, exist_ok=True)
        (folder() / "paused.json").write_text(json.dumps(now))
    from . import hand
    hand.hold()                                        # builds pause at their program's stop, and carry on after it
    return changed


GRACE = 300                 # seconds an agent has, told to stop at a safe point short of the person's credits, before
                            # colony stops a turn still at work there (its conversation kept)


def word_path(root):
    return Path(root) / ".board" / "winding.json"


def tell(root, text):
    """Leave the word a working agent gets at its next shell command (waiting.py): the safe pause reaches it mid-turn,
    not only on its next turn (Nov 24: a turn running on reached the limit on the person's credits). None takes it."""
    path = word_path(root)
    if text is None:
        path.unlink(missing_ok=True)
        return
    import secrets
    path.write_text(json.dumps({"id": secrets.token_hex(4), "text": text}))


def stop_word(prov, window, v, spends):
    """The safe pause, said mid-turn: stop at a safe point now."""
    used = f"{v['used']:g}%" if v.get("used") is not None else "its limit"
    return ("Colony's safe pause: " + (f"{prov.label}'s week is at {used}, past this project's {v['limit']:g}% limit "
                                       "for it" if v.get("program") and v.get("limit") else
                                       f"{prov.label} is at {used} of its {window} usage limit")
            + (", and past its limit it would draw on the person's credits, which they have set colony not to spend"
               if spends else "") + ". Stop at a safe point now, mid-task if need be, so nothing is lost: this "
            "command was held back once, so run it again only if it saves or lands what's in flight (a commit, a "
            "merge). Start nothing new, and leave helpers running: colony pauses them at the limit and carries them "
            "on at the reset. Then end your turn with where things stand (done, half-done, next). Colony wakes you "
            f"at the reset, {when(v.get('resets_at'))}, to carry on"
            + ("; a turn still at work at the limit is stopped for you, its conversation kept." if spends else "."))


def stop_turn(root, prov):
    """Stop a console's turn still at work, keeping its conversation (the program's own interrupt): True if it was
    at work and was stopped."""
    from . import console
    try:
        if console.snapshot(root).get("state") != "working" or not prov.interrupt_keys:
            return False
        console.press(console.session_name(root), prov.interrupt_keys)
        return True
    except Exception:
        return False


# What a program prints when its limit stops a turn, and when it says the limit lifts. PROVIDER: Claude Code ("You've
# hit your session limit · resets 3:40pm (America/Los_Angeles)", or "… resets Aug 28, 4pm (…)"); Codex ("You've hit
# your usage limit. … try again at Sep 13th, 2026 9:15 AM.").
# The program wraps its own message at the window's width, its further lines indented ("… resets Nov\n     20, 3pm
# (America/Los_Angeles)", Nov 16): those lines are the message's too, read as one.
# the message on a line of its own, after its program's mark (⎿, ■): a copy quoted in a log or in code an agent shows
# is no limit
CUT = re.compile(r"^[ \t]*(?:[^\w\s\"'][ \t]*)?(?P<msg>You've hit your [A-Za-z0-9 .-]*limit\b[^\n]*(?:\n[ \t]{3,}(?![⎿❯●✻])[^\n]+)*)", re.M)
# A limit named by a window or kind is the program's; any other name is a model's own (Claude Code: "You've hit your
# Fable limit · resets Nov 20, 3pm (…)", Nov 16): that model is spent until it lifts, and the program's others still run.
KINDS = {"session", "usage", "weekly", "daily", "monthly", "monthly spend", "rate", "5-hour", "five-hour", "hourly",
         "spend", "credit", "token", "context", "request"}
NAMED = re.compile(r"You've hit your (?P<name>[A-Za-z0-9 .-]+?) limit\b")
SPENT_UNSAID = 86400        # a model's limit that names no time is tried again after a day
RESETS = re.compile(r"resets (?:(?P<day>[A-Z][a-z]{2} \d{1,2}), )?(?P<time>\d{1,2}(?::\d{2})?\s?[ap]m) \((?P<tz>[A-Za-z_/+-]+)\)")
AGAIN = re.compile(r"try again at (?P<when>[A-Z][a-z]{2} \d{1,2}(?:st|nd|rd|th)?, \d{4} \d{1,2}:\d{2} [AP]M)")


def time_zone(name):
    """The zone a limit's message names, also where its program printed it without the underscore (Claude Code shows
    America/Los_Angeles as America/LosAngeles, the underscore taken as emphasis); None where none matches."""
    from zoneinfo import ZoneInfo, available_timezones
    try:
        return ZoneInfo(name)
    except (KeyError, ValueError):
        pass
    bare = name.replace("_", "").lower()
    match = [z for z in available_timezones() if z.replace("_", "").lower() == bare]
    return ZoneInfo(match[0]) if len(match) == 1 else None


def lifts(text, seen):
    """When a limit's message says it lifts (a timestamp), or None if it doesn't say (a monthly spend limit)."""
    from datetime import datetime, timedelta
    if m := AGAIN.search(text):
        when = re.sub(r"(\d)(st|nd|rd|th),", r"\1,", m.group("when"))
        return datetime.strptime(when, "%b %d, %Y %I:%M %p").timestamp()
    if not (m := RESETS.search(text)):
        return None
    if not (zone := time_zone(m.group("tz"))):
        return None
    clock = m.group("time").replace(" ", "")
    hour = datetime.strptime(clock, "%I:%M%p" if ":" in clock else "%I%p").time()
    base = datetime.fromtimestamp(seen, zone)
    if m.group("day"):
        day = datetime.strptime(f"{m.group('day')} {base.year}", "%b %d %Y")
        at = datetime.combine(day.date(), hour, zone)
        if at.timestamp() < seen - 180 * 86400:
            at = at.replace(year=base.year + 1)
        return at.timestamp()
    at = datetime.combine(base.date(), hour, zone)
    return (at + timedelta(days=1) if at.timestamp() < seen - 60 else at).timestamp()


def limit_name(line):
    """The model a limit's message names ("Fable"), or None where it names a window or kind of limit."""
    m = NAMED.search(line or "")
    name = m.group("name").strip() if m else ""
    return name if name and name.lower() not in KINDS and not name.lower().endswith(tuple(" " + k for k in KINDS)) else None


def matches(name, model, label=""):
    """Whether a model a limit named is this model: its words, in order, in the model's id or name ("Fable" is
    claude-fable-5-2 and any later Fable; "Opus 5.5" is claude-opus-5-5), whatever the models to come."""
    words = re.findall(r"[a-z0-9]+", name.lower())
    if not words:
        return False
    # a name that ends on a version ("Opus 5") is that version, not a later one ("Opus 5.5")
    pattern = (r"(?<![a-z0-9])" + r"[^a-z0-9]+".join(map(re.escape, words))
               + (r"(?![a-z0-9]|[^a-z0-9][0-9])" if words[-1].isdigit() else r"(?![a-z])"))
    return any(re.search(pattern, t.lower()) for t in (model, label) if t)


def spent_store():
    try:
        return json.loads((folder() / "spent.json").read_text())
    except (OSError, ValueError):
        return {}


def spent(key, clock=None):
    """A program's models whose own limit is spent now: {model id: when it lifts}. Auto passes over them and picks
    the best of the rest; they come back as their limit lifts."""
    from . import providers
    clock = time.time() if clock is None else clock
    names = {n: v for n, v in (spent_store().get(key) or {}).items() if clock < v["until"]}
    if not names or key not in providers.PROVIDERS:
        return {}
    return {m: max(v["until"] for n, v in names.items() if matches(n, m, label))
            for m, label in providers.available(providers.PROVIDERS[key])
            if any(matches(n, m, label) for n in names)}


def own_weeks():
    """The models each program has named in a limit of their own, kept after it lifts: {program: {name: {first, last}}}."""
    try:
        return json.loads((folder() / "own-weeks.json").read_text())
    except (OSError, ValueError):
        return {}


def scarce(key):
    """A program's models with a week of their own, smaller than the program's (Fable inside Claude's): each was named
    once in a limit of its own. Auto keeps them for the roles at the top of the scale, consultants and the step-up
    helper, so the small week goes where intelligence counts most, not to everyday work. A model's id: its label."""
    from . import providers
    names = set((own_weeks().get(key) or {})) | set((spent_store().get(key) or {}))
    if not names or key not in providers.PROVIDERS:
        return {}
    return {m: label for m, label in providers.available(providers.PROVIDERS[key]) if any(matches(n, m, label) for n in names)}


def held(key, model, label=""):
    """What a model's own week held, in dollars at API prices, as measured the last time it ran out; None before."""
    seen = [v for n, v in (own_weeks().get(key) or {}).items() if v.get("dollars") and matches(n, model, label)]
    return max(seen, key=lambda v: v.get("last", 0))["dollars"] if seen else None


def _week_spend(key, name, clock):
    """What a program's models a limit named have spent since the program's week began (their own week turns over
    with it), in dollars at API prices; None without a reading of that week."""
    from . import pool, providers, tokens
    try:
        _, resets = pool.week(key)
        if not resets or resets <= clock:
            return None
        ids = [m for m, label in providers.available(providers.PROVIDERS[key]) if matches(name, m, label)]
        ids = [m for m in ids if not any(o != m and o in m for o in ids)]    # an id inside another counts once
        return sum(tokens.dollars(key, pool.began(key, clock)[0], clock, model=m) for m in ids) or None
    except Exception:
        return None


def mark_spent(key, name, until, clock):
    """Keep a model's own limit as spent, until it lifts; True where that changed what is spent. The model is kept
    as one with a week of its own (scarce) from then on, and as it runs out, what its week held: what it spent
    since the week began (each later run-out sharpens the estimate)."""
    store = spent_store()
    mine = {n: v for n, v in (store.get(key) or {}).items() if clock < v["until"]}
    own = own_weeks()
    seen = own.setdefault(key, {}).setdefault(name.lower(), {"first": clock})
    seen["last"] = clock
    if name.lower() not in mine:
        spend = _week_spend(key, name, clock)
        if spend:
            seen["dollars"] = round(spend, 2)
    folder().mkdir(parents=True, exist_ok=True)
    (folder() / "own-weeks.json").write_text(json.dumps(own))
    before = {n: v["until"] for n, v in mine.items()}
    known = mine.get(name.lower(), {}).get("until", 0)     # seen again without a time it can read: not sooner
    mine[name.lower()] = {"until": until or max(known, clock + SPENT_UNSAID), "at": clock}
    store[key] = mine
    folder().mkdir(parents=True, exist_ok=True)
    (folder() / "spent.json").write_text(json.dumps(store))
    return {n: v["until"] for n, v in mine.items()} != before


def lapsed(clock):
    """Drop model limits that have lifted; True where any did (Auto picks again, and the model comes back)."""
    store = spent_store()
    kept = {k: {n: v for n, v in m.items() if clock < v["until"]} for k, m in store.items()}
    if kept == store:
        return False
    own = own_weeks()                                   # what lifts still has a week of its own
    for k, m in store.items():
        for n, v in m.items():
            own.setdefault(k, {}).setdefault(n, {"first": v.get("at", clock), "last": v.get("at", clock)})
    (folder() / "own-weeks.json").write_text(json.dumps(own))
    (folder() / "spent.json").write_text(json.dumps(kept))
    return True


def repick(roots=()):
    """Auto picks again, as what is spent changed, and each project's helpers are written at their new tiers: a
    console then runs stale, and reloads into its conversation when idle (the watcher's reload)."""
    from . import bench, selection
    selection.reconcile()
    for p in roots or board.projects():
        if p.exists():
            bench.write_helpers(p)


def moved(root, key, clock):
    """Whether a project's agent now starts on a model that is not spent (Auto moved it, or the person's own
    choice is another); False where it would start on a spent one still."""
    from . import selection
    try:
        chosen = selection.main(root)
    except Exception:
        return False
    return bool(chosen) and chosen["model"] not in spent(key, clock)


def cut_off(screens=None, clock=None):
    """Agents a limit stopped mid-turn, outside any safe pause (it was off for them, or the limit came first): seen by
    the limit's message on their console, and woken once it lifts to carry on. Returns the projects woken."""
    from . import console
    clock = clock or time.time()
    path = folder() / "cut.json"
    try:
        was = json.loads(path.read_text())
    except (OSError, ValueError):
        was = {}
    from . import providers
    now, woken, pausing, changed = {}, [], paused(), set()
    if lapsed(clock):
        changed.add("*")
    for p in board.projects():
        if not p.exists():
            continue
        k, mine = str(p), was.get(str(p)) or {}
        name = console.session_name(p)
        # its whole scrollback, wrapped lines joined: each limit message is one more hit, however alike their words
        text = (screens or {}).get(k, "") if screens is not None else (console.history(name) if console.running(name) else "")
        hits = [" ".join(m.group("msg").split()) for m in CUT.finditer(text or "")]
        if k not in was or len(hits) < mine.get("n", 0):
            mine = {"n": len(hits)}                     # first seen, or a new console: what's there already is past
        if len(hits) > mine.get("n", 0):
            mine = {"n": len(hits)}
            name = limit_name(hits[-1])
            if name:                                    # a model's own: the program's others still run
                key = providers.key(providers.of(p))
                if mark_spent(key, name, lifts(hits[-1], clock), clock):
                    changed.add(key)
                mine.update(line=hits[-1], at=clock, model=name)
            elif k not in pausing:                      # a safe pause wakes its own projects
                mine.update(line=hits[-1], at=clock, until=lifts(hits[-1], clock))
        if mine.get("model"):
            mine = moving(p, mine, clock, changed) or {"n": mine["n"]}
        if mine.get("until") and clock >= mine["until"] + 60:
            board.add_note(p, None, f"A usage limit stopped you mid-work (it said: \"{mine['line']}\"). It has "
                           "lifted: carry on where you stopped.", author="colony", kind="resume")
            woken.append(p)
            mine = {"n": mine["n"]}
        if mine:
            now[k] = mine
    if changed:
        repick()                                        # a model's limit lifted, or one no project here met yet
    if now != was:
        folder().mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(now))
    return woken


def moving(p, mine, clock, changed):
    """A project a model's own limit stopped: Auto picks again (once a minute at most, where what is spent changed),
    then its console reloads onto the model it now starts on, when that is safe, and its agent is told to carry on.
    Where nothing else is open to it (its own choice is that model, or no other fits), it is woken as the limit lifts.
    Returns what is kept for it, or None once it is done."""
    from . import console, providers, work
    key = providers.key(providers.of(p))
    if changed:
        repick()
        changed.clear()
    name, nm = console.session_name(p), mine["model"]
    if not moved(p, key, clock):
        until = max(spent(key, clock).values(), default=None)
        return {"n": mine["n"], "line": mine["line"], "at": mine["at"], "until": until or clock + SPENT_UNSAID}
    if console.running(name) and console.stale(p, name):
        snap = console.snapshot(p, lines=1, name=name)
        if (snap["state"] != "idle" or console.drafting(name) or console.attached(name) or not console.room()
                or work.of(p, name=name).with_console):
            return mine                                 # its next free minute
        console.reload(p, name)
    chosen = __import__("colony.selection", fromlist=["main"]).main(p)
    board.add_note(p, None, f"{nm}'s own usage limit stopped you mid-work (it said: \"{mine['line']}\"). Colony's Auto "
                   f"now starts you on {chosen['model']}" + (f" at {chosen['effort']}" if chosen.get("effort") else "")
                   + f", the best model still open, until {nm} comes back, and your helpers likewise: carry on where you "
                   "stopped.", author="colony", kind="resume")
    return None


MOVE_INTERVAL = 7 * 86400  # time after any landed move before a lead can move by pace
WAIT_OUT = 6 * 3600        # a shorter hold is waited out in the current conversation
LASTING = 20               # points left before the destination would hold the project
SPENT_INTERVAL = 60
LEAD_WINDOW = 4 * 3600


def moves():
    """For each project, its last move and the reset of each week it left."""
    from .jsonfiles import read_dict
    return read_dict(folder() / "moves.json")


def remember(root, key, to, why, now=None):
    """Record a landed handoff and keep the weeks it has left."""
    from . import pool
    clock = time.time() if now is None else now
    until = pool.week(key)[1] or clock + pool.WEEK
    with board.board_lock("usage-moves"):
        kept = moves()
        record = kept.get(str(root), {})
        left = left_weeks(record)
        left = {k: reset for k, reset in left.items() if not pool.turned(k, reset, clock)}
        left[key] = until
        auto_at = clock if why == "pace" else record.get("auto_at")
        spent_at = clock if why == "spent" else record.get("spent_at")
        kept[str(root)] = {"from": key, "to": to, "at": clock, "why": why, "until": until,
                           "left": left, "auto_at": auto_at, "spent_at": spent_at}
        board.save_json(folder() / "moves.json", kept)


def left_weeks(record):
    """The older move file kept only the last outgoing week."""
    if "left" in record:
        return record["left"]
    if record.get("from"):
        from . import pool
        return {record["from"]: record.get("until") or record["at"] + pool.WEEK}
    return {}


def pace_move(root, now=None):
    """A lead's eligibility for a pace move. The shared choice and its timing are checked separately."""
    if str(root) in paused():
        return None, "the project is paused"
    return _automatic_move(root, now)


def elsewhere(root, hold, now=None):
    """A lead's destination and reason when its week holds it, or (None, reason)."""
    return _automatic_move(root, now, hold=hold)


def pressure_gap(key, other, now):
    from . import pool, providers, turbo
    label, destination = providers.get(key).label, providers.get(other).label
    for k in (key, other):
        at = (reading(k) or {}).get("at")
        if not at or now - at > turbo.STALE:
            return False, f"no recent reading for {providers.get(k).label}"
    home, away = pool.pressure(key, now), pool.pressure(other, now)
    if home is None or home <= 1:
        return False, f"{label}'s week is not on course to run out before reset"
    if pool.early(other, now):
        return True, f"{label}'s week is on course to run out (pressure {home:.2f}) and {destination} is marked for an early reset"
    if away is None or away >= 1:
        return False, f"{destination}'s week is not on course to leave room at reset"
    return True, (f"{label}'s week is on course to run out (pressure {home:.2f}) while "
                  f"{destination}'s has room ({away:.2f})")


def destination_margin(root, key, now):
    from . import pool
    used, _ = pool.week(key)
    cap = min(week_limits(root).get(key, 100), limit("weekly", threshold(root)) or 100,
              stop_point(key, now) or 100)
    return None if used is None else cap - used


def _automatic_move(root, now, *, hold=None):
    from . import pool, providers
    now = time.time() if now is None else now
    if board.paused(root):
        return None, "the project is paused"
    key = providers.key(providers.of(root))
    mode = board.program_mode(root)
    if mode != "auto":
        return None, f"pinned to {providers.get(mode).label}"

    other = next((k for k in providers.PROVIDERS if k != key), None)
    if other is None or other not in board.program_choices(root):
        return None, f"only {providers.get(key).label} can run this project here"
    label, destination = providers.get(key).label, providers.get(other).label
    record = moves().get(str(root), {})
    if not pool.turned(other, left_weeks(record).get(other), now):
        return None, f"the {destination} week it left has not reset"
    if hold is None:
        at = record.get("at", record.get("auto_at"))
        if at is not None and now - at < MOVE_INTERVAL:
            return None, "the lead moved in the last 7 days"
        gap, reason = pressure_gap(key, other, now)
        if not gap:
            return None, reason
    else:
        if hold.get("provider") != key:
            return None, f"{label}'s week no longer holds the project"
        blocking = hold.get("windows") or {hold.get("window"): hold}
        if any(w != "weekly" and not v.get("program") for w, v in blocking.items()):
            return None, "a shorter usage window also holds the project"
        ends = max(v.get("resets_at") or 0 for v in blocking.values())
        if ends and ends - now < WAIT_OUT:
            return None, f"{label}'s week resets soon"
        margin = destination_margin(root, other, now)
        if margin is None or margin < LASTING:
            return None, f"{destination} has fewer than {LASTING} points before it would hold the project"
        reason = f"{label}'s week holds the project and {destination} has room"
    shut = builds_stop(other, now)
    if not shut and hold is None:
        shut = pool._shut(root, other, now)
    shut = shut or pool.agent_room(other, root)
    if shut:
        return None, f"{destination}: {shut}"

    target, match = lead_match(root, other, automatic=True)
    return target, f"{reason}. {match}" if target else match


def lead_scores(source, mine, other, theirs):
    """Compare both launch pairs on one current index. Pins have no saved evidence and Auto's can age."""
    from . import bench, intelligence
    scores = {(p["family"], p["model"], p["effort"]): p["score"]
              for p in intelligence.candidates(bench.records(), bench.runnable())}
    return (scores.get((source, mine["model"], mine.get("effort"))),
            scores.get((other, theirs["model"], theirs.get("effort"))))


def lead_match(root, other, *, automatic=False, requested=None, level=False, person=False):
    """Check the main pick the destination will actually launch, including a Settings choice of Auto. level: it must
    score at least as high as this lead, with no allowance. person: they asked for this move, so its score is theirs
    to weigh and only a pick that can't launch turns it down."""
    from . import pool, providers, selection
    source = providers.key(providers.of(root))
    destination = providers.get(other).label
    pin = requested if requested is not None else board.project_settings(root)[1]
    if requested is None and pin.get("model") and not selection.concrete(other, pin):
        if automatic:
            return None, f"this project's chosen model runs on {providers.get(source).label}"
        pin = {}  # A hand move clears a project pin the destination cannot run.
    if not pin.get("model"):
        pin = selection.pin_of(None, "main", other)
    try:
        theirs = selection.resolve(other, "main", pin, root)
        if person:
            return other, "the person asked for this move"
        mine = selection.main(root)
        home, score = lead_scores(source, mine, other, theirs)
    except selection.Unavailable as err:
        return None, str(err)
    except (OSError, ValueError) as err:
        return None, f"could not read the main model choices and scores: {err}"
    if home is None or score is None:
        missing = mine if home is None else theirs
        effort = f" at {missing['effort']}" if missing.get("effort") else ""
        return None, f"no comparable Intelligence Index score for {missing['model']}{effort}"
    minimum = home if level else pool.crossing_score(home, mine.get("target"))
    if score < minimum:
        return None, f"{destination}'s main pick scores {score:g}, below {minimum:g}"
    return other, f"{destination}'s main pick scores {score:g} (needs {minimum:g})"


def go(root, to, why):
    """Queue a held-week move, or retry at the next usage check if a refresh is underway."""
    from . import context
    job = context.read(context.file(root)).get("job") or {}
    if (job.get("move_to") == to and job.get("phase") in context.LIVE + ("moving",)
            and (not job.get("automatic") or job.get("automatic_kind") == "spent")):
        return True
    try:
        context.move(root, to, automatic=why, automatic_kind="spent")
    except ValueError:
        return False
    return True


def awaiting_landing(roots, kind, now):
    """Reserve the next automatic slot while its destination is taking the handoff."""
    from . import context
    for root in roots:
        job = context.read(context.file(root)).get("job") or {}
        if ((job.get("landing") or {}).get("kind") == kind
                and now - (job.get("told_at") or job.get("moved_at") or job.get("asked", 0)) < context.TIMEOUT):
            return True
    return False


def last_spent():
    return max((r.get("spent_at") or (r.get("at") if r.get("why") == "spent" else 0) or 0
                for r in moves().values()), default=0)


def next_spent(roots, held, now):
    """Keep one spent-week handoff in flight, starting with the largest recent lead spend."""
    from . import context, jobs
    if now - last_spent() < SPENT_INTERVAL or (held and awaiting_landing(roots, "spent", now)):
        return None, None
    eligible = []
    for root in roots:
        hold = held.get(str(root))
        if not hold:
            continue
        to, why = elsewhere(root, hold, now)
        if not to:
            continue
        job = context.read(context.file(root)).get("job") or {}
        if (job.get("move_to") == to and job.get("automatic_kind") == "spent"
                and job.get("phase") in ("due", "requested", "ready", "moving")):
            return root, to
        eligible.append((root, to, why, hold["provider"]))
    if len(eligible) > 1:
        eligible.sort(key=lambda entry: (-(jobs.recent_lead_spend(entry[0], roots, entry[3], now - LEAD_WINDOW, now)
                                           or 0), str(entry[0])))
    for root, to, why, _ in eligible:
        if go(root, to, why):
            return root, to
    return None, None


def move_word(prov, to, blocking):
    """What the project hears when its week holds it and work can go on elsewhere."""
    from . import providers
    there = providers.get(to).label
    week = next((v for v in blocking.values() if v.get("program")), blocking.get("weekly", {}))
    why = (f"past {week['limit']:g}% of its week, the limit the person set" if week.get("limit")
           else f"at {week['used']:g}% of its week" if week.get("used") is not None else "held at its week limit")
    return (f"Week pause: {prov.label} is {why}. {there} has room, so colony moves you to {there} at your next break "
            "and your work goes on there. Let work already running finish, helpers included (don't cancel them). "
            "Commit what works, start nothing new here and end your turn. Colony carries over your work. "
            "Nothing for the person to decide.")


def week_down(root, pct, past):
    """What an agent is told when its own program's week passes its week limit: wind down as for the safe pause,
    and tell the person where each program stands; carrying on is theirs."""
    from . import providers
    weeks = "; ".join(f"{providers.PROVIDERS[k].label} {line(k) or 'not read'}" for k, x in providers.PROVIDERS.items()
                      if providers.usable(x))
    names = " and ".join(providers.PROVIDERS[v["program"]].label for v in past.values())
    return (f"Week pause: {names} {'is' if len(past) == 1 else 'are'} past {pct:g}% of the week, the limit the person set "
            f"({weeks}). Wind down now: let work already running finish, helpers included (don't "
            "cancel them), and take in what they hand back; commit what works so far (a clean point; the item stays in "
            "progress). Start nothing new. (Idle when it came: nothing to land.) Then end your turn by telling the person, briefly, where things stand (done, "
            "half-done, next) and where each program's week is, and wait for them: carrying on before the week resets "
            f"is theirs (colony settings --project {root.name} week_pause off, or a higher limit).")


def wind_down(root, prov, window, v, spends=False):
    """What an agent is told when its program's window passes the threshold. (Handing the project to a copy on the
    other program is gone since Nov 24: one agent to a project, the person's ask.)"""
    options = [f"wait for the reset, {when(v.get('resets_at'))}, when colony wakes this project to carry on",
               "keep going past the limit on their credits: colony settings credits use (for every project)" if spends
               else f"keep going past the limit: colony settings --project {root.name} safe_pause off"]
    return (f"Safe pause: {prov.label} is at {v['used']:g}% of its {window} usage limit, which resets "
            f"{when(v.get('resets_at'))}" + (", and past its limit it would draw on the person's credits, which they "
                                              "have set colony not to spend" if spends else "")
            + ". Wind down now, so nothing is cut off mid-task: there is a little room left, "
            "enough to land what's in flight, not to start more. Let work "
            "already running finish, helpers included (don't cancel them: one still running at the limit is paused "
            "and carried on at the reset, its work kept), and take in what they hand back; then commit "
            "what works so far (a clean point, not the item finished: the item stays in progress). Start nothing new: no new helpers or consultations. Then "
            "end your turn by telling the person, briefly, where things stand (done, half-done, next) and their "
            "options:\n" + "\n".join(f"  {i}. {o[0].upper() + o[1:]}" for i, o in enumerate(options, 1)))
