"""A program running short (R256): while its week is on course to run out before its reset and another program has
room, leads are asked quietly to keep their own turns on the short week to what needs them. The pool places
their helpers where a week has room. A lead may also move at a turn break under the program placement rules.

On Dec 10, a day before Claude's reset at 82% used, 70% of Claude's day had gone to its leads' own turns while their
helpers went to Codex. Each lead hears once per stretch.

"On course to run out" is the pool's own weighing (pool.pressure): what the week would use before its reset at the
rate it has run, over the room it has left. Above ON it starts; it lasts to the reset, unless the week has plainly
room again (below OFF: the person reset it, or the work moved) before its last day. In the last day pressure follows
the last three hours, which the handing out itself lowers, so a stretch running then normally lasts to the reset.
Turbo pushing a week ends the stretch so the two mechanisms give leads consistent guidance about the same week.
The note is quiet and wakes no one, and goes only to a lead whose console runs; a note that never reached its agent
is let go when the stretch ends, and one that did is followed by a word that it is over. It runs in the watcher's
minute with no tokens."""
import time
from pathlib import Path

from . import board, pool, providers, usage
from .jsonfiles import read_dict

ON = 1.1            # pool.pressure at which a week runs short: it would run out a tenth before its reset
OFF = 0.8           # pressure under which it has plainly room again, before its reset

SHORT = ("{label}'s week is on course to run out before it resets {when} ({used:g}% used), and {other} has room. "
         "While your own turns use {label}'s week, spend them only on what needs you: "
         "deciding, briefing helpers, checking what they bring back, and answering the person. Hand the rest to "
         "helpers by colony's tier names: builds, fixes, reviews, tests, investigations and long reads; colony "
         "chooses each one's program as it starts. This changes no item's scope or order, and nothing "
         "waits for the reset.")
OVER = ("{label}'s week {why}: your own turns on it are no longer short. Hand work to helpers as you usually would. "
        "This supersedes colony's note about handing work out.")


def path():
    return board.home() / "short.json"


def load():
    return read_dict(path())


def save(state):
    board.save_json(path(), state, indent=1)


def running(key, now, was=None):
    """Whether a program's week runs short now: its reset ahead, and its pressure past ON, or, where it ran short
    already in this same week, not yet under OFF, or in the week's last day at all. Turbo pushing ends it.
    The check skips the first day because whole-percent readings can overstate the pace, as on Dec 15, 2026,
    when Codex read 1% 14 minutes into its week and pressure crossed ON."""
    from . import turbo
    used, resets = pool.week(key)
    p = pool.pressure(key, now)
    if p is None or not resets or resets <= now or used is None:
        return False
    same = bool(was) and was.get("resets_at") == resets
    if used >= 100:
        # Jan 1, 2027: the stretch ended as Claude's week read 100%, and leads were told it had room again.
        return same
    if now - pool.began(key, now, resets=resets)[0] < turbo.DAY:
        return False
    if turbo.pushing(key, turbo.load(), board.registry()["settings"], now):
        return False
    if same and resets - now <= turbo.STRETCH:
        # Dec 11, 2026: last-day pressure follows the last three hours, which the leads' handing out lowers.
        # The stretch ended at 84% and restarted, giving leads four notes in 19 hours, so it now holds.
        return True
    return p >= ON or (same and p >= OFF)


def elsewhere(root, key, now):
    """The program a lead on `key` would have its routine helpers placed on now, where it isn't `key`, or None."""
    from . import hand
    home = providers.of(root)
    if providers.key(home) != key or not hand.caught(home, root):
        return None
    try:
        got = pool.choose(root, "routine", now)["program"]
    except Exception:                                   # unsure where its builds go: say nothing
        return None
    # Dec 23, 2026: both weeks ran short, a fraction of a point apart, and ten leads were told the other had room.
    if got == key or running(got, now, load().get(got)):
        return None
    return got


def spending(root):
    """Whether a project's lead is running, so its turns spend its week: a console stopped or asleep spends nothing,
    and a note there would only wait on the board to be let go at the reset. It hears once it runs again, if the
    stretch lasts."""
    from . import console
    try:
        snap = console.snapshot(root, lines=1)
    except Exception:
        return False
    return snap.get("state") != "off" and not snap.get("asleep")


def tick(now=None):
    """The watcher's minute: each program's stretch running short, and its leads told once a stretch. What changed,
    as (program or project, what)."""
    from . import turbo
    now = time.time() if now is None else now
    state, done = load(), []
    roots = [r for r in board.projects() if r.exists()]
    for key, prov in providers.PROVIDERS.items():
        rec = state.get(key) or {}
        on = providers.usable(prov) and running(key, now, rec if rec.get("on") else None)
        if not on:
            if rec.get("on"):
                done += end(key, rec, now)
            state[key] = {}
            continue
        if not rec.get("on"):
            rec = dict(on=True, since=now, resets_at=None, projects={})
            done.append((key, "short"))
        used, rec["resets_at"] = pool.week(key)
        for root in roots:
            if used >= 100 or str(root) in rec["projects"]:
                continue
            other = elsewhere(root, key, now)
            if not other or not spending(root):
                continue
            try:
                n = board.add_note(root, None, SHORT.format(
                    label=prov.label, when=usage.when(rec["resets_at"]), used=used,
                    other=providers.get(other).label), author="colony", quiet=True, kind="short")
            except Exception as err:                    # one project's trouble never stops the rest
                turbo.trouble(err)
                continue
            rec["projects"][str(root)] = n["id"]
            done.append((root, "told"))
        state[key] = rec
    save(state)
    return done


def end(key, rec, now):
    """A program's stretch running short ends: a note that never reached its project is let go, and one that did is
    followed by a word that it is over."""
    from . import turbo
    label = providers.get(key).label
    resets = pool.week(key)[1]
    turned = bool(rec.get("resets_at")) and (rec["resets_at"] <= now or bool(resets) and resets != rec["resets_at"])
    why = "has turned over" if turned else "has room to its reset again"
    for r, nid in (rec.get("projects") or {}).items():
        root = Path(r)
        try:
            if not root.exists():
                continue
            if turbo.unheard(root, nid):
                turbo.withdraw(root, nid, f"{label}'s week {why}")
            elif turbo.heard(root, nid):
                board.add_note(root, None, OVER.format(label=label, why=why), author="colony", quiet=True,
                               kind="short-end")
        except Exception as err:
            turbo.trouble(err)
    return [(key, "over")]


def line(key):
    """For colony turbo: a program running short, and the leads told, or ""."""
    rec = load().get(key) or {}
    if not rec.get("on"):
        return ""
    told = sorted(Path(r).name for r in rec.get("projects") or {})
    return ("  Running short of its reset: the pool places helpers where a week has room"
            + (f" (told: {', '.join(told)})" if told else " (no lead here has helpers colony places elsewhere)") + ".")
