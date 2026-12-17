"""Hold new automatic turns while every week a project can work on would run out early.

Its holds live in throttle.json, never in usage/paused.json: those records also drive wind-down and can interrupt
work at a credit stop, while Throttle only waits between turns."""
import math
import secrets
import time

from . import board, carryon, conversing, pool, providers, tokens, turbo, usage
from .jsonfiles import read_dict

RUN_FOR = 6 * turbo.HOUR
ENGAGED = turbo.HOUR           # leave room for automatic follow-up turns after the person writes
ESTIMATE_STEP = 10 * 60
LOG = "throttle.jsonl"          # in each project's .board: each hold as it began and ended, for the live reading


def _log(root, record):
    try:
        board.append(root, LOG, record)
    except OSError:
        pass


def _forecast(key, now, used, reset, *, sample=None):
    left = (reset - now) / turbo.HOUR
    recent = left <= 24
    if sample is None:
        per_hour = turbo.rate(key, now) if recent else turbo.rate(key, now, turbo.DAY)
    else:
        per_hour = turbo.rate(key, now, turbo.RECENT if recent else turbo.DAY, sample=sample)
    if used < 100 and not per_hour:
        return None
    remaining = 0 if used >= 100 else (100 - used) / per_hour
    early, line = left - remaining, left / 24 + 1
    if early > line and not math.isclose(early, line, abs_tol=1e-9):
        return dict(runs_out=now + remaining * turbo.HOUR, early=early, line=line, recent=recent, per_hour=per_hour)


def over_line(key, now):
    """The forecast and line in hours for an over-pace week, or None."""
    reading = usage.reading(key) or {}
    week = (reading.get("windows") or {}).get("weekly") or {}
    used, reset = week.get("used"), week.get("resets_at")
    if used is None or not reset or not reading.get("at") or now - reading["at"] > turbo.STALE:
        return None
    if now >= reset or pool.early(key, now):
        return None
    began = pool.began(key, now, resets=reset)
    if now - began[0] < turbo.DAY:
        return None
    if forecast := _forecast(key, now, used, reset):
        return dict(forecast, used=used, expected=turbo.expected(reset, now, began=began, wait=0), reset=reset)


def lift_at(key, week, now):
    """When the week would have room with its use held flat and its rate window moving forward."""
    used, reset = week["used"], week["reset"]
    if used >= 100:
        return reset             # an exhausted week has no room until it resets
    since = (int(now) // turbo.HOUR) * turbo.HOUR - turbo.DAY
    sample = pool.holds(key, now), tokens.hourly_dollars(key, since, now)
    at = now + ESTIMATE_STEP
    while at < reset:
        if not _forecast(key, at, used, reset, sample=sample):
            return at
        at += ESTIMATE_STEP
    return reset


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
        return True              # direct console prompts, including ones the board did not type
    last = conversing.said(root)  # board messages and replies it hands to the console
    return last is not None and now - last < ENGAGED


def project_status(root, state, settings, now):
    """Read the watcher's hold without forecasting a week's pace."""
    hold = state.get("projects", {}).get(str(root))
    if (hold and now - hold["at"] <= turbo.FRESH and now < hold["reset"]
            and enabled(settings, now) and project_enabled(root) and not engaged(root, now)):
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
    """Release the submitted hold immediately and give the project six hours before a new check can hold it."""
    with board.board_lock("throttle"):
        state = load()
        scope = str(root)
        hold = state.get("projects", {}).get(scope)
        if not hold or episode != hold["episode"]:
            return False
        del state["projects"][scope]
        state.setdefault("run_until", {})[scope] = now + RUN_FOR
        board.save_json(path(), state)
    _log(root, {"type": "released", "episode": episode, "at": now, "waited": round(now - hold["since"]), "by": "person"})
    return True


def tick(now=None):
    """Check each program once. Keep hold episodes while the project stays held."""
    now = time.time() if now is None else now
    reg = board.registry()
    weeks, held = {}, {}
    if enabled(reg["settings"], now):
        weeks = {key: over_line(key, now) for key in providers.PROVIDERS}
    if any(weeks.values()):
        limited = usage.paused()
        for root in board.projects(reg, adopt=False):
            # one the person paused, or held at a usage limit, waits for that, not for Throttle: its band would
            # misname the hold (Dec 15: Turbo's band showed on a paused project the watcher was leaving be)
            if not root.is_dir() or board.paused(root) or str(root) in limited:
                continue
            try:
                home = providers.key(providers.of(root))
                if not weeks.get(home) or not project_enabled(root) or engaged(root, now):
                    continue
                alternatives = pool.helper_destinations(root, home, now)
                programs = (home, *alternatives)
                if all(weeks.get(key) for key in programs):
                    held[str(root)] = {key: weeks[key] for key in programs}
            except Exception as err:
                turbo.trouble(err)
    estimates = {key: lift_at(key, weeks[key], now) for key in {key for forecasts in held.values() for key in forecasts}}
    with board.board_lock("throttle"):
        state = load()
        previous = state.get("projects", {})
        grace = {root: until for root, until in state.get("run_until", {}).items() if until > now}
        projects = {}
        for root, forecasts in held.items():
            if root in grace:
                continue
            old = previous.get(root)
            if not old or now >= old["reset"] or now - old["at"] > turbo.FRESH:
                old = dict(episode=secrets.token_hex(4), since=now)
            names = " and ".join(providers.get(key).label for key in forecasts)
            reason = f"Throttle is holding new automatic turns. At this pace {names} would run out before the reset."
            projects[root] = dict(old, at=now, weeks=forecasts, reason=reason,
                                  lift_at=min(estimates[key] for key in forecasts),
                                  reset=min(w["reset"] for w in forecasts.values()))
        if projects or grace or state:
            updated = dict(projects=projects, run_until=grace)
            if updated != state:
                board.save_json(path(), updated)
    for root, hold in previous.items():
        if (projects.get(root) or {}).get("episode") != hold["episode"]:
            _log(root, {"type": "released", "episode": hold["episode"], "at": now,
                        "waited": round(now - hold["since"]), "by": "check"})
    for root, hold in projects.items():
        if (previous.get(root) or {}).get("episode") != hold["episode"]:
            _log(root, {"type": "held", "episode": hold["episode"], "at": now,
                        "weeks": {k: {"used": w["used"], "early": round(w["early"], 1), "line": round(w["line"], 1)}
                                  for k, w in hold["weeks"].items()}})
