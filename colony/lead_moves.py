"""Colony-wide selection of one lead to move when Throttle is holding a week."""
import time
from pathlib import Path

from . import board, providers, usage
from .jsonfiles import read_dict

GAP_FOR = 2 * 3600
BETWEEN_MOVES = 4 * 3600
RECENT_MESSAGE = 30 * 60


def path():
    return usage.folder() / "lead-moves.json"


def load():
    return read_dict(path())


def _sample(pressures, history, now):
    from . import pool, turbo
    gaps = {}
    why = "Throttle is not holding a program back"
    for key in pressures:
        other = next((k for k in providers.PROVIDERS if k != key), None)
        if other is None:
            continue
        gap, why = usage.pressure_gap(key, other, now)
        if not gap:
            continue
        resets = [pool.week(k)[1] for k in (key, other)]
        reading = (usage.reading(key) or {}).get("at")
        old = history.get(key) or {}
        continuous = old.get("resets") == resets and 0 <= now - old["at"] <= turbo.FRESH
        since = old["since"] if continuous else now
        first = old["first"] if continuous else reading
        gaps[key] = dict(since=since, at=now, resets=resets, first=first, sustained=(
            now - since >= GAP_FOR and reading is not None and first is not None and reading > first))
        why = "the pressure gap has not held across two hours of readings"
    return gaps, why


def choose(roots, pressures, now):
    """Keep a selected lead until it lands or ceases to qualify. Measure the next wait from landing."""
    from . import jobs
    previous = load()
    state = dict(previous)
    gaps, why = _sample(pressures, state.get("gaps", {}), now)
    state["gaps"] = gaps
    eligible = {key for key, gap in gaps.items() if gap["sustained"]}
    last = max((r.get("auto_at") or 0 for r in usage.moves().values()), default=0)
    old = state.pop("choice", {})
    root = Path(old["root"]) if old else None
    if now - last < BETWEEN_MOVES:
        why = "four hours have not passed since the last pace move landed"
    elif eligible and usage.awaiting_landing(roots, "pace", now):
        why = "the previous lead has not received its handoff yet"
    elif eligible:
        if root in roots and old["from"] in eligible and providers.key(providers.of(root)) == old["from"]:
            to, _ = usage.pace_move(root, now)
            if to == old["to"]:
                state["choice"] = old
        if "choice" not in state:
            candidates, reasons = [], []
            for root in roots:
                key = providers.key(providers.of(root))
                if key not in eligible:
                    continue
                spend = jobs.recent_lead_spend(root, roots, key, now - usage.LEAD_WINDOW, now)
                if spend is None:
                    continue
                to, reason = usage.pace_move(root, now)
                if to:
                    candidates.append((spend, str(root), key, to, reason))
                else:
                    reasons.append(f"{board.name_of(root)}: {reason}")
            if candidates:
                spend, root, key, to, reason = min(candidates, key=lambda c: (-c[0], c[1]))
                state["choice"] = {"root": root, "to": to, "reason": reason, "spend": spend, "from": key}
            elif reasons:
                why = "; ".join(reasons)
            else:
                why = "no lead on a held program was active in the last four hours"
    state["why"] = "" if state.get("choice") else why
    if state != previous:
        board.save_json(path(), state)


def selected(root, now):
    """The choice is usable only while the watcher has kept the pressure gap current."""
    from . import turbo
    state = load()
    choice = state.get("choice") or {}
    gap = state.get("gaps", {}).get(choice.get("from"), {})
    if (choice.get("root") == str(root) and gap.get("sustained") and now - gap["at"] <= turbo.FRESH
            and choice["from"] == providers.key(providers.of(root))):
        return choice
    return {}


def homeward(root, now):
    """The way back for a lead Colony moved off a week that ran short (R364): once that week has turned over, where its
    program's lead scores at least as high as this one's and has room. The person's own moves stand."""
    from . import pool
    record = usage.moves().get(str(root)) or {}
    home, key = record.get("from"), providers.key(providers.of(root))
    if (record.get("why") not in ("spent", "pace") or record.get("to") != key or home not in providers.PROVIDERS
            or board.paused(root) or str(root) in usage.paused() or board.program_mode(root) != "auto"
            or home not in board.program_choices(root)
            or not pool.turned(home, usage.left_weeks(record).get(home), now)
            or pool.agent_room(home, root) or usage.builds_stop(home, now)):
        return {}
    to, why = usage.lead_match(root, home, automatic=True, level=True)
    return {"to": to, "from": key, "reason": f"{providers.get(home).label}'s week has reset. {why}"} if to else {}


def bad_times(root, key, to, now, *, name=None):
    """All the reasons the chosen pace move should wait, for dispatch, landing and Turbo."""
    from . import context, conversing, pool, work
    reasons = []
    working = work.of(root, name=name, now=now)
    if working.handed_jobs:
        reasons.append("a helper job is still running")
    if behind := working.behind:
        reasons.append(f"work is still running in the console ({behind})")
    said = conversing.said(root)
    try:
        s = context.session(root)
        if s and s["provider"] == key:
            said = max(said or 0, context.transcript(s).get("person_at") or 0)
    except (OSError, ValueError, KeyError):
        pass
    if said and now - said < RECENT_MESSAGE:
        reasons.append("the person wrote to the project in the last 30 minutes")
    _, reset = pool.week(key)
    if reset and 0 < reset - now <= usage.WAIT_OUT:
        reasons.append(f"{providers.get(key).label}'s week resets within six hours")
    margin = usage.destination_margin(root, to, now)
    if margin is not None and margin < usage.LASTING:
        reasons.append(f"{providers.get(to).label} has fewer than {usage.LASTING} points before it would hold the project")
    return reasons


def report(now=None):
    from . import context
    now = time.time() if now is None else now
    state = load()
    choice = state.get("choice") or {}
    root = Path(choice["root"]) if choice else None
    if root is None or not selected(root, now):
        return f"Next lead to move: none ({state.get('why') or 'waiting for a current Throttle check'})."
    job = context.read(context.file(root)).get("job") or {}
    waits = bad_times(root, choice["from"], choice["to"], now)
    if not waits and job.get("move_to") == choice["to"] and job.get("automatic_kind") == "pace":
        waiting = job.get("waiting") if job.get("phase") in ("due", "requested", "ready") else None
        if waiting:
            waits.append(waiting)
    return (f"Next lead to move: {board.name_of(root)}, because {choice['reason']} "
            f"and its lead spent the most in the last four hours (about ${choice['spend']:.2f} at API prices)."
            + (" Waiting: " + "; ".join(waits) + "." if waits else ""))
