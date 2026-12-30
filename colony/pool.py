"""The person's subscriptions as one pool (R169): a project's helper runs on whichever program does its tier best for
what it costs of that program's week, and the week's pace.

Both subscriptions are paid either way, so what a task costs is the share of its program's week it takes, not its
dollars: a pair's price per task (Artificial Analysis, at API prices) over what a whole week of that program holds at
the same prices. What a week holds is measured here, from every session's tokens since the week began (tokens.py)
against the percent of it used: on Nov 17 Claude's held about $3,000 of work and Codex's about $680, so Codex, far
cheaper per task in dollars, was not the cheaper by its week. A week that would run out before its reset weighs
dearer, one that would leave room unused cheaper (nearly free in its last minutes), so both are used nearly whole by
their resets, and neither runs out early.

Only work that starts afresh anyway crosses: a helper rebuilds its context whichever program runs it (measured: about
40% of a build helper's run goes before its first edit, on either), so its program costs no extra handoff. A
project's agent stays with its program during its work, with its conversation and cache. All four helper tiers compare the gap from expected
weekly use when requested. The weekly price breaks ties.

This is the one place a build's program is chosen (R183): a project starts its builds by colony's tier names and
picks no program itself. Room is kept on each week for second opinions until its last day; there the week is used
whole, short only of running out early by turbo's forecast (R182). A program that runs on, past its limit, on the
person's credits gets no new helper past 98% of its week, so what runs there lands inside it.

Where the person will reset a program's week as soon as it is used up (colony turbo --early: a reset of their own to
use), that week is as good as at its end: it weighs nearly nothing, nothing is kept back on it, and it has priority until a
reading shows the reset, subject to expiring capacity and explicit helper preferences.
"""
import json
import math
import time

from . import board, providers
from .jsonfiles import read_dict

CROSS = ("routine", "step-up", "chores", "rote")
RESERVE = 90                        # percent of a week past which no helper goes to that program, until its last day:
                                    # consultations keep it
FLOOR = 10                          # percent of a week used before what it holds is estimated afresh
WEEK = 7 * 24 * 3600
SMOOTH = 5                          # prior points at even pace, to temper the first days' measured rate
LAST_DAY_RECENT = True              # use the recent rate on a week's last day
NEARLY_EVEN = 2                     # points between weeks' pace gaps within which a helper goes by price (gate
                                    # ga4b409c0): readings come in whole points, so a smaller gap says little
JUDGE_AFTER = 3600                  # let the first hour settle, then use the pool's ordinary tolerance
CEILING = 98                        # percent of a week past which no helper goes to a program that, past its limit, runs
                                    # on the person's credits: what it runs lands below usage.CREDIT_STOP and the limit
ENDING = 0.01                       # how dear a week the person resets once it is used up weighs: nearly nothing
SETTLE = 3600                       # how long a drop in a week's use stands unanswered before it counts as a cut
RESET_DROP = 10                     # points a week's use must fall below its mark to show the person's reset: a reset
                                    # starts it near 0, and readings from two sources can differ by a few points


def _path():
    return board.home() / "usage" / "holds.json"


def _load():
    try:
        return json.loads(_path().read_text())
    except (OSError, ValueError):
        return {}


def week(key):
    """A program's week now: (percent used, when it resets), or (None, None) without a reading."""
    from . import usage
    w = usage.read(key).get("weekly") or {}
    return w.get("used"), w.get("resets_at")


def began(key, now=None, resets=None):
    """When a program's week began and its use then, (time, percent): its reset less a week, unless the program cut
    the week back since (a reading RESET_DROP points or more below the one before, its reset unchanged): then that
    reading, and a model with a week of its own inside it starts again with it. On Nov 28 Claude's week fell from 59%
    to 10% at 2:41 PM, Fable's own week reset with it, and counted from the week's start Fable's spend before the cut
    shut the person's conversations out of a week that had spent $4. A drop counts once the next reading agrees or
    none has gone back on it for an hour: on Dec 6 one reading of Claude's week came as 0% between 43% and 44%,
    counted as a cut it put the week's whole worth at $77, and every helper went to Codex while Claude's week was
    marked to be used up. (None, None) without a reading. resets: of a week other than this one, by when it reset."""
    from . import usage
    resets = resets or week(key)[1]
    if not resets:
        return None, None
    start, now = (resets - WEEK, 0), now or time.time()
    try:
        lines = (usage.folder() / "weeks.jsonl").read_text().splitlines()
    except OSError:
        return start
    prev = pending = None
    for raw in lines:
        try:
            x = json.loads(raw)
        except ValueError:
            continue
        if x.get("p") != key or not isinstance(x.get("used"), (int, float)):
            continue
        same = abs((x.get("resets_at") or 0) - resets) <= 3600 and start[0] < x.get("at", 0) <= now
        if pending and same:
            low, high = pending
            if x["used"] <= high["used"] - RESET_DROP:          # the next reading agrees: the week was cut back
                start = (low["at"], low["used"])
            pending, prev = None, x                             # else back where it was: the low one was a misreading
            continue
        if same and prev and abs((prev.get("resets_at") or 0) - resets) <= 3600 and x["used"] <= prev["used"] - RESET_DROP:
            pending = (x, prev)
            continue
        prev = x
    if pending and now - pending[0]["at"] >= SETTLE:            # a drop no reading has gone back on for an hour stands
        start = (pending[0]["at"], pending[0]["used"])
    return start


def _early_path():
    return board.home() / "usage" / "early.json"


def _early_marks():
    return read_dict(_early_path())


def turned(key, until, now=None):
    """Whether a program's week that was to reset at `until` is over: that time has passed, or a reading shows the
    week after it (the person reset it early, so its reset moved on by over an hour, the early mark's evidence too).
    Dec 18: two leads left Codex at 99% a minute before the person reset it, and the old reset still barred their way
    back for four days."""
    now = time.time() if now is None else now
    if not until or until <= now:
        return True
    resets = week(key)[1]
    return bool(resets and resets > until + 3600)


