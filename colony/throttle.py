"""Pace new automatic turns when the subscription pool is spending ahead of its resets."""
import math
import secrets
import time

from . import board, carryon, conversing, pool, providers, tokens, turbo, usage
from .jsonfiles import read_dict

RUN_FOR = 6 * turbo.HOUR
ENGAGED = turbo.HOUR           # leave room for automatic follow-up turns after the person writes
PROJECT_MARGIN = 0.05
INTERVAL = 60                   # the watcher's usage check, in seconds
LOG = "throttle.jsonl"           # each hold as it began and ended, for the live reading


def _log(root, record):
    try:
        board.append(root, LOG, record)
    except OSError:
        pass


def project_factor(spend, home, pressures):
    """A project's spend-weighted pressure. Work on an exempt week or one with room adds no wait."""
    total = sum(spend.values())
    shares = {key: cost / total for key, cost in spend.items()} if total else {home: 1}
    return sum(share * max(1, pressures.get(key, 1)) for key, share in shares.items() if share > 0)


def path():
    return board.home() / "throttle.json"


def load():
    return read_dict(path())


def off_until(settings, now):
    until = settings.get("throttle_until", 0)
    return until if until > now else None


def enabled(settings, now):
    return settings.get("throttle_enabled", True) and not off_until(settings, now)


def keeps_pace(key, settings):
    """Whether Throttle keeps this program's week on pace. One turned off is spent as it comes."""
    return settings.get("throttle_by", {}).get(key, True)


def project_enabled(root):
    return board.project_settings(root)[0]["throttle_enabled"]


def engaged(root, now):
    last = _last_message(root)
    return bool(last and now - last < ENGAGED)


def _last_message(root):
    return max(conversing.said(root) or 0, carryon.last_spoke(root))


def _fresh(pace, now):
    return pace and now - pace["at"] <= turbo.FRESH and now < pace["reset"]


def _holding(hold, now):
    # A cached pace expires. A wait already imposed needs a check, an override or the reset.
    return hold and hold.get("episode") and "blend" in hold and now < hold["reset"]


def project_status(root, state, settings, now):
    """The countdown estimates when the watcher can release an automatic turn."""
    hold = state.get("projects", {}).get(str(root))
    if (_holding(hold, now)
            and enabled(settings, now) and project_enabled(root) and not board.paused(root) and not engaged(root, now)):
        return dict(hold, checking=True) if now >= hold["lift_at"] else hold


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
        if not _holding(hold, now) or episode != hold["episode"]:
            return False
        del state["projects"][scope]
        state.get("turns", {}).pop(scope, None)
        state.setdefault("run_until", {})[scope] = now + RUN_FOR
        board.save_json(path(), state)
        _log(root, {"type": "released", "episode": episode, "at": now,
                    "waited": round(now - hold["since"]), "by": "person"})
    return True


def _deadlines(pace, turn, charge_from, replies, scanned):
    """When the project's work time and its metered spend each allow the next turn."""
    started, ended = turn
    rate, since = 0.0, {}
    for key, week in pace["weeks"].items():
        if (week.get("pressure") or 0) <= 1 or week["reset"] <= pace["at"]:
            continue
        rate += week["capacity"] * (1 - week["used"] / 100) / (week["reset"] - pace["at"])
        since[key] = max(charge_from, week["reset"] - week["period_hours"] * turbo.HOUR)

    # All providers show activity. Only spending on a pressured week since its reset earns a wait.
    events = [(at, value if at >= since.get(key, math.inf) else 0)
              for key, rows in replies.items() for at, value in rows if at >= charge_from]
    factor = pace["factor"]
    due, segment, last = started, started, None
    paid, cost = charge_from, 0.0
    covered = scanned is not None and scanned >= ended
    if covered:
        events.sort()
    for at, value in events:
        if covered and at <= ended:
            if last is not None and at - last > INTERVAL:
                # A turn can wait hours for a command. Keep a minute for the next reply.
                # Quiet time can clear earlier work, never prepay a later burst.
                resume = at - INTERVAL
                if last >= started:
                    due = max(due + (last - segment) * factor, resume)
                    segment = resume
                if rate:
                    paid = max(paid + cost / rate, resume)
                    cost = 0.0
            last = at
        cost += value                         # includes helper replies after the turn ended
    return due + (ended - segment) * factor, paid + (cost / rate if rate else 0)


def _cooldown(pace, turn, old, now, replies=None, *, scanned=None):
    """Keep the pace available for the next Stop hook, even when the project is ready to start."""
    if not turn:
        return pace
    started, ended = turn
    factor = pace["factor"]
    holding = _holding(old, now)
    # A native task completion can run the lead while Colony is holding its own starts.
    # Keep counting the same work until release, without carrying it into a conversation.
    charge_from = old.get("charge_from", started) if holding else started
    if pace.get("said", 0) >= charge_from:
        charge_from = started
        if pace["said"] >= started:
            replies = None
    lift_at = pace["reset"]
    if factor is not None:
        due, paid = _deadlines(pace, turn, charge_from, replies or {}, scanned)
        if paid > due:
            pace = dict(pace, measured=True, base_factor=factor, factor=(paid - charge_from) / (ended - charge_from))
        lift_at = min(lift_at, max(due, paid))
        if charge_from < started and (scanned is None or scanned < ended):
            # The follow-up's Stop hook can run before the ledger covers its replies.
            lift_at = min(pace["reset"], max(lift_at, old["lift_at"]))
    # Only the watcher releases an existing wait on elapsed time. Its ledger must cover
    # the estimated end, including work completed between the last scan and the countdown.
    if lift_at <= now and (not holding or (scanned is not None and scanned >= lift_at)):
        return pace
    if holding:
        episode, since = old["episode"], old["since"]
    else:
        episode, since = secrets.token_hex(4), now
    return dict(pace, episode=episode, since=since, lift_at=lift_at, charge_from=charge_from,
                reason="Throttle is holding new automatic turns to keep the pool's spending on pace.")


