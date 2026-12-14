"""What limited each project's week, and what each week produced (R182): two readouts for the person's readings,
read by hand (`print(supply.hours(since))`, `print(supply.output())`), with no command and no page.

(a) Supply. At any moment each project stands in one state, decided from what colony already decides each pass:
- working  a turn, a helper or a background command runs for it, as the watcher's look at it shows it (its screen,
           and helpers handed to another program: board.seen, the board's own dot), or colony refreshes its context
- paused   the person paused it, or paused its shared version (work.held, progress.hold)
- held     a usage limit holds it (work.held)
- waiting  at rest, and what comes next waits on the person: a choice on its screen, or something on their list for
           it (a due gate, a question it asked, an item at their try) with no other approved work to start; or a
           shared version not continuing (turbo.held)
- queued   at rest with approved work it could start (turbo.queued); its line says beside_wait where something on the
           person's list waits beside that work (R227: a wait holds only its own item; before Dec 6, these hours were
           logged as waiting)
- empty    at rest, with nothing approved to start
Where two hold at once, the first in that order wins. Working comes first: the question is whether the week was
being spent, and a turn the person's pause or a limit lets finish still spends it. Then why nothing starts, the
person's own stop before colony's (a pause is a decision; the limit is colony's guard). Waiting comes before queued
because that is colony's own rule for starting work: turbo leaves a project be while what waits on the person holds
all its approved work (turbo.held), so that is not work colony would have started; queued means it would have.

The watcher's pass already reads each screen; the rest of a state costs little (work.held reads two small files),
except queued and waiting (the plan, gates, notes, questions: about 20 ms a project), so those are read again at most
once a minute while a project rests, and at once when it comes to rest. Not counted as working: a background command
its screen doesn't show (work.of's process walk, about a quarter of a second a console, is too dear every pass).
A line is written only when a project's state changes: usage/supply.jsonl, {at, project, state}, and beside_wait
true on a queued line with something waiting on the person beside its work (a change of that writes a line too).

(b) Output. Per project per week (weeks ending at Claude's weekly reset): items finished (reaching [?] or [x] from
open), and of those how many were later corrected (a helper job on the item begun after it finished, its outcome
said corrected or redone), reopened (moved back from [?] or [x] with no Not yet), or sent back (the person's Not yet
on its try). What the records cannot tell is said under the table.
"""
import json
import math
import time
from collections import Counter, deque
from pathlib import Path

from . import board

STATES = ("working", "paused", "held", "waiting", "queued", "empty")
REST_EVERY = 60                 # seconds between reads of queued and waiting while a project rests
HOUR, WEEK = 3600, 7 * 86400
FINISHED, OPEN = ("verify", "done"), ("todo", "doing")


# ---------------------------------------------------------------- (a) supply: one state per project, logged on change

def path():
    return board.home() / "usage" / "supply.jsonl"


def decide(working, held="", turbo_held="", queued=False):
    """A project's state from what colony decided of it: working (as its screen and handed helpers show), work.held's
    reason, turbo.held's reason, and turbo.queued. The order is the module's."""
    if working or turbo_held in ("refreshing its context", "context refresh"):
        return "working"
    if held == "paused by the person" or turbo_held == "person paused":
        return "paused"
    if held or turbo_held == "usage pause":
        return "held"
    if turbo_held:          # what waits on the person; a shared version not continuing, a lead's own hold included
        return "waiting"
    return "queued" if queued else "empty"


_last = None                    # project: ((state, beside_wait) observed, when queued and waiting were last read, the
                                # rest state and its beside_wait then)
_pending = {}                   # project: transitions still to append, in observation order


def _logged():
    """Each project's last logged state, read once a process so a restart of the board writes no line for nothing."""
    out = {}
    try:
        for raw in path().read_text().splitlines():
            try:
                x = json.loads(raw)
                out[x["project"]] = (x["state"], bool(x.get("beside_wait")))
            except (ValueError, KeyError, TypeError):
                continue
    except OSError:
        pass
    return out


