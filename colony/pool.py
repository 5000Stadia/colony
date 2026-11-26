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
project's agent never moves: its conversation would be read again in full, without the cache. The small tiers stay
home too: their tasks are small against the cost of starting a run elsewhere.

This is the one place a build's program is chosen (R183): a project starts its builds by colony's tier names and
picks no program itself. Room is kept on each week for second opinions until its last day; there the week is used
whole, short only of running out early by turbo's forecast (R182). A program that runs on, past its limit, on the
person's credits gets no new helper past 98% of its week, so what runs there lands inside it.

Where the person will reset a program's week as soon as it is used up (colony turbo --early: a reset of their own to
use), that week is as good as at its end: it weighs nearly nothing, nothing is kept back on it, and every build that
can go there goes, until a reading shows the reset.
"""
import json
import time

from . import board, providers

CROSS = ("routine", "step-up")      # the tiers whose tasks are big enough to run on another program
RESERVE = 90                        # percent of a week past which no helper goes to that program, until its last day:
                                    # consultations keep it
FLOOR = 10                          # percent of a week used before what it holds is estimated afresh
WEEK = 7 * 24 * 3600
SMOOTH = 5                          # points added to used and pace both, so the first hours of a week don't swing it
CEILING = 98                        # percent of a week past which no helper goes to a program that, past its limit, runs
                                    # on the person's credits: what it runs lands below usage.CREDIT_STOP and the limit
ENDING = 0.01                       # how dear a week the person resets once it is used up weighs: nearly nothing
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


def _early_path():
    return board.home() / "usage" / "early.json"


def early(key, now=None):
    """Whether the person resets a program's week as soon as it is used up (colony turbo --early). The mark goes by
    itself once a reading shows that reset: its use fallen far below what it was when marked, its reset moved on, or
    its reset passed. A missing reading, or one a few points or minutes off, is no reset: on Nov 24 the mark went at
    92%, the week unreset, and builds stopped going there."""
    try:
        marks = json.loads(_early_path().read_text())
    except (OSError, ValueError):
        return False
    m = marks.get(key)
    if not m:
        return False
    now = now or time.time()
    used, resets = week(key)
    if used is None:
        return True
    if used < m.get("used", 0) - RESET_DROP or (resets and m.get("resets_at") and resets > m["resets_at"] + 3600) or (
            m.get("resets_at") and m["resets_at"] <= now):
        mark_early(key, False)
        return False
    return True


def full(key, now=None):
    """Whether a week marked early runs to its very limit (colony turbo --early PROGRAM --full): the person watches
    and resets it right there, and takes what crosses it on their credits (Nov 24, their call). Unmarked, a program
    that runs on credits past its limit stops short of it."""
    if not early(key, now):
        return False
    try:
        return bool((json.loads(_early_path().read_text()).get(key) or {}).get("full"))
    except (OSError, ValueError):
        return False


def mark_early(key, on=True, now=None, full=False):
    """Mark a program's week to be used up now, for the person's reset of it (on), or take the mark off; full: to
    its very limit, credits or not."""
    try:
        marks = json.loads(_early_path().read_text())
    except (OSError, ValueError):
        marks = {}
    if on:
        used, resets = week(key)
        if used is None:
            raise ValueError(f"no reading of {providers.get(key).label}'s week yet")
        marks[key] = dict({"at": now or time.time(), "used": used, "resets_at": resets}, **({"full": True} if full else {}))
    else:
        marks.pop(key, None)
    _early_path().parent.mkdir(parents=True, exist_ok=True)
    _early_path().write_text(json.dumps(marks))


def holds(key, now=None):
    """What a program's whole week holds, in dollars at API prices: what it has spent since its week began over the
    percent used. Kept as last estimated while too little of the week is used to tell; None before any estimate.
    It saves each estimate, so a what-if run that stands in for `week` stands in for this too."""
    from . import tokens
    now = now or time.time()
    used, resets = week(key)
    saved = _load()
    if used and used >= FLOOR and resets and resets > now:
        spent = tokens.dollars(key, resets - WEEK, now)
        if spent > 0:
            saved[key] = {"dollars": round(spent * 100 / used, 2), "at": now, "used": used}
            _path().parent.mkdir(parents=True, exist_ok=True)
            _path().write_text(json.dumps(saved))
    return (saved.get(key) or {}).get("dollars")


def pressure(key, now=None):
    """How dear a program's week is now: what it would use before its reset, at the rate it has run so far, over the
    room it has left. Above 1 it runs out early (dearer); below 1 some of it goes unused at the reset (cheaper), down to
    nearly nothing in its last minutes with room left. Not its use against an even pace: on Nov 20 Claude's week, 99%
    used a minute from its reset, weighed even by that, and a build went to a Codex week 81% used with six days to go.
    None without a reading."""
    now = now or time.time()
    used, resets = week(key)
    if used is None or not resets or resets <= now:
        return None
    if early(key, now):
        return ENDING
    pace = 100 * min(1, max(0, (now - (resets - WEEK)) / WEEK))
    rate = (used + SMOOTH) / (pace + SMOOTH)        # its rate so far against an even pace
    return rate * (100 - pace) / max(100 - used, 0.5)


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
    if used >= 100:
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
    if used >= 100:
        return "its week is used up"
    if used >= CEILING and usage.stops_short(key, now):
        return f"its week is past {CEILING}%, and past its limit it would run on the person's credits"
    if early(key, now):
        return None
    left = (resets or 0) - now
    if not 0 < left <= turbo.STRETCH:
        return f"its week is past the {RESERVE}% kept for second opinions until its last day" if used >= RESERVE else None
    per_hour = turbo.rate(key, now)
    if per_hour is not None and used + per_hour * max(0, left - turbo.GUARD) / turbo.HOUR >= 100:
        return "what runs there now will use up its week before its reset"
    return None


def room(root, key, now=None):
    """Whether a project's helper may go to a program: it is here and usable, its week is below the project's limit
    for it (R168), and nothing keeps it (kept)."""
    return not _shut(root, key, now)


def _shut(root, key, now=None):
    """Why a project's helper may not go to a program, in a few words, or None."""
    from . import usage
    p = providers.PROVIDERS.get(key)
    if not p or not providers.usable(p):
        return "it isn't usable here"
    used, _ = week(key)
    limit = usage.week_limits(root).get(key, 100)
    if limit < 100 and used is not None and used >= limit:
        return f"its week is past this project's limit for it ({limit:g}%)"
    return kept(key, now)


