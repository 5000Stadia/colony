"""Pace new automatic turns when the subscription pool is spending ahead of its resets."""
import math
import secrets
import time

from . import board, carryon, conversing, pool, providers, tokens, turbo, usage
from .jsonfiles import read_dict

RUN_FOR = 6 * turbo.HOUR
ENGAGED = turbo.HOUR           # leave room for automatic follow-up turns after the person writes
PROJECT_MARGIN = 0.05
LOG = "throttle.jsonl"           # each hold as it began and ended, for the live reading


def _log(root, record):
    try:
        board.append(root, LOG, record)
    except OSError:
        pass


def week_pace(key, now):
    """The shared pressure and dollar rates from a week eligible for Throttle."""
    reading = usage.reading(key) or {}
    at = reading.get("at")
    week = (reading.get("windows") or {}).get("weekly") or {}
    used, reset = week.get("used"), week.get("resets_at")
    if used is None or not reset or not at or now - at > turbo.STALE or now >= reset:
        return None
    began = pool.began(key, now, resets=reset)
    if now - began[0] < turbo.DAY:
        return None
    if pace := pool.pressure(key, now, details=True):
        expected = turbo.expected(reset, now, began=began)
        return dict(pace, used=used, expected=expected, reset=reset,
                    **turbo.pace_hours(used, expected, *began, reset, now))


def unjudged_week(key, now):
    """A week Throttle doesn't judge still has room the pool can use, and counts in the pool's sums, though it adds
    no wait to a project's own figure. In its first day it counts at its pace since the reset as measured, the prior
    tempering it; past its reset before the next reading, or one the person resets early, as on pace. Left out, the
    pool was judged by the other week alone (a review, Dec 16)."""
    reading = usage.reading(key) or {}
    at = reading.get("at")
    week = (reading.get("windows") or {}).get("weekly") or {}
    used, reset = week.get("used"), week.get("resets_at")
    if used is None or not reset or not at or now - at > turbo.STALE:
        return None
    if now < reset and not pool.early(key, now) and (pace := pool.pressure(key, now, details=True)):
        return dict(pace, reset=reset)
    capacity = pool.holds(key, now)
    room, until = (100, reset + pool.WEEK) if now >= reset else (max(0, 100 - used), reset)
    if not capacity or not room or until <= now:
        return None
    rate = room * capacity / 100 / ((until - now) / turbo.HOUR)
    return dict(pressure=1.0, spend_rate=rate, room_rate=rate, reset=until)


def pool_pace(weeks, now):
    """The pool's pressure and whether it calls for pacing."""
    spend = sum(w["spend_rate"] for w in weeks.values())
    room = sum(w["room_rate"] for w in weeks.values())
    if not room:
        return None, spend > 0
    # Allow a small overshoot as the old line did. Weight the time left by each week's sustainable rate:
    # 1% near reset, rising to 5% with a full week left, when there is more time for the forecast to change.
    remaining = sum(w["room_rate"] * (w["reset"] - now) for w in weeks.values()) / room
    margin = .01 + .04 * min(1, remaining / pool.WEEK)
    pressure = spend / room
    return pressure, pressure > 1 + margin


def project_factor(spend, home, weeks):
    """A project's spend-weighted pressure. Work on an exempt week or one with room adds no wait."""
    total = sum(spend.values())
    shares = {key: cost / total for key, cost in spend.items()} if total else {home: 1}
    return sum(share * max(1, weeks.get(key, {}).get("pressure", 1)) for key, share in shares.items())


def path():
    return board.home() / "throttle.json"


def load():
    return read_dict(path())


def off_until(settings, now):
    until = settings.get("throttle_until", 0)
    return until if until > now else None


def enabled(settings, now):
    return settings.get("throttle_enabled", True) and not off_until(settings, now)


def project_enabled(root):
    return board.project_settings(root)[0]["throttle_enabled"]


def engaged(root, now):
    if carryon.talking(root, now, ENGAGED):
        return True
    last = conversing.said(root)
    return last is not None and now - last < ENGAGED


def _fresh(pace, now):
    return pace and now - pace["at"] <= turbo.FRESH and now < pace["reset"]


def project_status(root, state, settings, now):
    """Read a recorded cooldown. It expires at the deadline even between watcher checks."""
    hold = state.get("projects", {}).get(str(root))
    if (_fresh(hold, now) and "factor" in hold and hold.get("episode") and now < hold["lift_at"]
            and enabled(settings, now) and project_enabled(root) and not board.paused(root) and not engaged(root, now)):
        return hold


def reason(root, now=None):
    state = load()
    if str(root) in state.get("projects", {}):
        now = time.time() if now is None else now
        hold = project_status(root, state, board.registry()["settings"], now)
        if hold:
            return hold["reason"]
    return ""