def _early_reset(key, mark, now):
    used, resets = week(key)
    if used is None:
        return False
    previous = mark.get("resets_at")
    if previous and ((resets and resets > previous + 3600) or (previous <= now and not mark.get("notice"))):
        return True
    if resets and resets <= now:
        return False                  # a posted prompt waits for evidence of reset, not the clock alone
    # A dip has to hold before it counts. Compare also with the reading that prompted a reset.
    high = max(mark.get("used", 0), mark.get("notice_used", 0))
    return used < high - RESET_DROP and (began(key, now)[0] or 0) >= mark.get("at", now)


def _refill(key, mark, now, resets):
    """None within a week, False on scheduled renewal, True on a manual refill."""
    previous = mark["resets_at"]
    if resets > previous + 3600:
        return providers.get(key).reset_restarts_week and resets - WEEK < previous - 60
    # began waits for confirmation and dates the first low reading. One false zero
    # cannot end a preference or spend a reset, nor can one refill spend two.
    start, base = began(key, now, resets)
    if start > max(mark["at"], resets - WEEK) and base <= RESET_DROP:
        return True


def _recommend(expires, resets, now):
    """Choose once, at entry or renewal. Use the same units as holds, counting only projects."""
    from . import tokens, turbo
    roots = board.projects(adopt=False)
    capacities = [holds(k, now) for k, p in providers.PROVIDERS.items() if providers.usable(p)]
    spend = tokens.project_dollars(roots, now - WEEK, now)
    spent = sum(sum(row.values()) for row in spend.values())
    # A partial ledger from a new installation is not evidence of a quiet week.
    history = tokens.load().get("models", {})
    if (not capacities or not all(capacities) or not spent
            or not any(int(hour.split("|", 1)[0]) <= now - WEEK + turbo.DAY for hour in history)):
        return False, "Too little history to estimate this week’s work."
    capacity = sum(capacities)
    share = round(100 * spent / capacity)
    why = f"Another seven days like the last would take about {share}% of all the programs' weeks together."
    if spent > capacity:
        return True, why
    if expires < resets:
        waiting = any(root.exists() and not board.paused(root) and turbo.free(root, []) for root in roots)
        return waiting, why + (" A reset expires this week and approved work is waiting." if waiting else
                               " A reset expires this week, but no approved work is waiting.")
    return False, why


def _plan(used, resets, now, remaining, expires):
    use, why = _recommend(expires, resets, now)
    return dict(at=now, used=used, resets_at=resets, full=False, remaining=remaining, expires=expires,
                use=use, why=why)


def _current_early(key, mark, now):
    """Advance one refill on evidence from the provider. A normal weekly renewal costs no reset."""
    if not mark or not mark.get("expires"):
        return None if mark and _early_reset(key, mark, now) else mark
    if now >= mark["expires"]:
        return None
    used, resets = week(key)
    if used is None or not resets or resets <= now:
        return mark
    spent = _refill(key, mark, now, resets)
    if spent is None:
        return mark
    remaining = mark["remaining"] - int(spent)
    if remaining:
        return _plan(used, resets, now, remaining, mark["expires"])


def early(key, now=None):
    """Whether this program has a manual reset to use."""
    return bool(early_mark(key, now))


def early_mark(key, now=None, *, expire=True):
    """Only an active mark affects routing, Turbo or credits. Older plans were all active."""
    now = time.time() if now is None else now
    mark = reset_plan(key, now, expire=expire)
    if mark and mark.get("use", True) and (not mark.get("expires") or mark["resets_at"] > now):
        return mark


def reset_plan(key, now=None, *, expire=False):
    """Pages can project the current plan without writing it or dismissing a reminder."""
    now = time.time() if now is None else now
    old = _early_marks().get(key)
    mark = _current_early(key, old, now)
    if mark != old and expire and board.PERSONS_LOOK.get():
        with board.board_lock("early-weeks"):
            marks = _early_marks()
            if marks.get(key) != old:
                return _current_early(key, marks.get(key), now)
            _replace_early(marks, key, mark)
    return mark


def reset_pace(key, mark, now, used=None):
    """Pace to reach 100% once per refill. A fixed week must also fit the last allowance
    by renewal. With a rolling reset the final allowance gets its own full week.
    Keep the marker anchored to the plan, but reprice the work left on every reading."""
    if not mark or not mark.get("use", True) or not mark.get("expires") or mark["expires"] <= now:
        return None
    if used is None:
        used = week(key)[0]
    if used is None or mark["resets_at"] <= now:
        return None
    expires, renewal = mark["expires"], mark["resets_at"]
    # New choices commit one reset at a time. Preserve an older plan's pace until its first renewal.
    required = 100 if "use" in mark else 100 * mark["remaining"]
    if "use" in mark:
        expires = min(expires, renewal)
    finish = not providers.get(key).reset_restarts_week and expires <= renewal
    def rate(at, spent):
        redeem = (required - spent) / (expires - at)
        finish_week = ((required if finish else 0) + 100 - spent) / (renewal - at)
        return max(0, redeem, finish_week)

    target = rate(mark["at"], mark["used"])
    expected = min(100, mark["used"] + target * max(0, now - mark["at"]))
    live = rate(now, used)
    return dict(expected=expected, ahead_hours=(used - expected) / (target * 3600) if target else 0,
                points=max(0, required - used), finish=finish, hourly=live * 3600,
                next_at=now + max(0, 100 - used) / live if live else now)


def full(key, now=None):
    """Whether a week marked early runs to its very limit (colony turbo --early PROGRAM --full): the person watches
    and resets it right there, and takes what crosses it on their credits (Nov 24, their call). Unmarked, a program
    that runs on credits past its limit stops short of it."""
    if not early(key, now):
        return False
    return bool((_early_marks().get(key) or {}).get("full"))


def _replace_early(marks, key, mark):
    old = marks.pop(key, {})
    if old.get("notice"):
        board.dismiss_notice(old["notice"], by="colony")
    if mark:
        marks[key] = mark
    board.save_json(_early_path(), marks)