def _measured(value):
    ev = (value or {}).get("evidence") or {}
    return ev.get("score"), ev.get("cost")


def choose(root, tier, now=None):
    """The program and pair a project's helper tier runs on this time: its own program's pick, unless another program's
    pick for the tier is at least as smart (within Auto's tolerance) and takes less of its week, pace weighed in.
    {program, model, effort, why}; at home, `passed` says why each other program wasn't taken ({program: words}). A
    tier the project chose its own model for stays its own."""
    from . import intelligence, selection
    home = providers.key(providers.of(root))
    mine = selection.helper(root, tier)
    out = dict(program=home, model=mine["model"], effort=mine.get("effort"), why="its own program", passed={})
    if tier not in CROSS or mine.get("own") or (selection.pin_of(root, tier) or {}).get("model"):
        return out
    score, cost = _measured(mine)
    base = (holds(home, now), pressure(home, now))
    if None in (score, cost, *base) or not base[0]:
        return out
    price, best = cost / base[0] * base[1], None
    for key in providers.PROVIDERS:
        if key == home:
            continue
        shut = _shut(root, key, now)
        if shut:
            out["passed"][key] = shut
            continue
        try:
            theirs = selection.auto(key, tier)
        except selection.Unavailable:
            out["passed"][key] = "it has no pick for the tier"
            continue
        s, c = _measured(theirs)
        h, pr = holds(key, now), pressure(key, now)
        if None in (s, c, h, pr) or not h:
            out["passed"][key] = "its week isn't measured yet"
            continue
        if s < score - intelligence.TOLERANCE:
            out["passed"][key] = f"its pick for the tier is less smart ({s:.1f} to {score:.1f})"
            continue
        p = c / h * pr
        if p >= price:
            out["passed"][key] = ("at its pace so far its week would run out before its reset" if pr > 1 and pr > base[1]
                                  else "the same work takes more of its week")
            continue
        if best is None or p < best[0]:
            label = providers.get(key).label
            best = (p, dict(program=key, model=theirs["model"], effort=theirs.get("effort"),
                            why=f"{label}'s week is to be used up before the person resets it, and its pick for the "
                                f"tier scores {s:.1f} to {score:.1f}" if early(key, now) else
                                f"{label}'s pick for the tier scores {s:.1f} to {score:.1f} and takes "
                                f"{100 * p / price:.0f}% as much of its week, pace weighed in"))
    return best[1] if best else out


def placing(root, now=None, subject="A new build here starts"):
    """Where a project's new build starts now, in a sentence for the person and the agent: the program, and why. A
    program whose helper starts colony can't catch (hand.caught) keeps its builds."""
    from . import hand, usage
    now = now or time.time()
    home = providers.of(root)
    if not hand.caught(home):
        return f"{subject} on {home.label}, its own program: colony can't move a {home.label} project's helpers."
    got = choose(root, "routine", now)
    here = providers.get(got["program"]).label
    if got["program"] != providers.key(home):
        return f"{subject} on {here} now: {got['why']}."
    others = []
    for key, why in (got.get("passed") or {}).items():
        used, resets = week(key)
        state = (f" ({used:g}% of its week used, resetting {usage.when(resets)})"
                 if used is not None and resets and resets > now else "")
        others.append(f"{providers.get(key).label}{state}: {why}")
    return f"{subject} on {here} now" + (f", not {'; nor '.join(others)}." if others else ", its own program.")


def board_line(now=None):
    """Where new builds start now across the board, in a sentence for the person: read for the first project whose
    builds colony places and whose routine tier is colony's own pick. "" where there is none."""
    from . import hand, selection
    for root in board.projects():
        try:
            if (root.exists() and hand.caught(providers.of(root)) and not selection.helper(root, "routine").get("own")
                    and not (selection.pin_of(root, "routine") or {}).get("model")):
                return placing(root, now, subject="New builds start")
        except Exception:
            continue
    return ""
