"""The architect (R211, R213, R215) reads a project's work in a fresh read-only session where a mistake doesn't show
by itself and the reading is small beside the work it steers. Its notes go to the project's lead.

Why: the top models now pass the level the work was shaped around, yet every way to them is the lead's own call (a
failure it sees, a decision it judges large), and a lab's costliest misses are the ones it cannot see: an approach that
works and is wrong, an item that should not exist, a simpler path nobody thought of. Items share an idea that,
if wrong, changes all of them; read one at a time, that mistake never shows. So the architect is handed the plan to
read as one, and comes back where it asked to, or where an item is in trouble.

Its moments, decided by colony's own records, no model call (due()); when several are due, trouble first, then a
look, then the plan:
- the plan reading, at finished versions: once for every project when it next moves (a fresh plan once it has stood
  SETTLE unchanged, or one of its items started; a project read before counts as read); after that, when a milestone
  closes (every item finished, one of them since the last reading), as the next one is chosen (R242, the person's yes,
  Dec 9); and, as the backstop for a milestone that runs long, when what is at stake since its last reading passes
  LEVEL dollars: what the items finished since then used (R196's item use: the
  agent's own share and its helpers', every program), plus the open items it has not seen (not on hold) at the
  project's median per finished item (the colony's where the project has fewer than FEW). It shows the lead its
  project as one thing on one screen (what the vision asks, how the plan serves it, how its parts hang together, how
  the work has gone) and asks at most two questions, nothing owed back (R301, the person's direction of Dec 16: a
  strong agent decides better from a clear overview than from changes to take up). With nothing open, it shows the
  plan as built. A rewritten vision makes the open plan unseen again; new unseen items settle first, as a fresh plan
  does. After the first, at most one plan reading a project every SPACED, whatever closes in between (the person's
  pick, Dec 13: one project closing a milestone every 25 minutes had $177 of readings in a day, against a few dollars
  of its own work);
- a look: each plan reading ends naming at most NAMED open items it wants to see before they are built
  (`Before building: R4, R7`, or none); as each goes in progress, one look at it alone: go, or what to change. Once
  an item; a pick stands through later readings until its item starts or closes;
- trouble, one diagnosis of one item, once an item for each cause: back from finished RETURNS or more times (each later
  return, one more: board.moved counts them); its helper jobs said corrected or redone CORRECTED or more times
  (jobs.outcomes); in progress and its helper use so far past COSTLY times the median finished item (looked at at most
  hourly while items are in progress: reading the transcripts takes seconds). It leaves the plan's bookkeeping (what
  is seen, what is counted) as it was: it read one item, not the plan.

One brake, on plan readings only: none while the lead has not answered the last one's note (`colony noted`). What the
lead changed after one is no brake: with an overview, changing nothing is a normal answer and says nothing of the
reading's worth (R301; two in a row with nothing taken up once stopped them). Every COMPARE-th answered plan reading
across the colony also goes, with the same brief, to the workhorse (the routine pick of the seat's program): its notes
kept beside the reading's and in the log (compare_of), sent to no one, touching no state.

The pool places the visit among step-up picks within two points of the strongest pick the project's own week limits
allow (R294). Turbo weeks come first, then weeks within tolerance of the furthest-behind eligible week. Within a zone,
the lowest pace-weighted share of a week wins, falling back to the cheapest per task if a share is unknown. A pick more than
two points ahead takes the seat outright. The visit waits if the selected model is spent or a spent model scores
more than two points above it. It also waits where the selected program's builds pause, so a reading never draws
the person's credits. RETRY after a failed one of any kind, one at a time across the colony, none for a paused
project, off unless the person turns the `architect` setting on. A roadmap shared by several projects is read once,
its state kept beside the plan and its note sent to the declared lead (lead.py).

Kept beside the plan: .board/architect.json (state), .board/architect.jsonl (one line per visit, attempts and
comparisons too) and .board/architect/ID.md (the notes; ID-workhorse.md a comparison's). The colony's count of
answered plan readings: architect-count.json in the board's home.
"""
import fcntl
import hashlib
import json
import os
import re
import secrets
import statistics
import threading
import time
from pathlib import Path

from . import board

SPACED = 6 * 3600           # after the first plan reading, at most one a project this often, whatever closes between
LEVEL = 600.0               # dollars at stake since the last plan reading that make the next one due with no milestone
#                             closed: the backstop for one that runs long (R242: $200 before, when money alone set it)
FEW = 3                     # finished items with their use on record below which the colony's median stands in
NAMED = 2                   # open items a plan reading may name to see before they are built
RETURNS = 2                 # an item back from finished this many times gets a diagnosis of its own
CORRECTED = 2               # ...its helper jobs said corrected or redone this many times
COSTLY = 4                  # ...in progress, its use so far past this many times the median finished item
FLOOR = 50.0                # ...and past this many dollars: a project of small items (colony's median is $3.50)
                            # would otherwise have most real items read as costly, each reading worth more than it
COMPARE = 3                 # every third answered plan reading across the colony also goes to the workhorse
SETTLE = 20 * 60            # seconds a plan's unseen set stands unchanged before it is read (unless one starts)
HOURLY = 3600               # how often the use of items in progress is looked at
HELD = 15 * 60              # a reading due but held, or finished items whose use is not yet kept: looked at again
RETRY = 6 * 3600            # seconds after a failed one
LOST = 3600                 # a visit marked running this long ago was lost (the call itself stops at 30 minutes)
LOOKED = 60                 # one under way is looked at this often: its board restarted, it is lost at once
FINISHED = ("done", "verify")
OPEN = ("todo", "doing")
TROUBLE = ("failure", "corrected", "costly")
WEEKS = 4                   # a plan reading's history: items added and finished in each of the last four weeks
WAITING = 8                 # ...and at most this many open items, those waiting longest since they were added
BEFORE = re.compile(r"^\W*before building\W*:\s*(.*)$", re.I)

_busy = threading.Lock()                # one visit at a time across the colony
_state_lock = threading.Lock()


# ---------------------------------------------------------------- where it keeps things

def _home(root):
    """Beside the plan: a shared project's members read one roadmap, so it is read once, whoever leads it now."""
    from . import lead
    try:
        return lead.plan_root(root)
    except Exception:
        return Path(root)


def state_path(root):
    return _home(root) / ".board" / "architect.json"


def notes_path(root, vid):
    return _home(root) / ".board" / "architect" / f"{vid}.md"


def count_path():
    return board.home() / "architect-count.json"


def state(root):
    try:
        return json.loads(state_path(root).read_text())
    except (OSError, ValueError):
        return None


def _save(root, st):
    board.save_json(state_path(root), st)


def visits(root):
    """Every visit and attempt, oldest first; a comparison's line carries compare_of."""
    return board.read(_home(root), "architect.jsonl")