def observe(root, working, snap=None, now=None):
    """The watcher's pass: a project's state now, with working as the pass saw it; a line where it changed."""
    from . import turbo, work
    global _last
    now = time.time() if now is None else now
    if _last is None:
        _last = {p: (s, 0, None) for p, s in _logged().items()}
    key = str(root)
    was, read_at, rest = _last.get(key, (None, 0, None))
    held = "" if working else work.held(root)
    if working or held:
        mark = (decide(working, held), False)
    else:
        if rest is None or (was or (None,))[0] not in ("waiting", "queued", "empty") or now - read_at >= REST_EVERY:
            why = turbo.held(root, snap)
            state = decide(False, "", why, not why and turbo.queued(root))
            # R227: queued with something waiting on the person beside it, hours the Dec 1-5 baseline logged as waiting
            rest, read_at = (state, state == "queued" and bool(board.waiting_items(root, snap))), now
        mark = rest
    if mark != was:
        # Dec 10, 2026: a failed append lost a working interval when the next pass found the project queued again.
        row = {"at": round(now, 1), "project": key, "state": mark[0], **({"beside_wait": True} if mark[1] else {})}
        _pending.setdefault(key, deque()).append((json.dumps(row) + "\n").encode())
    _last[key] = (mark, read_at, rest if not (working or held) else None)
    pending = _pending.get(key)
    if pending:
        p = path()
        p.parent.mkdir(parents=True, exist_ok=True)
        while pending:
            line = pending[0]
            with p.open("ab", buffering=0) as fh:
                at = fh.tell()
                if fh.write(line) != len(line):
                    fh.truncate(at)  # a full disk can write only a prefix; leave a complete JSONL file for the retry
                    raise OSError("short write to the supply log")
            pending.popleft()
        del _pending[key]
    return mark[0]


def forget():
    """Tests: the next look reads the log afresh."""
    global _last
    _last = None
    _pending.clear()


class Table:
    """Rows of cells, printed as a plain-text table."""

    def __init__(self, head, rows, notes=()):
        self.head, self.rows, self.notes = head, rows, list(notes)

    def __str__(self):
        cells = [[str(c) for c in self.head]] + [[str(c) for c in r] for r in self.rows]
        wide = [max(len(r[i]) for r in cells) for i in range(len(self.head))]
        line = lambda r: "  ".join(c.ljust(w) if i == 0 else c.rjust(w) for i, (c, w) in enumerate(zip(r, wide))).rstrip()
        out = [line(cells[0]), "  ".join("-" * w for w in wide)] + [line(r) for r in cells[1:]]
        return "\n".join(out + ([""] + self.notes if self.notes else []))


class Supply(Table):
    """Hours in each state over a period: .projects {project: {state: hours}}, .total {state: hours}; .beside
    {project: hours} of queued with something waiting on the person beside its work (R227)."""

    def __init__(self, projects, since, until, beside=None):
        self.projects, self.since, self.until, self.beside = projects, since, until, beside or {}
        self.total = {s: sum(p.get(s, 0) for p in projects.values()) for s in STATES}
        name = lambda p: Path(p).name or p
        rows = [[name(p)] + [f"{h.get(s, 0):.1f}" for s in STATES] + [f"{sum(h.values()):.1f}"]
                for p, h in sorted(projects.items(), key=lambda kv: name(kv[0]).lower())]
        rows.append(["all"] + [f"{self.total[s]:.1f}" for s in STATES] + [f"{sum(self.total.values()):.1f}"])
        stamp = lambda t: time.strftime("%a %b %-d %-I:%M %p", time.localtime(t))
        super().__init__(["hours"] + list(STATES) + ["total"], rows,
                         [f"From {stamp(since)} to {stamp(until)}. A state runs until the project's next line, the "
                          "last to the period's end; while the board was down, the state before it runs on."]
                         + ([f"Of queued, {sum(self.beside.values()):.1f} h had something waiting on the person beside "
                             "the work (" + ", ".join(f"{name(p)} {h:.1f}" for p, h in sorted(self.beside.items(),
                                                       key=lambda kv: name(kv[0]).lower())) + ")."]
                            if self.beside else []))


def hours(since, until=None, lines=None):
    """Per project, the hours in each state between since and until (default now), from the log: a state runs until
    the project's next line, the last one until the period's end; before its first line a project is not counted."""
    until = time.time() if until is None else until
    if lines is None:
        try:
            lines = [json.loads(r) for r in path().read_text().splitlines() if r.strip()]
        except OSError:
            lines = []
    by = {}
    for x in sorted((x for x in lines if isinstance(x, dict) and x.get("state") in STATES), key=lambda x: x["at"]):
        by.setdefault(x["project"], []).append(x)
    out, beside = {}, {}
    for project, seq in by.items():
        h = {}
        for x, nxt in zip(seq, seq[1:] + [None]):
            a, b = max(x["at"], since), min(nxt["at"] if nxt else until, until)
            if b > a:
                h[x["state"]] = h.get(x["state"], 0) + (b - a) / HOUR
                if x["state"] == "queued" and x.get("beside_wait"):
                    beside[project] = beside.get(project, 0) + (b - a) / HOUR
        if h:
            out[project] = h
    return Supply(out, since, until, beside)