def mark_early(key, on=True, now=None, full=False, *, count=1, expires=None):
    """Record held resets with a deadline, mark this week for an immediate reset without one, or clear it."""
    with board.board_lock("early-weeks"):
        mark = None
        if on:
            used, resets = week(key)
            if used is None:
                raise ValueError(f"no reading of {providers.get(key).label}'s week yet")
            now = time.time() if now is None else now
            mark = dict(at=now, used=used, resets_at=resets, full=full)
            if expires is not None:
                if not resets or resets <= now:
                    raise ValueError("Wait for a current weekly reading before planning resets.")
                if not math.isfinite(expires) or expires <= now:
                    raise ValueError("Choose a reset deadline in the future.")
                if not isinstance(count, int) or not 1 <= count <= 999:
                    raise ValueError("Enter a whole number of resets from 1 to 999.")
                mark = _plan(used, resets, now, count, expires)
        _replace_early(_early_marks(), key, mark)


def choose_reset(key, use, at, now=None):
    """A button refers to one plan in one week. Never apply an old notice to a later week."""
    now = time.time() if now is None else now
    with board.board_lock("early-weeks"):
        marks = _early_marks()
        mark = _current_early(key, marks.get(key), now)
        if not mark or not mark.get("expires") or mark["resets_at"] <= now or str(mark["at"]) != str(at):
            raise ValueError("This reset plan has changed. Check Usage for the current week.")
        if use != mark.get("use", True):
            mark = dict(mark, use=use)
            mark.pop("notice", None)
            mark.pop("notice_used", None)
            _replace_early(marks, key, mark)


def remind_early(now=None):
    """Report the actual weekly limit, or the earlier cutoff for helpers drawing paid credits."""
    from . import usage
    now = time.time() if now is None else now
    if not _early_marks():
        return
    with board.board_lock("early-weeks"):
        marks = _early_marks()
        for key, mark in list(marks.items()):
            current = _current_early(key, mark, now)
            if current != mark:
                _replace_early(marks, key, current)
                if not current:
                    continue
                mark = current
            if mark.get("notice") or not mark.get("use", True):
                continue
            report = usage.reading(key) or {}
            window = report.get("windows", {}).get("weekly") or {}
            used, resets = window.get("used"), window.get("resets_at")
            if used is None or (resets and resets <= now):
                continue
            # Use the mark already under lock. Calling full() here can try to expire it under the same lock.
            short = report.get("credits") and not mark.get("full") and usage.credits_setting() == "stop"
            if used >= (CEILING if short else 100):
                message = f"{providers.get(key).label} has used {used:g}% of its weekly allowance."
                if used < 100:
                    message += " New helpers pause here to avoid paid credits."
                if resets:
                    message += f" The scheduled reset is {usage.when(resets)}."
                if mark.get("expires"):
                    message += (f" Use a reset with {providers.get(key).label} by {usage.when(mark['expires'])}."
                                f" {mark['remaining']} left. Colony will pick up the refill automatically.")
                mark["notice"] = board.notice(message, early_reset=key)
                mark["notice_used"] = used
                board.save_json(_early_path(), marks)


def _routing_path():
    return board.home() / "usage" / "routing.json"


def _at_limit(key, used, now):
    from . import usage
    return (used is not None and not usage.uses_credits(key)
            and (used >= 100 or (used >= CEILING and usage.stops_short(key, now))))


def set_lean(key, now=None):
    """Prefer one program for new helpers until its weekly limit or renewal."""
    from . import turbo, usage
    now = time.time() if now is None else now
    with board.board_lock("routing-weeks"):
        state = read_dict(_routing_path())
        state.pop("lean", None)
        if key != "auto":
            if key not in providers.PROVIDERS or not providers.usable(providers.get(key)):
                raise ValueError(f"Program {key!r} is not available.")
            used, resets = week(key)
            if (used is None or not resets or resets <= now
                    or now - ((usage.reading(key) or {}).get("at") or 0) > turbo.STALE):
                raise ValueError("Wait for a current weekly reading before choosing this program.")
            if _at_limit(key, used, now):
                raise ValueError("This program has reached its weekly limit.")
            state["lean"] = dict(program=key, at=now, resets_at=resets)
            state.setdefault("weeks", {}).setdefault(key, dict(at=now, resets_at=resets))
        board.save_json(_routing_path(), state)
        return state.get("lean")


def _ended(key, mark, now, resets):
    return turned(key, mark["resets_at"], now) or (resets and _refill(key, mark, now, resets) is not None)


def lean(now=None):
    """Routing can see a renewal before the monitor. Leave it evidence for the weekly notice."""
    now = time.time() if now is None else now
    mark = read_dict(_routing_path()).get("lean")
    if not mark or mark["program"] not in providers.PROVIDERS:
        return None
    key = mark["program"]
    used, resets = week(key)
    if _ended(key, mark, now, resets):
        return None
    if not _at_limit(key, used, now):
        return mark
    # Reaching the limit is final even if the next reading is lower.
    if board.PERSONS_LOOK.get():
        with board.board_lock("routing-weeks"):
            state = read_dict(_routing_path())
            if state.get("lean") == mark:
                state.pop("lean")
                board.save_json(_routing_path(), state)


def weekly_notices(now=None):
    """Remember the first observed week silently. Announce each new window once, with its next date."""
    from . import usage
    now = time.time() if now is None else now
    with board.board_lock("routing-weeks"):
        state = read_dict(_routing_path())
        weeks = state.setdefault("weeks", {})
        for key, prov in providers.PROVIDERS.items():
            if not providers.usable(prov):
                continue
            used, resets = week(key)
            if used is None or not resets or resets <= now:
                continue
            old = weeks.get(key)
            mark = state.get("lean")
            leaning = mark and mark["program"] == key
            if old and _refill(key, old, now, resets) is None:
                if leaning and _at_limit(key, used, now):
                    state.pop("lean")
                    board.save_json(_routing_path(), state)
                continue
            if old:
                message = f"{prov.label} started a new week. The next reset is {usage.when(resets)}."
                if leaning and _ended(key, mark, now, resets):
                    state.pop("lean")
                    message += " New helpers are back on Auto."
                plan = reset_plan(key, now, expire=True)
                action = {}
                if plan and plan.get("expires"):
                    use = plan.get("use", True)
                    choice = "using one this week" if use else "keeping it this week"
                    count = plan["remaining"]
                    message += (f" You have {count} reset{'s' if count != 1 else ''} until {usage.when(plan['expires'])}. "
                                f"{plan.get('why', '')} Colony suggests {choice}. You redeem resets with {prov.label}.")
                    action = dict(plan_at=plan["at"], suggested_use=use)
                board.notice(message, early_reset=key, **action)
            weeks[key] = dict(at=now, resets_at=resets)
            board.save_json(_routing_path(), state)