def on():
    return bool(board.registry()["settings"].get("architect"))


def lead_of(root):
    """The project the note goes to: a shared project's declared lead, else the project itself."""
    from . import lead
    try:
        return Path(lead.info(root)["lead"])
    except Exception:
        return Path(root)


def _is_lead(root):
    return str(lead_of(root)) == str(Path(root).resolve())


# ---------------------------------------------------------------- the seat

def _rank(program, model, effort=None):
    """A model's benchmark score: at this effort where it was measured there, else its best; None while unmeasured."""
    from . import bench
    try:
        entries = bench.scored(program).get(model) or []
    except Exception:
        return None
    at = [e["index"] for e in entries if effort and e.get("effort") == effort]
    return at[0] if at else max((e["index"] for e in entries), default=None)


def strongest(root=None, *, tier="step-up", available_at=None):
    """Choose among each program's picks at the given tier within SPREAD points of the highest score. Prefer the lowest pool
    zone, then the lowest pace-weighted share of a week in that zone. Use the cheapest per task if any of those
    shares is unknown. With root, exclude programs past the project's own week limit.
    With available_at, skip stopped programs and spent models at that time. Return the pick, or None."""
    from . import intelligence, pool, providers, selection, turbo, usage
    picks = []
    preferred = root and pool.worker_priority(root, available_at)
    only = root and pool.workers_only(root, available_at)
    for key, p in providers.PROVIDERS.items():
        try:
            if not (providers.usable(p) and providers.supplies(p, "consult")):
                continue
            if root and key != preferred and pool._limited(root, key):
                continue
            if available_at is not None and stopped(key, available_at):
                continue
            chosen = selection.resolve(key, tier)
            if available_at is not None and chosen["model"] in usage.spent(key, available_at):
                continue
        except Exception:
            continue
        rank = _rank(key, chosen["model"], chosen.get("effort"))
        cost = (chosen.get("evidence") or {}).get("cost")
        picks.append((-1 if rank is None else rank, cost if isinstance(cost, (int, float)) else None,
                      {"program": key, "model": chosen["model"], "effort": chosen.get("effort") or ""}))
    if not picks:
        return None
    top = max(rank for rank, _, _ in picks)
    near = [x for x in picks if x[0] >= top - intelligence.SPREAD]
    for rank, _, pick in near:
        if rank >= 0 and pick["program"] == preferred:
            return pick
    if only:
        return None  # no eligible match at the required score
    now = time.time() if available_at is None else available_at
    if len(near) > 1:
        state, settings = turbo.load(), board.registry()["settings"]
        weeks = {pick["program"]: pool.week_position(pick["program"], now) for _, _, pick in near}
        zones = pool.routing_zones(weeks, state, settings, now)
        best_zone = min(zones.values())
        near = [x for x in near if zones[x[2]["program"]] == best_zone]
    if len(near) == 1:
        return near[0][2]
    prices = []
    for rank, cost, pick in near:
        key = pick["program"]
        share = pool.weighted_share(key, cost, weeks[key], now)
        if share is None:
            break
        prices.append((share, -rank, pick))
    else:
        return min(prices, key=lambda x: x[:2])[2]
    return min(near, key=lambda x: (x[1] is None, x[1] or 0, -x[0]))[2]


def seat(root=None):
    """Who reads for this project under the pool placement and week limits in strongest()."""
    return strongest(root)


def workhorse(program):
    """The comparison's reader: the routine pick of the seat's program. {"program", "model", "effort"} or None."""
    from . import selection
    try:
        chosen = selection.resolve(program, "routine")
    except Exception:
        return None
    return {"program": program, "model": chosen["model"], "effort": chosen.get("effort") or ""}


def waits(program, model, clock):
    """Return the latest reset that holds the visit, or None. Auto drops spent models from its picks, so wait for
    a spent model in any program if it is the selected model or scores more than SPREAD points above it. If the
    selected model is unmeasured, wait for any spent model."""
    from . import intelligence, providers, usage
    mine, until = _rank(program, model), []
    for key in providers.PROVIDERS:
        try:
            spent = usage.spent(key, clock)
        except Exception:
            continue
        for m, lifts in spent.items():
            theirs = _rank(key, m)
            if (key == program and m == model) or mine is None or (theirs is not None and theirs > mine + intelligence.SPREAD):
                until.append(lifts)
    return max(until) if until else None


def stopped(program, now):
    """Why the seat's program starts no reading now, or None: a window of its week stands at the point where its
    builds pause (usage.builds_stop), which is short of the limit where the person set colony not to draw their
    credits. A reading is never what draws them (the second reading of this item's own plan, Nov 30: the seat's model
    had room, its program did not, and a visit was still due)."""
    from . import usage
    try:
        return usage.builds_stop(program, now)
    except Exception:
        return None


# ---------------------------------------------------------------- what is at stake

def _vision(road):
    return hashlib.sha1((road["vision"] or "").strip().encode()).hexdigest()[:16]


def signature(road):
    """The roadmap's item states (held or not) and its vision's text: what due() turns on, cheap to compare every
    pass."""
    its = [(i["id"], i["state"], bool(i.get("held"))) for m in road["milestones"] for i in m["items"]]
    return hashlib.sha1(json.dumps([_vision(road), its]).encode()).hexdigest()[:16]


def _member_roots(root):
    from . import lead
    try:
        return [Path(m) for m in lead.info(root)["members"] if Path(m).exists()] or [Path(root)]
    except Exception:
        return [Path(root)]


def _total(rec, *, include_lead=False):
    """Dollars an item's helpers used, or the recorded total for the plan's stake."""
    helpers = sum((rec.get("helpers") or {}).values())
    return helpers + sum((rec.get("lead") or {}).values()) if include_lead else helpers


def uses(root, *, include_lead=False):
    """What each finished item of this plan used, in dollars, as kept (jobs.item_uses), its members' folders summed."""
    from . import jobs
    out = {}
    for r in _member_roots(root):
        try:
            for iid, rec in jobs.item_uses(r).items():
                out[iid] = out.get(iid, 0.0) + _total(rec, include_lead=include_lead)
        except Exception:
            continue
    return out


def median(root, own=None, *, include_lead=False):
    """Median finished-item helper dollars, with lead estimates included for the plan's stake.
    Use the colony's records if fewer than FEW project records have positive costs. Return None if none do."""
    from . import jobs
    own = [v for v in (uses(root, include_lead=include_lead) if own is None else own).values() if v > 0]
    if len(own) < FEW:
        own = []
        for p in board.projects():
            try:
                own += [t for rec in jobs.item_uses(p).values() if (t := _total(rec, include_lead=include_lead)) > 0]
            except Exception:
                continue
    return statistics.median(own) if own else None