def _log_change(root, old, new, now):
    old, new = old or {}, new or {}
    if old.get("episode") == new.get("episode"):
        return
    if old.get("episode"):
        _log(root, {"type": "released", "episode": old["episode"], "at": now,
                    "waited": round(min(now, old["reset"]) - old["since"]), "by": "check"})
    if new.get("episode"):
        _log(root, {"type": "held", "episode": new["episode"], "at": now, "lift_at": new["lift_at"],
                    "blend": new["blend"], "tolerance": new["tolerance"], "factor": new["factor"],
                    "weeks": {k: {"used": w["used"], "position": w["position"], "pressure": w["pressure"]}
                              for k, w in new["weeks"].items()}})


def record_turn(root, started, ended):
    """Install the automatic turn's wait before its next continuation, then reprice on each tick."""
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
        if _fresh(old, ended) and "blend" in old:
            pace = {k: v for k, v in old.items() if k not in
                    ("episode", "since", "lift_at", "charge_from", "reason", "measured", "base_factor")}
            pace["factor"] = old.get("base_factor", old["factor"])
            replies = tokens.recent_spend(board.projects(board.registry(), adopt=False), ended)
            projects[scope] = _cooldown(pace, turns[scope], old, ended, replies.get(scope))
        board.save_json(path(), state)
        _log_change(root, old, projects.get(scope), ended)


def _weeks(settings, now):
    """The weeks Throttle keeps on pace, and the pressure on those it is slowing now."""
    weeks, pressures = {}, {}
    if enabled(settings, now):
        state = turbo.load()
        for key, provider in providers.PROVIDERS.items():
            if not keeps_pace(key, settings):
                continue
            if not providers.usable(provider) or not (week := pool.week_position(key, now)) or not week["capacity"]:
                continue
            if week["phase"] == "pool" and turbo.pushing(key, state, settings, now) and week["position"] >= 0:
                week.update(position=0, ahead_hours=0, pressure=1)
            weeks[key] = week
    blend, tolerance, hours = pool.blend(weeks.values())
    over = blend is not None and blend > tolerance
    for key, week in weeks.items():
        pool_pressure = (over and week["phase"] == "pool" and week["position"] > 0
                         and week["pressure"] is not None and week["pressure"] > 1)
        if week["early_hours"] is not None or pool_pressure:
            pressures[key] = week["pressure"]
    return weeks, pressures, blend, tolerance, hours


def slows(key, root, now):
    """Whether what Colony itself starts for this project on this program waits: Throttle is slowing its week. Such
    a run is no turn of the project's agent, so record_turn never sees it (Dec 30: an architect's readings, about a
    third of a point each, were most of a throttled week's use that afternoon)."""
    if not project_enabled(root) or load().get("run_until", {}).get(str(root), 0) > now:
        return False
    return key in _weeks(board.registry()["settings"], now)[1]


def tick(now=None):
    """Refresh the shared pace once, then reprice any remaining waits against it."""
    now = time.time() if now is None else now
    reg = board.registry()
    roots = [root for root in board.projects(reg, adopt=False) if root.is_dir()]
    paces, replies, scanned = {}, {}, 0
    weeks, pressures, blend, tolerance, hours = _weeks(reg["settings"], now)
    if pressures:
        limited = usage.paused()
        # Read the watermark first so a concurrent scan can't vouch for an older set of replies.
        scanned = tokens.scanned_through()
        spend = tokens.project_dollars(roots, now - turbo.DAY, now)
        replies = tokens.recent_spend(roots, now)
        reset = min(weeks[key]["reset"] for key in pressures)
        shown = {key: dict(w, pressure=pressures.get(key, 1) if math.isfinite(pressures.get(key, 1)) else None)
                 for key, w in weeks.items()}
        for root in roots:
            try:
                if board.paused(root) or str(root) in limited or not project_enabled(root) or engaged(root, now):
                    continue
                home = providers.key(providers.of(root))
                factor = project_factor(spend.get(str(root), {}), home, pressures)
                if factor > 1 + PROJECT_MARGIN:
                    paces[str(root)] = dict(at=now, reset=reset, weeks=shown, blend=blend, said=_last_message(root),
                                            tolerance=tolerance, tolerance_hours=hours,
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
        projects = {root: _cooldown(pace, turns.get(root), previous.get(root), now, replies.get(root), scanned=scanned)
                    for root, pace in paces.items() if root not in grace}
        if projects or grace or turns or state:
            updated = dict(projects=projects, run_until=grace, turns=turns)
            if updated != state:
                board.save_json(path(), updated)
        for root in previous.keys() | projects.keys():
            _log_change(root, previous.get(root), projects.get(root), now)
    from . import lead_moves
    lead_moves.choose(roots, pressures, now)