# ---------------------------------------------------------------- (b) output: items finished each week, and how they held

def week_end(t, resets):
    """The end of the week t falls in: the first of Claude's weekly resets (resets, give or take whole weeks) after t."""
    return resets + (math.floor((t - resets) / WEEK) + 1) * WEEK


def moves(root):
    """Each roadmap item's moves, oldest first, [(at, id, from, to)], as the plan's committed versions tell them, then
    its state now (timed by items.json where that saw it move after the last commit). The first version's states are
    where the records begin, not moves."""
    from . import lead
    plan = lead.plan_path(root)
    log = board.git(plan.parent, "log", "--reverse", "--format=%H %ct", "--", plan.name).split()
    out, states, began = [], None, None
    for h, t in zip(log[::2], log[1::2]):
        text = board.git(plan.parent, "show", f"{h}:./{plan.name}")
        now = {i: it["state"] for i, it in board.items(board.roadmap(root, text)).items()}
        if states is None:
            began = int(t)
        else:
            out += [(int(t), i, states.get(i), s) for i, s in now.items() if states.get(i) != s]
        states = now
    live = {i: it["state"] for i, it in board.items(board.roadmap(root)).items()}
    try:
        kept = json.loads((board.home() / "items.json").read_text()).get(str(root)) or {}
    except (OSError, ValueError):
        kept = {}
    last = out[-1][0] if out else began or 0
    for i, s in live.items():
        if states is not None and states.get(i) != s:
            at = (kept.get(i) or {}).get("at") if (kept.get(i) or {}).get("state") == s else None
            out.append((max(at or time.time(), last), i, states.get(i), s))
    if states is None:
        began = None
    return sorted(out, key=lambda m: m[0]), began


def not_yets(root):
    """The person's Not yet on an item's try: [(at, id)]."""
    out = []
    for n in board.notes(root):
        item = (n.get("anchor") or {}).get("item")
        if item and (n.get("kind") == "not-yet" or (n.get("text") or "").startswith(f"Not yet, on {item}")):
            out.append((board.epoch(n["at"]), item))
    return out


def corrections(root, since):
    """Helper jobs said corrected or redone, with the item each served: [(began, id)], and how many said ones had no
    item or no start on record (a job whose transcript is gone is placed at its outcome's time)."""
    from . import jobs
    said = [w for w in jobs.outcomes(root).values() if w.get("outcome") in ("corrected", "redone")]
    if not said:
        return [], 0, 0
    try:
        first = min(board.epoch(w["at"]) for w in said)
        began = {j["id"]: j["at"] for j in jobs.jobs(root, since=max(since, first - jobs.FAR))}
    except Exception:
        began = {}
    out, unitemed, unstarted = [], 0, 0
    for w in said:
        if not w.get("item") or w["item"] == jobs.NONE:
            unitemed += 1
            continue
        at = began.get(w["job"])
        if at is None:
            unstarted += 1
            at = board.epoch(w["at"])
        out.append((at, w["item"]))
    return out, unitemed, unstarted


def finishes(seq, notes, fixes):
    """Each finish of an item (a move into [?] or [x] from open or from nowhere), with what befell it before the
    item's next finish: {"at", "id", "corrected", "reopened", "sent_back"}."""
    out, by = [], {}
    for at, i, a, b in seq:
        if b in FINISHED and a not in FINISHED:
            f = {"at": at, "id": i, "corrected": False, "reopened": False, "sent_back": False, "back": False,
                 "new": a is None}
            out.append(f)
            by.setdefault(i, []).append(f)
        elif a in FINISHED and b in OPEN and by.get(i):
            by[i][-1]["back"] = True
    for kind, events in (("sent_back", notes), ("corrected", fixes)):
        for at, i in events:
            prior = [f for f in by.get(i, []) if f["at"] <= at]
            if prior:
                prior[-1][kind] = True
    for f in out:
        f["reopened"] = f.pop("back") and not f["sent_back"]
    return out


class Output(Table):
    """Items finished per project per week: .rows of [project, week ending, finished, corrected, reopened, sent back,
    any of them]."""