def stake(root, road, st, unseen=None):
    """What is at stake since the last plan reading: {"dollars", "spent", "unseen", "median", "done", "missing"}: the
    items finished since (not counted then) and what they used, the open items unseen at the median, and the finished
    ones whose use is not kept yet."""
    every = [i for m in road["milestones"] for i in m["items"]]
    counted = set(st.get("counted") or [])
    done = [i["id"] for i in every if i["state"] in FINISHED and i["id"] not in counted]
    used = uses(root, include_lead=True)
    med = median(root, used, include_lead=True)
    unseen = (st.get("unseen") or []) if unseen is None else unseen
    spent = sum(used.get(i, 0.0) for i in done)
    return {"dollars": round(spent + len(unseen) * (med or 0), 2), "spent": round(spent, 2), "unseen": len(unseen),
            "median": round(med, 2) if med else None, "done": done, "missing": [i for i in done if i not in used]}


# ---------------------------------------------------------------- when

def _read_before(root):
    """Whether a plan, phase or end reading was ever answered for this plan (R211, R213's kinds)."""
    try:
        return any(v.get("kind") in ("plan", "phase", "end") and not v.get("error") and not v.get("compare_of")
                   for v in visits(root))
    except Exception:
        return False


def closed(road, done):
    """The milestones that closed since the last plan reading: every item finished, one of them since (R242)."""
    since = set(done)
    return [m["id"] for m in road["milestones"] if m["items"] and all(i["state"] in FINISHED for i in m["items"])
            and any(i["id"] in since for i in m["items"])]


def _first(road, now):
    states = {i["id"]: i["state"] for m in road["milestones"] for i in m["items"]}
    done = sorted(i for i, s in states.items() if s in FINISHED)
    return {"first": now, "had_done": bool(done), "start": states, "moved": False,
            "seen": done, "counted": done, "unseen": [], "unseen_since": now, "diagnosed": {},
            "running": None, "answered_at": None, "failed_at": None, "sig": None, "wake": None, "vision": _vision(road)}


def _fill(root, st, road=None):
    """The keys R215 added, on a state kept before it: a plan answered before counts as read; one never read is read
    when it next moves, so its moves before (R211 waited for eight unseen items) are not counted."""
    if "read" not in st:
        st["read"] = bool(st.get("answered_at")) or _read_before(root)
        if not st["read"] and road is not None:
            states = {i["id"]: i["state"] for m in road["milestones"] for i in m["items"]}
            st.update(moved=False, start=states, had_done=bool(st.get("had_done")) or any(
                s in FINISHED for s in states.values()))
    for k, v in (("named", {}), ("looked", []), ("troubled", {}), ("plan_note", None), ("diagnosed", {})):
        st.setdefault(k, v)
    return st


def returns(root, iid):
    """How many times this item has come back from finished to in progress, and when last: board.moved counts them."""
    try:
        rec = (board.item_times(root) or {}).get(iid) or {}
    except Exception:
        rec = {}
    return rec.get("returns") or 0, rec.get("returned_at")


def _failing(root, ids, st):
    """(item id, its returns) where a failure reading is due: in progress now, back from finished RETURNS or more
    times, and not read at that count; the one returned longest ago first. Else None."""
    try:
        recs = board.item_times(root) or {}
    except Exception:
        return None
    read = st.get("diagnosed") or {}
    stuck = sorted((r.get("returned_at") or 0, i["id"], r.get("returns") or 0) for i in ids if i["state"] == "doing"
                   for r in [recs.get(i["id"]) or {}]
                   if (r.get("returns") or 0) >= RETURNS and read.get(i["id"], 0) < r["returns"])
    return stuck[0][1:] if stuck else None


def corrections(root, iid=None):
    """The agent's word on helper jobs said corrected or redone, by item ({iid: [words]}), or one item's list."""
    from . import jobs
    out = {}
    for r in _member_roots(root):
        try:
            for w in jobs.outcomes(r).values():
                if w.get("outcome") in ("corrected", "redone") and w.get("item") and w["item"] != jobs.NONE:
                    out.setdefault(w["item"], []).append(w)
        except Exception:
            continue
    return out.get(iid, []) if iid else out


def _corrected(root, ids, st):
    """(item id, how many) where a diagnosis is due for corrected or redone helper work: an open item, CORRECTED or
    more of its jobs said so, not read for this cause; the first in the plan's order. Else None."""
    said, done = corrections(root), set((st.get("troubled") or {}).get("corrected") or [])
    hit = [(i["id"], len(said[i["id"]])) for i in ids if i["state"] in OPEN and i["id"] not in done
           and len(said.get(i["id"]) or []) >= CORRECTED]
    return hit[0] if hit else None


def _costly(root, ids, st, now, wakes):
    """(item id, its helper use so far, the median) where an item in progress has used more than COSTLY times the median
    finished item, not read for this cause. Its use is read at most HOURLY (jobs.item_use reads transcripts: due()
    runs in its own thread, never the watcher's pass); between, what was read stands, and a wake is set for the next.
    A held item is excluded until work resumes."""
    from . import jobs
    done = set((st.get("troubled") or {}).get("costly") or [])
    doing = [i["id"] for i in ids if i["state"] == "doing" and not i.get("held") and i["id"] not in done]
    if not doing:
        return None
    med = median(root)
    if not med:
        return None
    # Lead transcript buckets can span several items and upkeep. Compare helper dollars on both sides,
    # including for older finished records, and use a new cache key to discard mixed hourly totals.
    sample = st.get("costly_helpers")
    if not sample or now - sample["at"] >= HOURLY:
        seen = {}
        for r in _member_roots(root):
            try:
                for iid, rec in jobs.item_use(r, doing, now, include_lead=False).items():
                    seen[iid] = round(seen.get(iid, 0.0) + _total(rec), 2)
            except Exception:
                continue
        sample = st["costly_helpers"] = {"at": now, "totals": seen}
        st.pop("costly_at", None)
        st.pop("costly_seen", None)
    wakes.append(sample["at"] + HOURLY)
    hit = [(i, sample["totals"][i], round(med, 2)) for i in doing
           if sample["totals"].get(i, 0) > max(COSTLY * med, FLOOR)]
    return hit[0] if hit else None


def _trouble(root, ids, st, now, wakes, open_ids):
    stuck = _failing(root, ids, st)
    if stuck:
        return {"kind": "failure", "items": [stuck[0]], "open": open_ids, "returns": stuck[1]}
    hit = _corrected(root, ids, st)
    if hit:
        return {"kind": "corrected", "items": [hit[0]], "open": open_ids, "count": hit[1]}
    hit = _costly(root, ids, st, now, wakes)
    if hit:
        return {"kind": "costly", "items": [hit[0]], "open": open_ids, "use": hit[1], "median": hit[2]}
    return None