def _priorities_path():
    return board.home() / "usage" / "nest-priorities.json"


def _priorities():
    try:
        return json.loads(_priorities_path().read_text())
    except (OSError, ValueError):
        return {}


def prefer_nest(name, key, until=None, now=None, *, all_tiers=False, only=False, replace=(), why=""):
    """Set or clear a temporary provider preference for a single nest."""
    from . import bench, nest
    if name not in nest.nests():
        raise ValueError(f"No nest named {name!r}.")
    if only and not all_tiers:
        raise ValueError("Use --only with --all-tiers.")
    if (replace and not all_tiers) or (all_tiers and key == "off"):
        raise ValueError("Use project exceptions only with a temporary all-tier preference.")
    if replace and not why.strip():
        raise ValueError("Give the person's authorization for project exceptions with --why.")
    mark = None
    if key != "off":
        clock = time.time() if now is None else now
        if key not in providers.PROVIDERS or not providers.usable(providers.get(key)):
            raise ValueError(f"Program {key!r} is not available.")
        if until is None or until <= clock:
            raise ValueError("Give a future end time for the nest's preference.")
        used, resets = week(key)
        if used is None or not resets:
            raise ValueError(f"No reading of {providers.get(key).label}'s week yet.")
        mark = dict(program=key, used=used, resets_at=resets, until=min(until, resets), at=clock)
        if all_tiers:
            if used >= 99 or mark["until"] <= clock:
                raise ValueError("No room left before the helper cutoff or reset.")
            mark.update(all_tiers=True, exceptions={}, why=why.strip())
            if only:
                mark["only"] = True
            for root in replace:
                if nest.nest_of(root) != name:
                    raise ValueError(f"{root.name} is outside {name}.")
                # Only this project's existing choices. A later edit always wins.
                own = board.project_settings(root)[1]
                mark["exceptions"][str(root)] = dict(pins=bench.plan(root), limit=own.get("week_pause"))
    with board.board_lock("nest-priorities"):
        marks = _priorities()
        if mark:
            marks[name] = mark
        else:
            marks.pop(name, None)
        board.save_json(_priorities_path(), marks)
    return mark


def _preference(root, now=None):
    """Return the live instruction. Retire an exhausted mark even if a later reading dips."""
    from . import nest
    marks = _priorities()
    if not marks:
        return None
    name = nest.nest_of(root)
    mark = marks.get(name)
    if not mark:
        return None
    clock = time.time() if now is None else now
    key = mark["program"]
    used, resets = week(key)
    moved = resets and resets > mark["resets_at"] + 3600
    # Dec 10: one 0% report could erase a preference set at 70%. Require the same confirmation as an early reset.
    cut = (mark.get("at") is not None and used is not None and used <= mark["used"] - RESET_DROP
           and (began(key, clock, resets)[0] or 0) >= mark["at"])
    reached = mark.get("all_tiers") and used is not None and used >= 99
    if clock < mark["until"] and not (moved or cut or reached):
        return name, mark
    with board.board_lock("nest-priorities"):
        current = _priorities()
        if current.get(name) == mark:
            current.pop(name)
            board.save_json(_priorities_path(), current)
    return None


def priority(root, now=None):
    active = _preference(root, now)
    return (active[0], active[1]["program"]) if active else None


def workers_only(root, now=None):
    """The sole permitted program for new helpers during an explicit restricted window."""
    active = _preference(root, now)
    return active[1]["program"] if active and active[1].get("only") else None


def worker_priority(root, now=None, *, tier=None):
    """A nest instruction comes first, then the lean, then the most urgent active reset."""
    from . import selection, turbo, usage
    now = time.time() if now is None else now
    active = _preference(root, now)
    if not active:
        lean_mark = lean(now)
        marks = _early_marks()
        if not lean_mark and not marks:
            return None
        if tier and (selection.pin_of(root, tier) or {}).get("model"):
            return None

        def eligible(key):
            return (now - ((usage.reading(key) or {}).get("at") or 0) <= turbo.STALE
                    and providers.usable(providers.get(key)) and not _limited(root, key)
                    and not kept(key, now) and not usage.builds_stop(key, now))

        if lean_mark and eligible(lean_mark["program"]):
            return lean_mark["program"]
        plans = {}
        for key, stored in marks.items():
            if key not in providers.PROVIDERS or not stored.get("expires"):
                continue
            mark = _current_early(key, stored, now)
            pace = reset_pace(key, mark, now)
            if pace and eligible(key):
                plans[key] = (pace["hourly"], -mark["expires"])
        return max(plans, key=plans.get, default=None)
    if not active[1].get("all_tiers"):
        return None
    mark = active[1]
    key = mark["program"]
    if now - ((usage.reading(key) or {}).get("at") or 0) > turbo.STALE:
        return None
    exception = mark["exceptions"].get(str(root), {})
    if tier:
        pin = selection.pin_of(root, tier)
        if pin and pin.get("model") and pin != exception.get("pins", {}).get(tier):
            return None
    if _limited(root, key):
        own = board.project_settings(root)[1].get("week_pause")
        if not own or own != exception.get("limit"):
            return None
        global_limits = board.week_shares(board.registry()["settings"].get("week_pause") or {})
        cap = global_limits.get(key, global_limits.get("*"))
        if cap and (week(key)[0] or 0) >= cap:
            return None
    if not providers.usable(providers.get(key)) or kept(key, now) or usage.builds_stop(key, now):
        return None
    return key


def _capacity_start(since, resets):
    # Dec 10: a 2:41 PM cut counted the whole 2 PM bucket, including a costly run before the cut.
    # The hourly ledger cannot split that bucket. Omit the partial cut hour from the capacity fit.
    return math.ceil(since / 3600) * 3600 if since > resets - WEEK else since