def output(projects=None, resets=None, split=None, now=None):
    """Per project per week, ending at Claude's weekly reset: items finished, and of those how many were later
    corrected, reopened or sent back; the weeks colony's records cover. With split (a time), each project's weeks
    before it and since, summed beneath."""
    from . import jobs, pool
    now = time.time() if now is None else now
    resets = resets or pool.week("claude")[1]
    notes, rows, sums = [], [], {}
    if not resets:
        return Output(["project"], [], ["No weekly reading of Claude's: its weeks can't be placed."])
    day = lambda t: time.strftime("%b %-d", time.localtime(t))
    starts, said_from, told_from, unitemed, unstarted, new, total = [], [], [], 0, 0, 0, 0
    roots = [Path(p) for p in projects or [p for p in board.projects() if p.exists()]]
    # Dec 10, 2026: two folders called shared merged into one subtotal. Key by root and label collisions by path.
    names = Counter(root.name for root in roots)
    labels = {root: str(root) if names[root.name] > 1 else root.name for root in roots}
    for root in roots:
        try:
            seq, began = moves(root)
        except Exception as err:
            notes.append(f"{labels[root]}: its plan's history couldn't be read ({type(err).__name__}).")
            continue
        if began is None:
            continue
        starts.append(began)
        fixes, nu, ns = corrections(root, began)
        unitemed, unstarted = unitemed + nu, unstarted + ns
        kept = jobs.outcomes(root).values()
        if kept:
            said_from.append(min(board.epoch(w["at"]) for w in kept))
        weeks = {}
        told = not_yets(root)
        told_from += [min(at for at, _ in told)] if told else []
        for f in finishes(seq, told, fixes):
            new, total = new + f["new"], total + 1
            w = weeks.setdefault(week_end(f["at"], resets), {"items": set(), "corrected": set(), "reopened": set(),
                                                              "sent_back": set()})
            w["items"].add(f["id"])
            for k in ("corrected", "reopened", "sent_back"):
                if f[k]:
                    w[k].add(f["id"])
        for end in sorted(weeks):
            w = weeks[end]
            anyof = w["corrected"] | w["reopened"] | w["sent_back"]
            n = [len(w["items"]), len(w["corrected"]), len(w["reopened"]), len(w["sent_back"]), len(anyof)]
            rows.append([labels[root], day(end)] + n[:4] + [f"{n[4]} ({100 * n[4] // n[0]}%)" if n[0] else "0"])
            if split:
                key = root, end > split
                part = sums.setdefault(key, [0] * 5)
                sums[key] = [a + b for a, b in zip(part, n)]
    if split:
        notes.append(f"Before and since {day(split)}: by the week's end.")
        for side in (False, True):
            tot = [0] * 5
            for (root, s), n in sorted(sums.items(), key=lambda entry: labels[entry[0][0]]):
                if s == side:
                    rows.append([labels[root], ("since " if side else "before ") + day(split)] + n[:4]
                                + [f"{n[4]} ({100 * n[4] // n[0]}%)" if n[0] else "0"])
                    tot = [a + b for a, b in zip(tot, n)]
            if tot[0]:
                rows.append(["all", ("since " if side else "before ") + day(split)] + tot[:4]
                            + [f"{tot[4]} ({100 * tot[4] // tot[0]}%)"])
    notes += [
        "A week is named by its end, Claude's weekly reset, stepped back whole weeks from the reset now: a reset that "
        "moved in the past is not followed.",
        "Finished: an item reaching [?] or [x] from open, or first seen there. An item finished twice in one week "
        "counts once." + (f" {new} of {total} finishes were items first seen finished (added and finished between "
                          "two commits, or renumbered)." if new else ""),
        "Moves come from the plan's committed versions" + (f", which begin {day(min(starts))}" if starts else "")
        + ": a move and its undoing between two commits leave no trace, and a move is timed at the commit that "
        "carried it (the state now, at the move colony's item times saw). Items finished before the first version "
        "are not counted; an item renumbered reads as one gone and one new.",
        "Corrected counts helper jobs whose outcome the agent said, kept"
        + (f" from {day(min(said_from))}" if said_from else ": none kept") + "; a correction made without a "
        "helper job, or one never said, leaves no record."
        + (f" {unitemed} said corrected or redone name no item." if unitemed else "")
        + (f" {unstarted} could not be timed by their start (transcript gone): placed at their outcome's time."
           if unstarted else ""),
        "Sent back counts the person's Not yet on the board" + (f", the first kept {day(min(told_from))}" if told_from
                                                                else ", none kept")
        + "; one given in conversation instead leaves no record.",
        "Items differ in size: a readout beside the person's eye, not a score.",
    ]
    return Output(["project", "week to", "finished", "corrected", "reopened", "sent back", "any"], rows, notes)