def _looking(ids, st, open_ids):
    """A look due: an item the last plan reading named, now in progress, not yet looked at."""
    looked = set(st.get("looked") or [])
    for i in ids:
        vid = (st.get("named") or {}).get(i["id"])
        if vid and i["state"] == "doing" and i["id"] not in looked:
            return {"kind": "look", "items": [i["id"]], "open": open_ids, "reading": vid}
    return None


def brakes(root, st):
    """Why no plan reading starts now though one is due, or None: ("held", …) while the lead has not answered the last
    one's note."""
    nid = st.get("plan_note")
    if not nid:
        return None
    try:
        notes = board.notes(lead_of(root))
    except Exception:
        notes = []
    if any(n["id"] == nid and not n.get("addressed_at") for n in notes):
        return "held", f"the lead has not answered note {nid}"
    return None


def due(root, now=None):
    """None, or what the architect should read now: {"kind": "plan"|"look"|"failure"|"corrected"|"costly", "items",
    "open": the open ids}, a plan's with "done" (finished since its last reading), "stake" and "first", a look's with
    "reading" (the plan reading that named it), a trouble's with its measure. No model is called; it keeps its own
    bookkeeping (first sight, the plan's timer, what was read) in the state file. The rules are roadmap/R215.md's
    Shape; trouble first, then a look, then the plan."""
    root = Path(root)
    now = time.time() if now is None else now
    if not on() or board.paused(root):
        return None
    road = board.roadmap(root)
    ids = [i for m in road["milestones"] for i in m["items"]]
    if not road["vision"] or not ids:
        return None
    with _state_lock:
        st = _fill(root, state(root) or _first(road, now), road)
        what, wake = _decide(root, road, ids, st, now)
        st.update(sig=signature(road), wake=wake)
        _save(root, st)
    return what


def _under_way(run):
    """Whether the process a visit was started in still runs. A restart of the board ends its visits with it (Dec 22:
    a look cut off that way waited out the hour). One marked before this was kept counts as under way."""
    try:
        os.kill(run["pid"], 0)
    except KeyError:
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        pass
    return True


def _decide(root, road, ids, st, now):
    states = {i["id"]: i["state"] for i in ids}
    open_ids = [i["id"] for i in ids if i["state"] in OPEN]
    ahead = [i["id"] for i in ids if i["state"] in OPEN and not i.get("held")]
    if st.setdefault("vision", _vision(road)) != _vision(road):
        # the vision was rewritten: the plan under it is new to the reader again, whatever it saw before
        st.update(vision=_vision(road), seen=[i for i in st["seen"] if i not in set(open_ids)])
    # the plan's timer: the open items not yet seen that can still change (one on hold is built and waits on a
    # reading: context for the reader, never what makes a plan new), and since when that set has stood as it is
    unseen = [i for i in ahead if i not in set(st["seen"])]
    if unseen != st.get("unseen"):
        st.update(unseen=unseen, unseen_since=now)
    if not st.get("moved"):
        st["moved"] = any(s in ("doing",) + FINISHED and st["start"].get(i) != s for i, s in states.items())
    st["named"] = {i: v for i, v in (st.get("named") or {}).items() if states.get(i) in OPEN}
    run = st.get("running")
    if run and now - run["at"] < LOST and _under_way(run):
        return None, now + LOOKED if run.get("pid") else run["at"] + LOST
    failed = st.get("failed_at")
    if failed and now - failed < RETRY:
        return None, failed + RETRY
    wakes = []
    what = (_trouble(root, ids, st, now, wakes, open_ids) or _looking(ids, st, open_ids)
            or _plan(root, road, st, now, unseen, open_ids, states, wakes))
    if what:
        s = seat(root)
        lifts = waits(s["program"], s["model"], now) if s else None
        if not s or lifts or stopped(s["program"], now):
            return None, lifts or now + RETRY
    return what, min(wakes) if wakes else None


def _plan(root, road, st, now, unseen, open_ids, states, wakes):
    """The plan reading, where it is due: the first once the project moves (a fresh plan once settled), then when a
    milestone closes, or by money at stake past LEVEL, no sooner than SPACED after the last, new unseen items settled
    first; the brakes hold it."""
    settled_at = st["unseen_since"] + SETTLE
    settled = now >= settled_at or any(states.get(i) == "doing" for i in unseen)
    at = stake(root, road, st, unseen)
    if not st["read"]:
        fresh = not st["had_done"]
        if not (st["moved"] or (fresh and unseen and settled)):
            if fresh and unseen:
                wakes.append(settled_at)
            return None
    else:
        if at["missing"]:
            wakes.append(now + HELD)                   # finished, its use not kept yet (jobs.keep_use, every ten minutes)
        if not closed(road, at["done"]) and at["dollars"] <= LEVEL:
            return None
        last = st.get("answered_at") or 0
        if now < last + SPACED:
            wakes.append(last + SPACED)                # due, and read again once the spacing has passed
            return None
        if unseen and not settled:
            wakes.append(settled_at)
            return None
    brake = brakes(root, st)
    if brake:
        if brake[0] == "held":
            wakes.append(now + HELD)                   # a `colony noted` moves nothing on the roadmap: look again
        return None
    return {"kind": "plan", "items": unseen + at["done"], "done": at["done"], "open": open_ids,
            "stake": {k: at[k] for k in ("dollars", "spent", "unseen", "median")}, "first": not st["read"],
            "closed": closed(road, at["done"]) if st["read"] else []}


# ---------------------------------------------------------------- the brief and the note

def _roadmap_text(road, marks, counts=None):
    """The plan for the brief: each milestone with its own lines (its purpose, showing, result: R245) and, for one
    being worked, colony's nightly count of its open items (reckoning.py), then its items."""
    from . import reckoning
    out, counts = [], counts or {}
    for m in road["milestones"]:
        if not m["items"]:
            continue
        out.append(f"### {m['id']}" + (f" — {m['title']}" if m["title"] else "") + f" ({m['kind']})")
        if m.get("about"):
            out.append(m["about"])
        if m["id"] in counts:
            out.append(f"(colony's nightly count) {reckoning.line(counts[m['id']])}")
        for it in m["items"]:
            out.append(f"- {it['id']} [{board.LABEL.get(it['state'], it['state'])}"
                       + (", on hold" if it.get("held") else "") + f"] {it['text']}"
                       + (f"   ← {marks[it['id']]}" if it["id"] in marks else ""))
    return "\n".join(out)


def _counts(root):
    """The plan's nightly counts, where colony keeps them (reckoning.py); none where it can't be read."""
    from . import reckoning
    try:
        return reckoning.figures(root)
    except Exception:
        return {}