def holds(key, now=None):
    """What a program's whole week holds, in dollars at API prices: what it has spent since its week began over the
    percent used. Kept as last estimated while too little of the week is used to tell; None before any estimate.
    It saves each estimate, so a what-if run that stands in for `week` stands in for this too."""
    from . import tokens
    now = now or time.time()
    used, resets = week(key)
    saved = _load()
    # Dec 10: a 44% reading without a reset time had no week baseline to subtract.
    since, base = began(key, now, resets)
    if used and since is not None and resets and resets > now and used - base >= FLOOR:
        spent = tokens.dollars(key, _capacity_start(since, resets), now)
        if spent > 0:
            saved[key] = {"dollars": round(spent * 100 / (used - base), 2), "at": now, "used": used}
            _path().parent.mkdir(parents=True, exist_ok=True)
            _path().write_text(json.dumps(saved))
    return (saved.get(key) or {}).get("dollars")


def refit(write=False, now=None):
    """R203, after a change of cache prices: the dollars kept fitted to the old ones (what a program's week holds, holds.json; what a
    model's own week held at a run-out, usage's own-weeks.json), fitted again in today's prices from the ledger's
    counts behind them. Each is fitted from the counts afresh, not scaled, so a second run changes nothing. One whose
    counts the ledger no longer holds (it keeps tokens.KEEP), or whose week can't be told, is left, and says why.
    write: save what changed; else only say it. [(file, what, before, after or None, why)]."""
    from . import tokens, usage
    now = now or time.time()
    state = tokens.load()
    ledger, kept_from = state.get("models", {}), state.get("looked", now) - tokens.KEEP    # older hours are dropped

    def spend(key, since, until, name=None):
        out = 0.0
        for k, v in ledger.items():
            hour, prog, model = k.split("|", 2)
            if prog == key and int(hour) + 3600 > since and int(hour) <= until and (not name or usage.matches(name, model)):
                out += tokens.price(prog, model, v)
        return out

    def covered(key, since):
        return int(since) // 3600 * 3600 >= kept_from

    rows, saved = [], _load()
    for key, v in saved.items():
        what, before, (used, resets) = f"what {key}'s week holds", v.get("dollars"), week(key)
        since, base = began(key, v.get("at"))
        if not (resets and resets - WEEK <= v.get("at", 0) < resets and since is not None):
            rows.append(("holds.json", what, before, None, "estimated in an earlier week: the next estimate replaces it"))
        elif v.get("used", 0) - base < FLOOR:
            rows.append(("holds.json", what, before, None, "too little of the week used then to estimate"))
        elif not covered(key, since):
            rows.append(("holds.json", what, before, None, "the ledger no longer holds the start of its week"))
        else:
            after = round(spend(key, _capacity_start(since, resets), v["at"]) * 100 / (v["used"] - base), 2)
            rows.append(("holds.json", what, before, after, "from the ledger, its week to the estimate"))
            v["dollars"] = after
    own = usage.own_weeks()
    readings = []
    try:
        for raw in (usage.folder() / "weeks.jsonl").read_text().splitlines():
            try:
                readings.append(json.loads(raw))
            except ValueError:
                pass
    except OSError:
        pass
    for key, names in own.items():
        for name, v in names.items():
            if not v.get("dollars"):
                continue
            what, last = f"what {key}'s {name} week held", v.get("last", 0)
            resets = next((x.get("resets_at") for x in readings if x.get("p") == key and x.get("resets_at")
                           and x["resets_at"] - WEEK <= last < x["resets_at"]), None)
            since = began(key, last, resets)[0] if resets else None
            if since is None:
                rows.append(("own-weeks.json", what, v["dollars"], None, "no reading of the program's week then"))
            elif not covered(key, since):
                rows.append(("own-weeks.json", what, v["dollars"], None, "the ledger no longer holds the start of its week"))
            else:
                after = round(spend(key, since, last, name), 2)
                rows.append(("own-weeks.json", what, v["dollars"], after, "from the ledger, its week to the run-out"))
                v["dollars"] = after
    if write:
        if any(r[0] == "holds.json" and r[3] is not None for r in rows):
            _path().write_text(json.dumps(saved))
        if any(r[0] == "own-weeks.json" and r[3] is not None for r in rows):
            (usage.folder() / "own-weeks.json").write_text(json.dumps(own))
    return rows


def _last_day_pressure(key, now, used, left):
    """The last-day routing exception. A week's recent work can change when its busiest projects move away."""
    from . import turbo
    if LAST_DAY_RECENT and left <= turbo.STRETCH and (per_hour := turbo.rate(key, now)) is not None:
        per_hour = max(0, per_hour)
        course = per_hour * left / turbo.HOUR
        margin = turbo.margin(left)
        # A week with no room to leave costs at least the margin a build needs.
        weight = ENDING if used + course < 100 - margin else max(course, margin) / max(100 - used, 0.5)
        return weight, per_hour


def pressure(key, now=None, *, details=False):
    """Projected use before reset divided by room left, at the average pace since reset or cut.

    The 5-point prior adds the same amount of work and time at even pace, so crossing 1 still means crossing
    expected use. The last-day exception keeps work on a week that has room to lose after its load moves away
    (Nov 26). After reset and before the next reading, routing reads an even week (Dec 1). Early-reset weeks
    are cheap for routing and exempt from Throttle. Details include the recent rate when it sets the pressure."""
    from . import turbo
    now = now or time.time()
    used, resets = week(key)
    if used is None or not resets:
        return None
    recent_rate = None
    if resets <= now:
        weight = 1.0
    elif early(key, now):
        weight = ENDING
    elif last := _last_day_pressure(key, now, used, resets - now):
        weight, recent_rate = last
    else:
        since, base = turbo.window_start(resets, WEEK, began(key, now, resets))
        hours = (resets - now) / turbo.HOUR
        room = max(0, 100 - used)
        even = (100 - base) * turbo.HOUR / (resets - since)
        elapsed = max(0, now - since) / turbo.HOUR
        per_hour = (max(0, used - base) + SMOOTH) * even / (elapsed * even + SMOOTH)
        weight = per_hour * hours / room if room else math.inf
    return dict(pressure=weight, recent_rate=recent_rate) if details else weight


def tolerance_hours(left_hours):
    return left_hours / 24 + 1


