"""One opt-in trial for one provider week. A check is separate from ordinary Turbo work."""
import hashlib
import time
from collections import Counter
from pathlib import Path

from . import board, console, providers, usage
from .jsonfiles import read_dict


def path():
    return board.home() / "turbo-reminder.json"


def arm(key, now=None):
    from . import pool
    now = time.time() if now is None else now
    if key == "off":
        board.save_json(path(), dict(read_dict(path()), stopped=True))
        return
    if key not in providers.PROVIDERS or not providers.usable(providers.get(key)):
        raise ValueError("Choose an available program or off.")
    _, reset = pool.week(key)
    if not reset or reset <= now:
        raise ValueError("A current weekly reset is required.")
    board.save_json(path(), dict(program=key, reset=reset, start=pool.began(key, now)[0]))


def ident(trial, root):
    # The note itself is the receipt, even after a watcher restart or a Turbo off/on cycle.
    value = f"{trial['program']}:{int(trial['reset'])}:{Path(root).resolve()}"
    return "n" + hashlib.sha256(value.encode()).hexdigest()[:12]


def room(trial, state, now):
    from . import pool, turbo
    key, reset = trial.get("program"), trial.get("reset")
    if (trial.get("stopped") or key not in providers.PROVIDERS or not isinstance(reset, (int, float))
            or not 0 < reset - now <= turbo.STRETCH or not providers.usable(providers.get(key))):
        return False
    rec = turbo.active_pace(key, state, board.registry()["settings"], now)
    # Turbo can stay on after the forecast catches up. An early-reset mark alone doesn't qualify.
    if not rec or rec.get("hold") or rec.get("resets_at") != reset or board.restore_held():
        return False
    latest = turbo.judged(key, now)
    return (latest.get("on") and latest.get("resets_at") == reset
            and latest.get("forecast", 100) < 100 - turbo.margin(reset - now)
            and pool.began(key, now)[0] == trial.get("start"))


def eligible(root, key, snap, now):
    from . import carryon, context, lead, progress, turbo
    opts = turbo.options(root)
    if (providers.key(providers.of(root)) != key or not opts["turbo_enabled"] or not opts["turbo_deeper"]
            or turbo.wanted(root, opts) or turbo.said_nothing(root) or context.refreshing(root)
            or usage.turn_hold(root, key=key, now=now)):
        return False
    # Read current limits too. The project may have reached one since the watcher's pause pass.
    threshold = usage.threshold(root)
    week = usage.week_limits(root).get(key)
    if (any((limit := usage.limit(w, threshold)) and v["used"] >= limit for w, v in usage.read(key).items())
            or (week and usage.weeks_past({key: week}, now))):
        return False
    # No selected checkpoint allows a check for previous approvals. Every other hold still stands.
    group = lead.info(root)
    if (group["lead"] != str(Path(root).resolve()) or progress.reviews(root)
            or progress.hold(root, root) != "no bounded version selected"
            or not carryon.wanted(root, waits=[])):
        return False
    return not any(board.waiting_items(Path(member), snap if member == str(root) else None, shelved=True)
                   for member in group["members"])


def tick(state, roots, now):
    from . import turbo, work
    trial = read_dict(path())
    if not room(trial, state, now):
        return []
    key, done = trial["program"], []
    for root in roots:
        try:
            if providers.key(providers.of(root)) != key:
                continue
            snap = console.snapshot(root, lines=4)
            if (snap.get("asleep") or not turbo.ready(root, snap) or work.of(root, snap=snap).items or not turbo.settled(root)
                    or not eligible(root, key, snap, now)):
                continue
            nid = ident(trial, root)
            text = (f"{providers.get(key).label} has room before {usage.when(trial['reset'])}. "
                    "Check once for independent work already approved here that the queue missed. "
                    "Only start it if still allowed under this project's rules, provider choices and limits. "
                    "This grants no approval. Leave Later, holds and reviews alone. Keep the usual models and effort. "
                    f'Record the result with `colony noted {nid} "started ITEM"` after starting it, '
                    f'or `colony noted {nid} "none"` and stop. No follow-up needed.')
            with board.board_lock("turbo-reminder"):
                if trial != read_dict(path()) or any(n["id"] == nid for n in board.notes(root)):
                    continue
                board.add_note(root, None, text, author="colony", quiet=True, kind="turbo-check", ident=nid)
            if console.type_into(console.session_name(root), turbo.NUDGE):
                done.append((root, "checked for overlooked work"))
            else:
                turbo.withdraw(root, nid, "console no longer available")
        except Exception as err:
            turbo.trouble(err)
    return done


def deliverable(root, note):
    """A quiet note can outlive the idle moment, including across a pause or restart."""
    from . import turbo, work
    trial, now = read_dict(path()), time.time()
    try:
        if room(trial, turbo.load(), now) and ident(trial, root) == note["id"]:
            # The hook can already be inside its own foreground turn. Check background work separately.
            jobs = work.of(root)
            if jobs.clear_at_prompt and eligible(root, trial["program"], jobs.snap, now):
                return True
    except Exception as err:
        turbo.trouble(err)
    turbo.withdraw(root, note["id"], "the reminder no longer applies")
    return False


def report(now):
    trial = read_dict(path())
    if trial.get("program") not in providers.PROVIDERS or not trial.get("reset"):
        return ""
    counts = Counter()
    for root in board.projects():
        nid = ident(trial, root)
        for n in board.notes(root):
            if n["id"] != nid or n.get("kind") != "turbo-check":
                continue
            reply = (n.get("reply") or "").strip().lower()
            if not n["delivered_at"]:
                counts["withdrawn" if n["addressed_at"] else "pending"] += 1
            else:
                counts["started" if reply.startswith("started ") else "none" if reply == "none" else "unresolved"] += 1
    status = "ended" if trial.get("stopped") or now >= trial["reset"] else f"until {usage.when(trial['reset'])}"
    return (f"Reminder trial for {providers.get(trial['program']).label} ({status}) · "
            f"{counts['started']} reported starts, {counts['none']} empty checks, {counts['unresolved']} unresolved, "
            f"{counts['pending']} pending, {counts['withdrawn']} withdrawn")