def _days(secs):
    n = int(secs // 86400)
    return "under a day" if n < 1 else f"{n} day" + ("s" if n > 1 else "")


def _history(root, road, now=None):
    """How the work has gone, for a plan reading's brief (R301): the items added and finished in each of the last WEEKS
    weeks, and the open items waiting longest since they were added, from the dates the board keeps for each item
    (board.item_times: the plan's history in git, then each move as the board saw it). Every seat reads it here: a
    Claude seat has no shell to read git with. "" where the plan has no history in git, or it can't be read."""
    now = time.time() if now is None else now
    try:
        if not board.git(root, "log", "-1", "--format=%H", "--", "ROADMAP.md").strip():
            return ""
        recs = board.item_times(root) or {}
    except Exception:
        return ""
    its = {i["id"]: i for m in road["milestones"] for i in m["items"]}
    recs = {i: r for i, r in recs.items() if i in its and r.get("created")}
    if not recs:
        return ""
    week = 7 * 86400
    out = ["Added and finished across the whole plan, by week (colony's dates for each item: the plan's history in git, "
           "then each move as the board saw it):"]
    for k in range(WEEKS):
        lo, hi = now - (k + 1) * week, now - k * week
        added = sum(lo < r["created"] <= hi for r in recs.values())
        finished = sum(r["state"] in FINISHED and lo < (r.get("at") or 0) <= hi for r in recs.values())
        out.append(f"- {'the last 7 days' if not k else f'{7 * k + 1} to {7 * k + 7} days ago'}: {added} added, "
                   f"{finished} finished")
    waiting = sorted((r["created"], i) for i, r in recs.items() if r["state"] in OPEN)[:WAITING]
    if waiting:
        out.append("Open items waiting longest since they were added:")
        for created, i in waiting:
            r = recs[i]
            out.append(f"- {i}: added {_days(now - created)} ago; {board.LABEL.get(r['state'], r['state'])} for "
                       f"{_days(now - (r.get('at') or created))}" + (", on hold" if its[i].get("held") else ""))
    return "\n".join(out)


def _when(at):
    """A moment as the person's clock shows it."""
    return time.strftime("%a %b %-d, %H:%M", time.localtime(at)) if at else "at a time not recorded"


def _words(root, details, shown):
    """Where the person's own words are on record (the first reading, Nov 30: two such files settled points it would
    otherwise have left open, and the brief had named none)."""
    kept = [f"beside an item's details ({shown(details)}/R#.words.md)"] if any(details.glob("R*.words.md")) else []
    kept += [f"their {what_} ({shown(root / '.board' / name)})" for what_, name in
             (("notes to the agent", "notes.jsonl"), ("answers to questions put to them", "gates.jsonl"))
             if (root / ".board" / name).is_file()]
    return ((f"The person's own words are on record: {'; '.join(kept)}. Read them where what you say turns on what the "
             "person wants. What you still lack, and the project's agent has, is its conversations with the person: "
             "where what you say may turn on something said there, say so.") if kept else
            ("You lack one thing the project's agent has: its conversations with the person. Where what you say may turn "
             "on something said there, say so."))


def _where(root):
    """The plan's details folder, and how a path is shown to the reader (under the project's folder: relative)."""
    from . import lead
    folder = board.workdir(root)
    details = lead.plan_path(root).parent / lead.DETAILS
    return folder, details, lambda p: str(p.relative_to(folder)) if p.is_relative_to(folder) else str(p)


def brief(root, what):
    """The architect's brief, written by colony (the lead writes none of it): the person's vision, the whole roadmap
    with what finished since the last reading and what is new to it marked, how the work has gone, what to read, and
    the task. A look's and a trouble's are their own (look(), diagnosis())."""
    root = Path(root)
    if what["kind"] in TROUBLE:
        return diagnosis(root, what)
    if what["kind"] == "look":
        return look(root, what)
    road = board.roadmap(root)
    folder, details, shown = _where(root)
    done, first = list(what.get("done") or []), bool(what.get("first"))
    built = not what.get("open")
    marks = {i: "finished since your last reading" for i in done}
    if not first:
        marks.update({i: "new to you" for i in what["items"] if i not in done})
    files = [shown(details / f"{i}.md") for i in done if (details / f"{i}.md").is_file()]
    read = (("Every item is finished: the roadmap above is the plan as built. " if built else "")
            + (f"The items marked finished since your last reading are what was built since; their details files: "
               f"{', '.join(files) or 'none (their lines above are all there is)'}. " if done else "")
            + f"An item's details are in {shown(details)}/R#.md where it has one.")
    from . import nest
    try:
        shared = nest.review(root)
    except (OSError, ValueError, KeyError):
        shared = ""  # a missing nestmate's records must not block a plan reading
    counts, story = _counts(root), _history(root, road)
    shown_by = (("the counts and the history above" if story else "the counts above")
                if any(m["items"] and m["id"] in counts for m in road["milestones"]) else
                "the history above" if story else "")
    history = ((f"{shown_by}, for " if shown_by else "") + "what was added against finished, from where, and what has "
               "waited longest" + ("" if shown_by else ", as far as the plan's files show"))
    if built:
        shape = ["what the vision now has from this plan, and what it still lacks",
                 "what was built that the vision did not need",
                 "what held and what failed (an idea, an assumption, something left half-done)",
                 f"how the work went: {history}"]
    else:
        shape = ["what the vision asks",
                 "how the milestones and items serve it, and which serve it little or not at all (for the open "
                 "milestone: what its arrival does not need)",
                 "how the parts hang together: what shares an idea or code, what waits on what, what says the same "
                 "thing twice",
                 f"how the work has gone: {history}. Where a stretch stands out, weigh the time and cost against "
                 "what became usable and the quality it required. Growth alone says little"]
        if done:
            shape.append("what the work finished since your last reading shows that the plan ahead has not taken in")
        if len(what.get("closed") or []) > 1:
            shape.append(f"{', '.join(what['closed'])} closed since your last reading, and the plan went on without one: "
                         "how the milestones chosen since serve the vision, and what the next could serve and leave out")
        elif what.get("closed"):
            shape.append(f"{', '.join(what['closed'])} closed since your last reading, so the next milestone is being "
                         "chosen: what it could serve, and what it could leave out")
    task = ["Step back and show the project's agent its project as one thing, the way someone who has read all of it "
            "would brief a person deep in the work. One screen:\n" + ";\n".join(f"- {s}" for s in shape) + ".",
            "Facts, each naming the file or record it rests on. The agent knows its items: show the structure, not the "
            "list. Don't praise, and don't tell the agent what to do or how to work.",
            "Then, only where something seems worth considering, ask it: at most two questions, each one sentence ending "
            "in '?', with the evidence behind it and what you are unsure of. Where nothing is, ask nothing."]
    if not built:
        task.append(f"End with one line of its own: `Before building: R4, R7`, naming at most {NAMED} open items you want "
                    "to see once more before they are built (colony brings you in for one look as each is started), or "
                    "`Before building: none`.")
    task.append(_words(root, details, shown))
    about = ("a finished plan, looked back on as built" if built else "a plan before it is built" if first else
             "a plan: what was finished since your last reading, and what is still to build")
    parts = [f"You are `architect · {root.name} · one reading`: the strongest model available to this colony, brought in "
             f"for one read-only reading of {about}. "
             "The project's own agent does the work on a capable but weaker model. It wrote this plan and cannot see its "
             "own blind spots: you are here for what it cannot see.",
             "## In the person's own words", road["vision"].strip() + _vision_notes(root),
             "## The roadmap", _roadmap_text(road, marks, counts),
             *(["## How the work has gone", story] if story else []),
             *([shared] if shared else []),
             "## What to read",
             read + f"\nRead under {folder}, read-only: the marked items' details files first, then whatever your "
             "judgement turns on (code, documents, results). Don't survey the project for its own sake.",
             "## Your task", "\n".join(task)]
    return "\n\n".join(parts)


def _vision_notes(root):
    """What left the vision for its notes file beside the plan, in the person's words: read with the vision, or it is
    read nowhere (R243, the architect's reading of Dec 9)."""
    f = Path(root) / "roadmap" / "vision-notes.md"
    try:
        text = f.read_text(errors="replace").strip()
    except OSError:
        return ""
    return f"\n\n### Kept beside the vision (roadmap/vision-notes.md)\n{text}" if text else ""


def _item(root, road, iid):
    """An item's line under its milestone, its details file and its running notes."""
    from . import worknotes
    folder, details, shown = _where(root)
    ms, it = next(((m, i) for m in road["milestones"] for i in m["items"] if i["id"] == iid), (None, None))
    line = (f"In {ms['id']}" + (f" — {ms['title']}" if ms["title"] else "") + f":\n- {iid} ["
            + board.LABEL.get(it["state"], it["state"]) + f"] {it['text']}") if it else f"- {iid}"
    detail = details / f"{iid}.md"
    notes = next((worknotes.path(r, iid) for r in [root] + _member_roots(root) if worknotes.path(r, iid).is_file()), None)
    read = (f"Its details: {shown(detail) if detail.is_file() else 'none (its line above is all there is)'}. Its running "
            f"notes, kept by everyone who worked on it: {shown(notes) if notes else 'none'}.")
    return line, read


def look(root, what):
    """A look's brief: one item the plan reading named, just started, read alone before it is built: go, or what to
    change. The vision, the item's line, its details and running notes, the reading's notes."""
    from . import lead
    root = Path(root)
    road = board.roadmap(root)
    folder, details, shown = _where(root)
    iid = what["items"][0]
    line, read = _item(root, road, iid)
    said = notes_path(root, what["reading"]) if what.get("reading") else None
    task = ["Look: build nothing, and change no file.",
            "- Should it be built as it stands? If so, answer with the single line `Go.`",
            "- If not: what to change before it is built. At most three points, the most consequential first, each naming "
            "the file where it rests on one, and what taking it up would cost.",
            "Say plainly where you are unsure, and what fact would settle it. Don't praise, don't restate the item, and "
            "don't advise on how the agent should work day to day.",
            _words(root, details, shown)]
    parts = [f"You are `architect · {root.name} · one look`: the strongest model available to this colony, brought in "
             f"for one read-only look at one item before it is built. Your reading of the plan named {iid} as one to see "
             "before it is built, and the project's own agent, which does the work on a capable but weaker model, has "
             "just started it. You are here for what it cannot see.",
             "## In the person's own words", road["vision"].strip() + _vision_notes(root),
             "## The item", line,
             "## What to read",
             read + (f" What you said of the plan then: {shown(said)}." if said and said.is_file() else "")
             + f" The whole plan: {shown(lead.plan_path(root))}.\n"
             f"Read under {folder}, read-only: those first, then whatever your judgement turns on (code, documents, "
             "results). Don't survey the project for its own sake.",
             "## Your task", "\n".join(task)]
    return "\n\n".join(parts)


def diagnosis(root, what):
    """A trouble reading's brief: one item read alone, to name why and the next step, its first paragraph by its cause
    (back from finished again, its helpers' work corrected or redone, its use far past the median). The vision, the
    item's line, its details and running notes, where the person's words are kept."""
    from . import lead
    root = Path(root)
    road = board.roadmap(root)
    folder, details, shown = _where(root)
    plan = lead.plan_path(root)
    iid, kind = what["items"][0], what["kind"]
    line, read = _item(root, road, iid)
    if kind == "corrected":
        said = corrections(root, iid)
        n = what.get("count") or len(said)
        about = "one item whose helpers' work keeps needing correction"
        cause = (f"Its helpers' work on {iid} has been said corrected or redone {n} times (the agent's word on each job)"
                 + (": " + "; ".join(f"{w['outcome']}" + (f" (found by {w['by']})" if w.get("by") else "")
                                     + (f", {w['why']}" if w.get("why") else "") for w in said[-5:]) if said else "")
                 + ".")
        why = "- Why does its work keep needing correction, as far as the evidence shows?"
    elif kind == "costly":
        about = "one item costing far more than this project's others"
        cause = (f"{iid} is in progress and has used ${what.get('use', 0):,.0f} in helper work so far at API prices. "
                 f"That exceeds {COSTLY} times the median helper cost of ${what.get('median') or 0:,.0f} for a finished item here.")
        why = "- Why is it costing this much, as far as the evidence shows, and is the way it is being built the right one?"
    else:
        n, last = returns(root, iid)
        n = what.get("returns") or n
        about = "one item that keeps coming back"
        cause = (f"It has called {iid} finished, and {iid} has come back to in progress {n} times"
                 + (f", last {_when(last)}" if last else "") + " (the agent's own reopening, a check that failed, or the "
                 "person's Not yet).")
        why = "- Why does this item keep failing its check, as far as the evidence shows?"
    if kind in ("corrected", "costly"):
        # on trial from Dec 22 (md24c25ee): three such readings took a failing requirement as given that a
        # later one found mostly unneeded. Out again if about five readings pass with none dropped or narrowed by it.
        why += "\n- What does the requirement it keeps failing or spending on protect, and what would go wrong without it?"
    task = ["Diagnose: build nothing, and change no file.", why,
            "- What is the next step?",
            "- What are you unsure of, and what fact would settle it?",
            "Answer with at most three points, the most consequential first, each naming the file where it rests on one. "
            "Don't praise, don't restate the item, and don't advise on how the agent should work day to day.",
            _words(root, details, shown)]
    parts = [f"You are `architect · {root.name} · one reading`: the strongest model available to this colony, brought in "
             f"for one read-only diagnosis of {about}. The project's own agent does the work on a capable but weaker "
             f"model. {cause} You are here for what it cannot see.",
             "## In the person's own words", road["vision"].strip() + _vision_notes(root),
             "## The item", line,
             "## What to read",
             read + f" The whole plan: {shown(plan)}.\n"
             f"Read under {folder}, read-only: those first, then whatever the evidence turns on (code, tests, results). "
             "Don't survey the project for its own sake.",
             "## Your task", "\n".join(task)]
    return "\n\n".join(parts)


def nothing(text):
    """An answer that is the single line `Go.`: a look's go-ahead, which tells no one."""
    said = (text or "").strip().strip("`*_ ").rstrip(".").strip().lower()
    return said == "go"


def named(text, road):
    """A plan reading's answer without its `Before building:` line, and the items that line names: those on the
    roadmap and open, at most NAMED, in its order."""
    states = {i["id"]: i["state"] for m in road["milestones"] for i in m["items"]}
    lines, out = (text or "").splitlines(), []
    for k in range(len(lines) - 1, -1, -1):
        m = BEFORE.match(lines[k])
        if m:
            for iid in re.findall(r"\bR\d+\b", m[1], re.I):
                iid = iid.upper()
                if states.get(iid) in OPEN and iid not in out:
                    out.append(iid)
            del lines[k]
            break
    return "\n".join(lines), out[:NAMED]


def _model_label(model):
    from . import bench
    try:
        name = bench.name(model)
    except Exception:
        name = model
    return f"{name} ({model})" if name and name != model else model


def note_text(what, model, path, nid, names=()):
    """The lead's note: what was read, by which model, where the notes are, and how to answer it: a look's and a
    diagnosis's in a form that can be counted (taken up N of M), a plan reading's with what, if anything, it changed."""
    who = f"{_model_label(model)}, the strongest model here, in one fresh read-only session"
    not_theirs = "It is a model's reading, not the person's word."
    answer = (f"Then `colony noted {nid} \"taken up N of M: …; left: … because …\"` (N of its M points; `taken up 0 of "
              f"M` where none). {not_theirs}")
    iid = what["items"][0] if what["items"] else ""
    if what["kind"] in TROUBLE:
        said = (f"{iid} has come back from finished to in progress {what.get('returns') or RETURNS} times"
                if what["kind"] == "failure" else
                f"helper work on {iid} has been said corrected or redone {what.get('count') or CORRECTED} times"
                if what["kind"] == "corrected" else
                f"{iid} has used ${what.get('use', 0):,.0f} in helper work, past {COSTLY} times this project's median "
                "helper cost for a finished item")
        return (f"{said[0].upper() + said[1:]}, so colony's architect read it once: {who}. Its diagnosis: {path}. Take up "
                f"the next step it names, or say what it lacked. {answer}")
    if what["kind"] == "look":
        return (f"You started {iid}, which colony's architect asked to see before it is built, so it has looked: {who}. "
                f"Its notes: {path}. Take up each point before you build on, or name the fact it lacked. {answer}")
    read = ("your finished plan as built, against the vision" if not what.get("open") else
            "your plan" + (f" and the {len(what['done'])} items finished since its last reading" if what.get("done") else ""))
    return (f"Colony's architect has read {read}: {who}. Its overview: {path}. It is there so you see the whole; weigh "
            "any question it asks, and take up only what you judge worth it. What would change the vision, drop a "
            "milestone or be costly to undo goes to the person as always. "
            + (f"It asked to see {', '.join(names)} before {'they are' if len(names) > 1 else 'it is'} built. Write "
               "each one's plan first, then mark it `[~]`: the reading begins at that mark. " if names else "")
            + f"Then `colony noted {nid} \"changed: … (or nothing)\"`. {not_theirs}")


# ---------------------------------------------------------------- the visit

def asked(root, kind="plan"):
    """What to read for a reading asked by hand: the plan, as due() would hand it, whatever the money at stake."""
    if kind != "plan":
        raise ValueError("a reading asked by hand is of the plan")
    road = board.roadmap(root)
    st = _fill(root, state(root) or _first(road, time.time()))
    every = [i for m in road["milestones"] for i in m["items"]]
    open_ids = [i["id"] for i in every if i["state"] in OPEN]
    unseen = [i["id"] for i in every if i["state"] in OPEN and not i.get("held") and i["id"] not in set(st["seen"])]
    at = stake(root, road, st, unseen)
    return {"kind": "plan", "items": unseen + at["done"], "done": at["done"], "open": open_ids,
            "stake": {k: at[k] for k in ("dollars", "spent", "unseen", "median")}, "first": not st["read"],
            "closed": closed(road, at["done"]) if st["read"] else []}


def _counted():
    """One more answered plan reading across the colony: how many now."""
    path = count_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            n = int(json.loads(path.read_text()).get("plans") or 0)
        except (OSError, ValueError, AttributeError):
            n = 0
        board.save_json(path, {"plans": n + 1})
    return n + 1


def _ask(s, text, root):
    from . import consult
    try:
        return dict(consult.ask(s["program"], text, s["model"], s["effort"], root) or {}, provider=s["program"],
                    model=s["model"])
    except Exception as err:
        return {"text": "", "cost": None, "error": f"{err.__class__.__name__}"}


def _compared_next():
    """Whether the next answered plan reading is a COMPAREth: decided as it starts, so the two run side by side."""
    try:
        n = int(json.loads(count_path().read_text()).get("plans") or 0)
    except (OSError, ValueError, AttributeError):
        n = 0
    return (n + 1) % COMPARE == 0


def rival(root, s, text, now):
    """The comparison (R215) begun: the same brief to the workhorse, at the same moment as the strongest's, so neither
    reads the other's answer (Dec 14: begun after it, the workhorse read the strongest's notes in the project and left
    out what they said, so it was judged on what was left). Where its program is stopped or its model spent, the skip."""
    from . import usage
    w = workhorse(s["program"])
    try:
        spent = (usage.spent(s["program"], now) or {}).get(w["model"]) if w else None
    except Exception:
        spent = None
    why = ("no workhorse" if not w else "its model is spent" if spent else
           "its program is at the point its builds pause" if stopped(s["program"], now) else None)
    pair = {"w": w, "skip": why, "box": {}, "thread": None, "program": s["program"]}
    if not why:
        pair["thread"] = threading.Thread(target=lambda: pair["box"].update(answer=_ask(w, text, root)), daemon=True)
        pair["thread"].start()
    return pair


def compare(root, what, pair, vid):
    """The comparison's notes beside the reading's, logged with compare_of; it sends no note and touches no state."""
    from . import consult
    w = pair["w"]
    rec = {"id": vid + "-workhorse", "at": board.now(), "kind": what["kind"], "compare_of": vid,
           "items": list(what["items"]), "program": pair["program"], "model": (w or {}).get("model"),
           "effort": (w or {}).get("effort"), "cost": None, "usage": None, "notes": None}
    if pair["skip"]:
        board.append(_home(root), "architect.jsonl", dict(rec, error=f"skipped: {pair['skip']}"))
        return rec
    pair["thread"].join()
    answer = pair["box"].get("answer") or {"text": "", "cost": None, "error": "no answer"}
    said = consult.answered(dict(answer, model=w["model"]))
    path = None
    if said:
        path = notes_path(root, vid + "-workhorse")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"# The workhorse's notes, beside {vid}.md · {what['kind']} · {board.now()}\n\n"
                        f"{_model_label(w['model'])} at {w['effort'] or 'its default'} effort, the same brief, one fresh "
                        f"read-only session, begun with the reading's. Read: {', '.join(what['items'])}.\n\n"
                        f"{answer['text'].strip()}\n")
    rec.update(cost=answer.get("cost"), usage=answer.get("usage"), notes=str(path) if path else None,
               error=None if said else (answer.get("error") or "no answer"), nothing=bool(said and nothing(answer["text"])))
    board.append(_home(root), "architect.jsonl", rec)
    return rec