def week_position(key, now):
    """A fresh week's phase, position in points, and the clock and dollars used to weigh it."""
    from . import turbo, usage
    reading = usage.reading(key) or {}
    week = (reading.get("windows") or {}).get("weekly") or {}
    used, reset, at = week.get("used"), week.get("resets_at"), reading.get("at")
    if used is None or not reset or not at or now - at > turbo.STALE:
        return None
    if reset <= now:
        # Until the next reading, count the new period as even.
        until = reset + WEEK
        return dict(used=0, expected=0, position=0, ahead_hours=0, left_hours=(until - now) / turbo.HOUR,
                    period_hours=WEEK / turbo.HOUR, reset=until, capacity=holds(key, now), pressure=1,
                    phase="settling", forecast=None, early_hours=None, on_schedule=False)
    start, base = turbo.window_start(reset, WEEK, began(key, now, reset))
    mark = early_mark(key, now)
    plan = reset_pace(key, mark, now, used)
    expected = plan["expected"] if plan else turbo.expected(reset, now, began=(start, base))
    left_hours, period_hours = (reset - now) / turbo.HOUR, (reset - start) / turbo.HOUR
    pace = pressure(key, now, details=True) or {"pressure": None, "recent_rate": None}
    recent = pace["recent_rate"]
    if used >= 100:
        phase = "used_up"
    elif now - start < JUDGE_AFTER or mark:
        phase = "settling"
    elif reset - now <= turbo.STRETCH:
        phase = "finishing"
    else:
        phase = "pool"
    position = used - expected if phase != "settling" else 0
    if plan and phase == "settling":
        position = min(0, used - expected)  # spare planned capacity offsets pressure elsewhere
    forecast = early_hours = None
    on_schedule = False
    tolerance = tolerance_hours(left_hours)
    if phase == "used_up" and left_hours <= tolerance:
        position = 0
    if phase == "finishing" and recent is not None:
        forecast = used + recent * left_hours
        early_use = used + recent * max(0, left_hours - tolerance)
        if early_use > 100:
            position = forecast - 100
            early_hours = left_hours - (100 - used) / recent
        else:
            on_schedule = forecast >= 100
            position = 0 if on_schedule else min(position, 0)
    ahead_hours = position * period_hours / (100 - base) if base < 100 else 0
    if plan:
        ahead_hours = min(0, plan["ahead_hours"])
    return dict(used=used, expected=expected, position=position, ahead_hours=ahead_hours, left_hours=left_hours,
                period_hours=period_hours, reset=reset, capacity=holds(key, now), pressure=pace["pressure"],
                phase=phase, forecast=forecast, early_hours=early_hours, on_schedule=on_schedule)


def blend(weeks):
    """Dollar-weighted position, and the tolerance in points and hours on the same clock."""
    measured = [w for w in weeks if w and w["capacity"] and w["phase"] in ("pool", "settling")]
    total = sum(w["capacity"] for w in measured)
    if not total:
        return None, None, None

    def average(field):
        return sum(w[field] * w["capacity"] for w in measured) / total

    hours = tolerance_hours(average("left_hours"))
    return average("position"), hours * 100 / average("period_hours"), hours


def agent_room(key, root=None):
    """Why a project's own agent can't move onto a program now, or None (R189). Its reserve for second opinions
    doesn't bar it, as it bars helpers: the agent's own turns are few next to its builds. What does: no reading of
    its week, the week used up, a window past its credit stop where past its limit it runs on the person's credits
    (a --full mark notwithstanding: a move starts work that lasts), or the project's own week limit for it."""
    from . import providers, usage
    p = providers.PROVIDERS.get(key)
    if not p or not providers.usable(p):
        return "it isn't set up here"
    used, _ = week(key)
    if used is None:
        return "no reading of its week"
    if used >= 100 and not usage.uses_credits(key):
        return "its week is used up"
    if usage.on_credits(key) and usage.credits_setting() == "stop":
        if used >= CEILING:
            return f"its week is past {CEILING}%, and past its limit it would run on the person's credits"
        if any((w.get('used') or 0) >= usage.CREDIT_STOP for w in usage.read(key).values()):
            return f"a window of it is past {usage.CREDIT_STOP}%, and past its limit it would run on the person's credits"
    limit = usage.week_limits(root).get(key) if root else None
    if limit and used >= limit:
        return f"its week is past this project's {limit:g}% limit for it"
    return None


def kept(key, now=None):
    """Why no helper goes to a program's week now, in a few words, or None: before its last day, the reserve kept for
    consultations; in it, nothing is kept, and the only bar is turbo's forecast (R182): at its recent rate the week
    would run out well before its reset, so what already runs there finishes it."""
    from . import turbo, usage
    now = now or time.time()
    used, resets = week(key)
    if used is None:
        return "no reading of its week"
    if usage.uses_credits(key):
        return None                  # nothing to keep back: past the week it runs on credits they chose to use
    if used >= 100:
        return "its week is used up"
    if used >= CEILING and usage.stops_short(key, now):
        return f"its week is past {CEILING}%, and past its limit it would run on the person's credits"
    if early(key, now):
        return None
    left = (resets or 0) - now
    if not 0 < left <= turbo.STRETCH:
        return f"its week is past the {RESERVE}% kept for second opinions until its last day" if used >= RESERVE else None
    if 100 - used < turbo.margin(left):
        return "its week is all but used: a build would run out partway, before its reset"
    if recent := _last_day_pressure(key, now, used, left):
        _, per_hour = recent
        if used + per_hour * max(0, left - turbo.GUARD) / turbo.HOUR >= 100:
            return "what runs there now will use up its week before its reset"
    return None


def room(root, key, now=None):
    """Whether a project's helper may go to a program: it is here and usable, its week is below the project's limit
    for it (R168), and nothing keeps it (kept)."""
    return not _shut(root, key, now)


def _limited(root, key):
    """Why nothing new starts on a program for a project by the person's word, or None: its week past the project's
    week limit for it (R168)."""
    from . import usage
    used, _ = week(key)
    limit = usage.week_limits(root).get(key, 100)
    if limit < 100 and used is not None and used >= limit:
        return f"its week is past this project's limit for it ({limit:g}%)"
    return None


def _shut(root, key, now=None):
    """Why a project's helper may not go to a program, in a few words, or None."""
    p = providers.PROVIDERS.get(key)
    if not p or not providers.usable(p):
        return "it isn't usable here"
    return _limited(root, key) or kept(key, now)