def let_run(root, episode, now):
    """Release the submitted hold immediately and give the project six hours before pacing it again."""
    with board.board_lock("throttle"):
        state = load()
        scope = str(root)
        hold = state.get("projects", {}).get(scope)
        if not hold or episode != hold.get("episode") or now >= hold["lift_at"]:
            return False
        del state["projects"][scope]
        state.get("turns", {}).pop(scope, None)
        state.setdefault("run_until", {})[scope] = now + RUN_FOR
        board.save_json(path(), state)
        _log(root, {"type": "released", "episode": episode, "at": now,
                    "waited": round(now - hold["since"]), "by": "person"})
    return True


def _cooldown(pace, turn, old, now):
    """Keep the pace available for the next Stop hook, even when the project is ready to start."""
    if not turn:
        return pace
    started, ended = turn
    factor = pace["factor"]
    lift_at = pace["reset"] if factor is None else min(pace["reset"], ended + (factor - 1) * (ended - started))
    if lift_at <= now:
        return pace
    if _fresh(old, now) and old.get("episode") and now < old["lift_at"]:
        episode, since = old["episode"], old["since"]
    else:
        episode, since = secrets.token_hex(4), now
    return dict(pace, episode=episode, since=since, lift_at=lift_at,
                reason="Throttle is holding new automatic turns to keep the pool's spending on pace.")


def _log_change(root, old, new, now):
    old, new = old or {}, new or {}
    if old.get("episode") == new.get("episode"):
        return
    if old.get("episode"):
        _log(root, {"type": "released", "episode": old["episode"], "at": now,
                    "waited": round(min(now, old["lift_at"]) - old["since"]), "by": "check"})
    if new.get("episode"):
        _log(root, {"type": "held", "episode": new["episode"], "at": now, "lift_at": new["lift_at"],
                    "pool_pressure": new["pool_pressure"], "factor": new["factor"],
                    "weeks": {k: {"used": w["used"], "pressure": w["pressure"]} for k, w in new["weeks"].items()}})


def record_turn(root, started, ended):
    """An automatic turn earns a wait of (factor − 1) times its duration, starting at its end."""
    if not 0 < started < ended or engaged(root, started) or board.paused(root) or not project_enabled(root):
        return
    with board.board_lock("throttle"):
        if not enabled(board.registry()["settings"], ended):
            return
        state = load()
        scope = str(root)
        if state.get("run_until", {}).get(scope, 0) > started:
            return
        turns = state.setdefault("turns", {})
        if started <= turns.get(scope, (0, 0))[0]:
            return
        turns[scope] = (started, ended)
        projects = state.setdefault("projects", {})
        old = projects.get(scope)
        if _fresh(old, ended) and "factor" in old:
            pace = {k: v for k, v in old.items() if k not in ("episode", "since", "lift_at", "reason")}
            projects[scope] = _cooldown(pace, turns[scope], old, ended)
        board.save_json(path(), state)
        _log_change(root, old, projects.get(scope), ended)


def tick(now=None):
    """Refresh the shared pace once, then reprice any remaining waits against it."""
    now = time.time() if now is None else now
    reg = board.registry()
    roots = [root for root in board.projects(reg, adopt=False) if root.is_dir()]
    weeks, unjudged, paces = {}, {}, {}
    if enabled(reg["settings"], now):
        for key, provider in providers.PROVIDERS.items():
            if not providers.installed(provider):
                continue
            if pace := week_pace(key, now):
                weeks[key] = pace
            elif even := unjudged_week(key, now):
                unjudged[key] = even
    pressure, pacing = pool_pace({**unjudged, **weeks}, now)
    pacing = pacing and bool(weeks)
    if pacing:
        limited = usage.paused()
        spend = tokens.project_dollars(roots, now - turbo.DAY, now)
        reset = min(w["reset"] for w in weeks.values())
        shown = {key: dict(w, pressure=w["pressure"] if math.isfinite(w["pressure"]) else None)
                 for key, w in weeks.items()}
        for root in roots:
            try:
                if board.paused(root) or str(root) in limited or not project_enabled(root) or engaged(root, now):
                    continue
                home = providers.key(providers.of(root))
                factor = project_factor(spend.get(str(root), {}), home, weeks)
                if factor > 1 + PROJECT_MARGIN:
                    paces[str(root)] = dict(at=now, reset=reset, weeks=shown, pool_pressure=pressure,
                                            factor=factor if math.isfinite(factor) else None)
            except Exception as err:
                turbo.trouble(err)
    with board.board_lock("throttle"):
        state = load()
        previous = state.get("projects", {})
        grace = {root: until for root, until in state.get("run_until", {}).items() if until > now}
        tracked = {str(root) for root in roots}
        turns = {root: turn for root, turn in state.get("turns", {}).items()
                 if root in tracked and now - turn[1] < turbo.DAY}
        projects = {root: _cooldown(pace, turns.get(root), previous.get(root), now)
                    for root, pace in paces.items() if root not in grace}
        if projects or grace or turns or state:
            updated = dict(projects=projects, run_until=grace, turns=turns)
            if updated != state:
                board.save_json(path(), updated)
        for root in previous.keys() | projects.keys():
            _log_change(root, previous.get(root), projects.get(root), now)