def visit(root, what=None, now=None):
    """One reading, now, in this thread: due() decides unless `what` is given (its dict, or "plan" for asked()'s).
    The record logged, or None where no visit ran (nothing due, no seat, the strongest model spent)."""
    from . import consult, usage
    root = Path(root)
    now = time.time() if now is None else now
    what = asked(root, what) if what == "plan" else what or due(root, now)
    if not what:
        return None
    s = seat(root)
    if not s or waits(s["program"], s["model"], now) or stopped(s["program"], now):
        return None
    vid, began = "a" + secrets.token_hex(4), time.time()
    with _state_lock:
        st = _fill(root, state(root) or _first(board.roadmap(root), now))
        st["running"] = {"id": vid, "at": now, "pid": os.getpid()}
        _save(root, st)
    text, pair = "", None
    # the plan as it stood when the reading began: what it counts as read (Dec 14: work finished while it read was
    # counted as read, though the reading never saw it)
    road0 = board.roadmap(root)
    try:
        text = brief(root, what)
        if what["kind"] == "plan" and _compared_next():
            try:
                pair = rival(root, s, text, now)
            except Exception:
                pair = None
        answer = _ask(s, text, root)
    except Exception as err:
        answer = {"text": "", "cost": None, "error": f"{err.__class__.__name__}"}
    if pair and pair["thread"]:
        pair["thread"].join()                          # before this one's notes are written where the other could read them
    said = consult.answered(dict(answer, model=s["model"]))
    limit = None if said else consult.own_limit(dict(answer, model=s["model"]))
    if limit:                                          # as consult.past_spent marks it: Auto picks again everywhere
        try:
            clock = time.time()
            usage.mark_spent(s["program"], limit, usage.lifts(answer.get("error") or "", clock), clock)
            usage.repick()
        except Exception:
            pass
    road = board.roadmap(root)
    body, names = named(answer.get("text") or "", road) if said and what["kind"] == "plan" else (answer.get("text"), [])
    path = None
    if said:
        path = notes_path(root, vid)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"# The architect's notes · {what['kind']} · {board.now()}\n\n"
                        f"{_model_label(s['model'])} at {s['effort'] or 'its default'} effort, one fresh read-only "
                        f"session. Read: {', '.join(what['items'])}.\n\n{answer['text'].strip()}\n")
    quiet = said and nothing(body)
    nid = None
    if said and not quiet:
        nid = "n" + secrets.token_hex(4)
        board.add_note(lead_of(root), None, note_text(what, s["model"], path, nid, names), author="colony",
                       kind="architect", ident=nid)
    extra = {k: what[k] for k in ("returns", "count", "use", "median", "stake", "reading", "first") if k in what}
    rec = {"id": vid, "at": board.now(), "kind": what["kind"], "items": list(what["items"]), "program": s["program"],
           "model": s["model"], "effort": s["effort"], "cost": answer.get("cost"), "usage": answer.get("usage"),
           "error": None if said else (answer.get("error") or "no answer"), "notes": str(path) if path else None,
           "nothing": bool(quiet), "note": nid, **({"limit": limit} if limit else {}),
           **({"named": names} if said and what["kind"] == "plan" else {}), **extra}
    board.append(_home(root), "architect.jsonl", rec)
    end = now + (time.time() - began)                  # on the caller's clock: a reading takes minutes
    with _state_lock:
        st = _fill(root, state(root) or _first(road, now))
        st["running"] = None
        iid = what["items"][0] if what["items"] else None
        if said and what["kind"] in TROUBLE:
            # one item read, not the plan: what is seen and counted stand as they were
            if what["kind"] == "failure":
                st["diagnosed"][iid] = what.get("returns") or returns(root, iid)[0]
            else:
                st["troubled"].setdefault(what["kind"], []).append(iid)
        elif said and what["kind"] == "look":
            st["looked"].append(iid)
            st["named"].pop(iid, None)
        elif said:
            every = [i for m in road0["milestones"] for i in m["items"]]
            st.update(answered_at=end, read=True, vision=_vision(road0), seen=[i["id"] for i in every],
                      counted=[i["id"] for i in every if i["state"] in FINISHED], unseen=[], unseen_since=end,
                      # a pick stands until its item starts: a later reading adds its own, never drops one
                      named={**st["named"], **{i: vid for i in names if i not in set(st["looked"])}}, plan_note=nid)
        elif not limit:
            st["failed_at"] = end
        st["sig"] = None                               # looked at afresh on the next pass
        _save(root, st)
    if said and what["kind"] == "plan":
        from . import nest
        _counted()
        nest.suggest(root, text, body)
    if pair:
        try:
            compare(root, what, pair, vid)
        except Exception:
            pass
    return rec


def _look(root):
    try:
        what = due(root)
        if what:
            visit(root, what)
    except Exception:
        pass
    finally:
        _busy.release()


def check(root):
    """Called every monitor pass for each project: almost nothing while the roadmap's item states stand as they were
    and no timer of its own has come due (the plan's settling, the hourly look at items in progress, a held reading, a
    spent model's lift). When they move, a thread of its own reads the records (reading the helpers' transcripts takes
    seconds: never in the watcher's pass) and runs the visit if one is due. True where it started that look."""
    root = Path(root)
    if not on() or board.paused(root) or not _is_lead(root):
        return None
    st = state(root)
    if st and st.get("sig") == signature(board.roadmap(root)) and not (st.get("wake") and time.time() >= st["wake"]):
        return None
    if not _busy.acquire(blocking=False):
        return None                                    # another project's look or reading is under way: its turn next
    threading.Thread(target=_look, args=(root,), daemon=True, name="architect").start()
    return True