def _measured(value):
    ev = (value or {}).get("evidence") or {}
    return ev.get("score"), ev.get("cost")


def crossing_score(score, target):
    """The other program can match the home score or reach the low end of its target's spread."""
    from . import intelligence
    return min(score, target - intelligence.SPREAD) if score is not None and target is not None else score


def _crossable(root, tier, mine):
    from . import selection
    return tier in CROSS and not mine.get("own") and not (selection.pin_of(root, tier) or {}).get("model")


def _helper_pick(key, tier, minimum):
    from . import selection
    try:
        pick = selection.auto(key, tier)
    except selection.Unavailable:
        return None, "it has no pick for the tier"
    score, _ = _measured(pick)
    if score is None:
        return None, "its pick isn't measured yet"
    if score < minimum:
        return None, f"its pick scores {score:.2f}, below {minimum:.2f} for this tier"
    return pick, ""


def routing_zones(weeks, state, settings, now, *, helpers=False, near=0):
    """Helpers compare actual gaps immediately; weeks within `near` points share a zone, where price decides. Plan
    readings keep their forecast and tolerance."""
    from . import turbo
    tolerance = 0 if helpers else blend(weeks.values())[1]
    # The forecast flattens the first hour. Helpers can balance it immediately.
    positions = {k: w["used"] - w["expected"] if helpers else w["position"] for k, w in weeks.items() if w}
    lowest = min(positions.values(), default=0)
    zones = {}
    # Capacity lost at a real reset takes precedence over a cheaper week that can reset later.
    expiring = {k for k, w in weeks.items() if w and w["phase"] == "finishing" and w["used"] < 99
                and w["forecast"] is not None and w["pressure"] == ENDING}
    for key, week in weeks.items():
        # A latched Turbo episode can outlast the gap that triggered it. Recheck at each helper request.
        ahead = week and tolerance is not None and positions[key] - lowest > tolerance
        push = (not helpers or not ahead) and turbo.pushing(key, state, settings, now)
        if key in expiring or (not expiring and (early(key, now) or push)):
            zones[key] = 0
        else:
            zones[key] = 2 if ahead and (not helpers or positions[key] - lowest > near) else 1
    return zones


def weighted_share(key, cost, week, now):
    """The cost of a pick as a pace-weighted share of its week."""
    if cost is None:
        return None
    capacity, pace = (week["capacity"], week["pressure"]) if week else (holds(key, now), pressure(key, now))
    if capacity and pace is not None:
        return cost / capacity * pace


def mail_reader(root, now=None):
    """Price the same small classification across admitted Auto rote picks, independent of the lead.
    Compare shares of a week where both capacities are known, otherwise compare task prices directly.
    No eligible reader means delivery proceeds without a verdict.
    """
    from . import selection, usage
    now = time.time() if now is None else now
    only = workers_only(root, now)
    preferred = worker_priority(root, now, tier="rote")
    choices = []
    for key, provider in providers.PROVIDERS.items():
        if (only and key != only) or not providers.supplies(provider, "consult"):
            continue
        if not room(root, key, now) or usage.builds_stop(key, now):
            continue
        try:
            pick = selection.auto(key, "rote")
        except selection.Unavailable:
            continue
        score, cost = _measured(pick)
        if score is None or not cost or pick["model"] in usage.spent(key, now):
            continue
        choices.append((key, pick, cost, holds(key, now), score))
    if not choices:
        return None
    by_week = all(capacity for _, _, _, capacity, _ in choices)
    def price(row):
        key, _, cost, capacity, score = row
        return key != preferred, cost / capacity if by_week else cost, -score
    key, pick, *_ = min(choices, key=price)
    return dict(program=key, model=pick["model"], effort=pick.get("effort"))


def choose(root, tier, now=None):
    """Place a helper on another program's comparable pick by its pace zone, then its pace-weighted cost.
    {program, model, effort, why, passed, zones}; `passed` records reasons for skipping programs, and `zones` records
    each program ranked by pace. A tier the project chose its own model for stays its own. Its own program past the
    project's week limit for it gives the tier to a comparable program with room, price aside.
    A week marked for early reset can take a comparable helper before the weeks' costs are measured."""
    from . import selection, turbo, usage
    now = time.time() if now is None else now
    home = providers.key(providers.of(root))
    mine = selection.helper(root, tier)
    out = dict(program=home, model=mine["model"], effort=mine.get("effort"), why="its own program", passed={}, zones={})
    if key := worker_priority(root, now, tier=tier):
        if key == home:
            return dict(out, why="temporary preference for all helper tiers", all_tiers=True)
        try:
            candidate = selection.auto(key, tier)
            # Concrete pins carry no stored scores. Compare the actual runnable pairs.
            score, rating = usage.lead_scores(home, mine, key, candidate)
            if (score is not None and rating is not None and rating >= crossing_score(score, mine.get("target"))
                    and candidate["model"] not in usage.spent(key, now)):
                return dict(out, program=key, model=candidate["model"], effort=candidate.get("effort"),
                            why="temporary preference for all helper tiers", all_tiers=True)
        except (selection.Unavailable, OSError, ValueError):
            pass
        # Older evidence from a saved pick must not reverse a failed live comparison.
        out["passed"][key] = "no available comparable pick verified for this tier"
        out["unverified"] = key
    if not _crossable(root, tier, mine):
        return out
    score, cost = _measured(mine)
    if score is None:
        return out
    minimum = crossing_score(score, mine.get("target"))
    limited = _limited(root, home)
    preferred = None if limited else _preference(root, now)
    if preferred and not preferred[1].get("all_tiers"):
        name, key = preferred[0], preferred[1]["program"]
        if not _shut(root, key, now) and not usage.builds_stop(key, now):
            try:
                candidate = mine if key == home else selection.auto(key, tier)
            except selection.Unavailable:
                candidate = None
            rating, _ = _measured(candidate)
            if rating is not None and rating >= minimum:
                return dict(out, program=key, model=candidate["model"], effort=candidate.get("effort"),
                            why=f"{name}'s temporary provider preference")
    candidates = {home: mine}
    for key in providers.PROVIDERS:
        if key == home or key in out["passed"]:
            continue
        shut = _shut(root, key, now) or usage.builds_stop(key, now)
        if shut:
            out["passed"][key] = shut
            continue
        theirs, why = _helper_pick(key, tier, minimum)
        if why:
            out["passed"][key] = why
            continue
        if limited:
            # A cap removes home from consideration. The same eligibility checks still apply elsewhere.
            return dict(out, program=key, model=theirs["model"], effort=theirs.get("effort"),
                        why=f"{providers.get(home).label}'s {limited.replace('its week', 'week')}, so nothing new starts there")
        candidates[key] = theirs
    if limited:
        return out  # No eligible alternative. The launch check holds the helper at home.
    weeks = {key: week_position(key, now) for key in candidates}
    priced = all(weighted_share(k, _measured(c)[1], weeks[k], now) is not None for k, c in candidates.items())
    zones = out["zones"] = routing_zones(weeks, turbo.load(), board.registry()["settings"], now, helpers=True,
                                         near=NEARLY_EVEN if priced else 0)
    home_zone = zones[home]
    if len(candidates) == 1:
        return out
    price = weighted_share(home, cost, weeks[home], now)
    best = None
    for key, theirs in candidates.items():
        if key == home:
            continue
        s, c = _measured(theirs)
        label = providers.get(key).label
        zone = zones[key]
        if zone > home_zone:
            out["passed"][key] = ("its own program has first call on new work" if home_zone == 0
                                  else "its weekly usage is further ahead relative to its schedule")
            continue
        early_why = (f"{label}'s week is to be used up before the person resets it, and its pick for the "
                     f"tier scores {s:.1f} to {score:.1f}" if early(key, now) else None)
        choice = dict(program=key, model=theirs["model"], effort=theirs.get("effort"))
        p = weighted_share(key, c, weeks[key], now)
        if zone < home_zone:
            why = (f"{label} has first call on new work" if zone == 0
                   else f"{label} has more room relative to its weekly schedule")
        elif price is None or p is None:
            if early_why and not early(home, now):
                why = early_why
            else:
                out["passed"][key] = (f"{providers.get(home).label}'s week cost isn't measured yet" if price is None else
                                       "its week cost isn't measured yet")
                continue
        elif p >= price:
            out["passed"][key] = "the same work takes more of its week, pace weighed in"
            continue
        else:
            why = (f"{label}'s {theirs['model']} at {theirs.get('effort')} scores {s:.1f} to {score:.1f} and takes "
                   f"{100 * p / price:.0f}% as much of its week, pace weighed in")
        rank = zone, p if p is not None else float("inf")
        if best is None or rank < best[0]:
            best = rank, dict(choice, why=early_why or why)
    return dict(out, **best[1]) if best else out


def choose_second_review(root, usual, first_provider, now=None):
    """Prefer a comparable routine pick on a different program from the first review."""
    from . import intelligence, selection, usage
    if usual["program"] != first_provider or usual.get("all_tiers"):
        return usual
    home = providers.key(providers.of(root))
    if usual["program"] == home and _limited(root, home):
        return usual  # Pairing cannot reopen a blocked placement.
    try:
        mine = selection.helper(root, "routine")
    except selection.Unavailable:
        return usual
    if mine.get("own") or (selection.pin_of(root, "routine") or {}).get("model"):
        return usual

    def pick(program):
        return mine if program == home else selection.auto(program, "routine")

    try:
        base = pick(usual["program"])
    except selection.Unavailable:
        return usual
    score, _ = _measured(base)
    if score is None or not selection.same(base, usual):
        return usual
    for program in providers.PROVIDERS:
        if program in (first_provider, usual.get("unverified")):
            continue
        if _shut(root, program, now) or usage.builds_stop(program, now):
            continue
        try:
            alternate = pick(program)
        except selection.Unavailable:
            continue
        rating, _ = _measured(alternate)
        if rating is not None and abs(rating - score) <= intelligence.TOLERANCE:
            return dict(program=program, model=alternate["model"], effort=alternate.get("effort"),
                        why="a comparable model on a different provider from the first review")
    return usual


def placing(root, now=None, subject="A new build here starts"):
    """Where a project's new build starts now, in a sentence for the person and the agent: the program, and why. A
    program whose helper starts colony can't catch (hand.caught) keeps its builds."""
    from . import hand, usage
    now = now or time.time()
    home = providers.of(root)
    if not hand.caught(home, root):
        return (f"{subject} on {home.label}, its own program: colony can't move a {home.label} project's helpers"
                + (" at this project's permissions." if hand.caught(home) else "."))
    got = choose(root, "routine", now)
    here = providers.get(got["program"]).label
    if got["program"] != providers.key(home) or got["why"] != "its own program":
        return f"{subject} on {here} now: {got['why']}."
    others = []
    for key, why in (got.get("passed") or {}).items():
        used, resets = week(key)
        state = (f" ({used:g}% of its week used, resetting {usage.when(resets)})"
                 if used is not None and resets and resets > now else "")
        others.append(f"{providers.get(key).label}{state}: {why}")
    return f"{subject} on {here} now" + (f", not {'; nor '.join(others)}." if others else ", its own program.")


def board_line(now=None):
    """Show the real next Auto pick for the first project whose routine tier Colony places."""
    from . import hand, selection
    now = time.time() if now is None else now
    for root in board.projects():
        try:
            if (root.exists() and hand.caught(providers.of(root), root) and not selection.helper(root, "routine").get("own")
                    and not (selection.pin_of(root, "routine") or {}).get("model")):
                got = choose(root, "routine", now)
                key, zones = got["program"], got["zones"]
                label = providers.get(key).label
                w = week_position(key, now)
                if not w:
                    return f"Auto: waiting for a current reading from {label}."
                gap = round(w["used"] - w["expected"])
                pace = ("on pace" if not gap else
                        f"{abs(gap)} point{'s' if abs(gap) != 1 else ''} {'behind' if gap < 0 else 'ahead of'} its pace")
                even = [providers.get(k).label for k, zone in zones.items() if k != key and zone and zone == zones.get(key)]
                near = f", nearly even with {' and '.join(even)}" if even else ""
                return f"Auto: {label} is next, {pace}{near}."
        except Exception:
            continue
    return ""
