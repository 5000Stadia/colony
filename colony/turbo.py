"""Turbo: when a program's weekly usage runs behind pace, colony turns its projects up so the week isn't wasted.

Turbo waits through the first 48 hours of a full week. A program 12, 9, 6 or 3 points behind pace on days 3
through 6 turns turbo on for its projects. Catching up turns it off. Pace aims for 99% by the hour before the reset.
For a week cut back in progress, the wait and the day thresholds scale to the time from the cut to the reset.
In a week's last stretch, its final day, it is judged by what its recent rate is on course to use by the reset, the
room it accepts leaving unused shrinking with the time left (running out then costs only the minutes left): turbo
stays on to the reset, idle projects hear hourly and start their next approved items early, and no new work is woken
while the week would run out well before the reset. At the reset what they started carries on as ordinary work.
Each project ticks what turbo means for it (going deeper on its queued work, research on a topic the person typed,
and stronger models, off unless they tick it: room is used by more work, not dearer models), and only projects with
queued work, or research ticked, are turned up.

It only ever adds to a project's work. Its note is quiet, and turbo itself wakes a console only at a moment it has
checked: idle, nothing typed, no one at it, nothing on the person's list that holds all its approved work (a wait
holds only its own item, a choice drawn on its screen all of it: R227), and its note says what waits; a note that
waits is let go once that changes, and an agent that answers there's nothing worth doing hears no more until its
roadmap changes shape.
Stronger models come through the idle reload, once a turbo episode, and leave the same way; nothing is written into
any instructions. Once a day, apart from the agent, the program's consultant writes each turned-up project research
advice: a report left in the project, with a quiet note for the agent to weigh. Off, it is nothing at all. It runs in
the watcher's minute with no tokens (the advice runs beside it); when a program's reading is missing or old it stays
off, and when the watcher can't keep it, it stands down.
"""
import hashlib
import itertools
import json
import secrets
import threading
import time
from pathlib import Path

from . import board, console, consult, providers, usage
from .jsonfiles import read_dict

HOUR, DAY = 3600, 86400
WEEK = 7 * DAY
BEHIND = (12, 9, 6, 3)  # points behind pace on days 3 through 6
FROM = 2 * DAY           # no judgement in the first two days
NO_FORECAST = 5          # the last day's band when there is no rate for a forecast
STALE = 12 * HOUR        # an older reading isn't trusted: turbo stays off (Claude's refreshes only while a console runs,
                         # so overnight it ages; an old reading only understates use, and the safe pause still guards)
FRESH = 15 * 60          # a turbo the watcher hasn't kept this long stands down
STRETCH = DAY            # a week's last stretch: its aim rises toward 100% at the reset, judged by its recent rate
RECENT = 3 * HOUR        # the rate a last stretch's forecast runs at: the last three hours'
GUARD = 15 * 60          # a last stretch wakes no new work where the week would run out this long before its reset
RAISE = 2                # positions toward Intelligence for a project that ticks stronger models
NUDGE = "[colony] You have an update from Colony."              # the watcher's own words for a colony note


# ---------------------------------------------------------------- pace and cadence

def window_start(resets_at, length, began):
    return began if began and resets_at - length < began[0] < resets_at else (resets_at - length, 0)


def expected(resets_at, now, length=WEEK, began=None):
    """Expected use at an even pace from the reset or cut through the next reset."""
    start, base = window_start(resets_at, length, began)
    return base + (100 - base) * max(0, min(1, (now - start) / (resets_at - start)))


def pace_hours(used, expected, start, base, reset, now):
    """Hours ahead of the even pace, and hours left until reset."""
    period = (reset - start) / HOUR
    ahead = (used - expected) / (100 - base) * period if base < 100 else 0
    return dict(ahead_hours=ahead, left_hours=max(0, (reset - now) / HOUR))


def hours_text(ahead, left):
    gap = (f"{abs(ahead):.0f} h {'ahead of' if ahead > 0 else 'behind'} pace"
           if round(ahead) else "on pace")
    return f"{gap}, {left:.0f} h left"


def margin(left):
    """Points of a week left unused at its reset that a last stretch accepts, from the time left: running out costs
    only the time left, so it falls from 2.5 points a day out to a tenth of a point in the last hour."""
    return min(2.5, max(0.1, 2.5 * left / DAY))


def rate(key, now, span=RECENT, *, sample=None):
    """A program's recent use, in points of its week per hour: colony's token ledger (whole hours,
    and this one so far) against what its week holds. None without an estimate of that. A forecast
    can give a fixed sample of (capacity, hourly dollars) to leave future use at zero."""
    from . import pool, tokens
    try:
        since = (int(now) // HOUR) * HOUR - span
        if sample is None:
            held = pool.holds(key, now)
            if not held:
                return None
            spent = tokens.dollars(key, since, now)
        else:
            held, hours = sample
            if not held:
                return None
            spent = sum(cost for hour, cost in hours.items() if since < hour + HOUR and hour <= now)
        return 100 * spent / held / ((now - since) / HOUR)
    except Exception:
        return None


def pace(reading, now, on=False, per_hour=None, began=None):
    """A program's pace from its latest reading ({at, windows}): its weekly use against what it would have used by
    now, and whether turbo is on. The threshold falls from 12 points on day 3 to 3 on day 6. Turbo stays on until use
    catches up.

    In its last stretch (its final day), with its recent rate per hour, it is judged instead by what it is on course
    to use by the reset: turbo turns on where that leaves more than the margin unused, and stays on to the reset; it
    holds (wakes no new work) while the week would run out more than 15 minutes before the reset. Once held, it holds
    to the reset, and its stronger models go back (tick, visit): its recent rate falls as the hold works."""
    w = ((reading or {}).get("windows") or {}).get("weekly") or {}
    used, resets = w.get("used"), w.get("resets_at")
    out = dict(on=False, used=used, expected=None, resets_at=resets, stretch=False, hold=False)
    if used is None or not resets or not reading.get("at"):
        return dict(out, why="no weekly usage reading")
    if now - reading["at"] > STALE:
        return dict(out, why=f"no usage reading in the last {STALE // HOUR} hours")
    exp = expected(resets, now, began=began)
    start, base = window_start(resets, WEEK, began)
    out.update(expected=exp, **pace_hours(used, exp, start, base, resets, now))
    if now >= resets:
        return dict(out, why=TURNED_WHY)
    # Keep Turbo's two-day start, scaled to the remaining period after a cut.
    if now - start < FROM * (resets - start) / WEEK:
        return dict(out, why="in the first two days of its week")
    left = resets - now
    if left <= STRETCH and per_hour is not None:
        course = used + per_hour * left / HOUR
        over = used + per_hour * max(0, left - GUARD) / HOUR >= 100
        out = dict(out, expected=exp, stretch=True, forecast=round(course, 1), hold=False)
        if course < 100 - margin(left) or (on and used < 100):
            return dict(out, on=True, hold=over, why="it would run out before its reset" if over
                        else "its last stretch, with room left")
        return dict(out, why=f"on course for {min(course, 100):.0f}% by its reset")
    day = max(3, 1 + int(7 * (now - start) / (resets - start)))
    threshold = NO_FORECAST if day == 7 else BEHIND[day - 3]
    reached = used < exp - threshold if day == 7 else used <= exp - threshold
    on = reached or (bool(on) and used < exp)
    ahead = used - exp
    return dict(out, on=on, expected=exp, day=day, threshold=threshold,
                why="behind pace" if on else f"{ahead:.0f} points ahead of pace" if ahead >= NO_FORECAST
                else "on pace" if used >= exp else f"less than {threshold} points behind pace")


def due(last, now, resets_at):
    """Whether a turned-up project is due its note: at once, then daily; every 6 hours in the final two days, and every
    hour in the last stretch, where an idle hour is room the week loses."""
    left = resets_at - now
    return not last or now - last >= (HOUR if left <= STRETCH else 6 * HOUR if left <= 2 * DAY else DAY)


def raised(balance):
    """Stronger models: the Auto balance two positions toward Intelligence (0), never past it."""
    from .intelligence import position
    return max(0, position(balance) - RAISE)


def note(label, resets_at, deeper=False, research="", stretch=False, early=False, home="", waiting="", upkeep=False):
    """What a turned-up project is told: spare capacity until the reset, and how to spend it, alongside its work. In a
    week's last stretch, also: start the next approved items now, where the project's rules allow. A week the person
    resets as soon as it is used up (early) has its room until then. A project whose agent runs on another program
    (home) is told its builds go there. What waits on the person meanwhile (waiting: carryon.waits_line) is said, so
    nothing is built on top of it. One project a week (upkeep) is also offered a small job where its approved work can't
    use the room."""
    until = ("until the person resets it, as soon as it is used up: use what your work needs, nothing held back"
             if early else f"until it resets {usage.when(resets_at)}")
    parts = [f"{label} has spare capacity this week, {until}."
             + (f" You stay on {home}; the builds you start go to {label} now, as colony places them." if home else "")
             + " Finish or continue your current item first: what follows comes alongside it or after it, never "
             "instead of it, and changes no item's scope."]
    if deeper:
        parts.append("Go deeper on your queued work within its agreed scope: prepare upcoming items, tests, reviews, "
                     "prior-art passes, parallel helpers on separate files, each committing only its own paths. Nothing "
                     "outside the agreed scope; Later still waits for the person.")
    if deeper and stretch:
        parts.append("This is the week's last stretch, and what it leaves unused at the reset is lost: start your next "
                     "approved items now rather than after the reset, side by side, each in its own worktree, where "
                     "this project's rules allow (a project kept to one item at a time stays so). What you start "
                     "carries on as ordinary work after the reset.")
        if upkeep:
            parts.append("If none of them can start now, do one small upkeep job instead, from faults already written "
                         "in your plan or test records: the cause of a test that fails at random, code nothing uses, "
                         "a page known to be slow. One job this week, with a clear end; don't go looking for more.")
    if research:
        from .supports import NOTICE
        parts.append(f"Research the person asked for here: {research}. Give it to a read-only helper (it searches and "
                     "reads, and changes nothing), and keep its report in this project, under research/, ending with "
                     f"this line: {NOTICE}")
    if waiting:
        parts.append(waiting)
    return " ".join(parts + ["Only work worth doing. If there's nothing worth doing, run `colony turbo --nothing` and stop."])


# ---------------------------------------------------------------- which projects, and when

def options(root):
    """What turbo means for a project, as it ticked: stronger models, deeper work, research and its topic."""
    s = board.project_settings(root)[0]
    return {k: s.get(k, v) for k, v in board.TURBO.items()}


def queued(root):
    """Work queued for this project's agent: an item of its own to do or under way, not put on hold by its words: one
    the version under way names, where there is one, whatever heading it sits under; else one in a milestone (never
    Later, nor a heading no version takes)."""
    from . import progress
    me, version, aside = str(Path(root).resolve()), progress.current(root), progress.unscheduled(root)
    # a version's own items are agreed by naming them (Dec 8: a "Going live" version's item, under no M-number, read
    # as set aside, so turbo said a project with eight items under way had no queued work)
    agreed = (lambda i: i in version["items"]) if version else (lambda i: i not in aside)
    return any(i["state"] in ("todo", "doing") and not i.get("held") and i.get("owner", me) == me and agreed(i["id"])
               for i in board.items(board.roadmap(root)).values())


def wanted(root, opts=None):
    """What turbo does for a project, {models, deeper, research}: only for one with queued work, or research ticked
    with a topic; nothing for one whose options are all off."""
    opts = opts or options(root)
    if not opts.get("turbo_enabled", True):
        return {}
    topic = opts["turbo_topic"].strip() if opts["turbo_research"] else ""
    work = queued(root)
    if not (work or topic):
        return {}
    return {k: v for k, v in (("models", opts["turbo_models"]), ("deeper", work and opts["turbo_deeper"]),
                              ("research", topic)) if v}


def project_wanted(root, cross, opts=None):
    want = wanted(root, opts)
    if cross:
        want.pop("models", None)                    # its agent keeps its own program's models
    return want


def free(root, waits):
    """The approved work no wait on the person holds (R227): the items carry-on could start (none with a gate open on
    it, none at their try), less a version's at their review, within the version under way where there is one. None
    while a choice is drawn in its console (it can't take input there) or the person is talking with it (their turn)."""
    from . import carryon, progress
    if any(w["kind"] in carryon.ON_SCREEN for w in waits) or carryon.talking(root):
        return []
    version = progress.current(root)
    review = {i for c in progress.reviews(root) for i in c["items"]}
    return [i for i in carryon.startable(root) if i not in review and (not version or i in version["items"])]


def checkpoint_gates(group, version):
    """Due gates that progress treats as holding this checkpoint."""
    if not version:
        return []
    return [g for source in group["members"] for g in board.gates(Path(source))
            if board.due(g) and (not g.get("item") or g["item"] in version["items"])]


def beside_checkpoint_gate(root, waits, group):
    from . import continuation, progress
    gates = checkpoint_gates(group, progress.current(root))
    if not gates or any(not g.get("item") for g in gates) or board.asks(root):
        return False
    waiting = {g["item"] for g in gates}
    items = board.items(board.roadmap(root))
    available = {i for i in free(root, waits) if i not in waiting and waiting.isdisjoint(items[i]["links"])}
    me = str(Path(root).resolve())
    if me == group["lead"]:
        return bool(available)
    return any(a["owner"] == me and a["item"] in available and a["state"] in continuation.ASSIGNMENT_ACTIVE
               for a in group["assignments"].values())


def held(root, snap=None):
    """Why turbo leaves a project be now, or None: paused at a usage limit, waiting on the person with nothing else
    approved to do (a gate, a question, a version or an item for their eye hold only their own work; a choice on its
    screen, all of it), or held for them: their pause, a hand-off, a context refresh, or a project working in versions
    that isn't continuing one now (one finished with no next released, a helper's item delivered). Turbo never buries
    what is in their hands, nor starts what they stopped."""
    from . import context, continuation, lead, progress, work
    why = work.held(root)
    if why:
        return why
    waits = board.waiting_items(root, snap)
    if waits and not free(root, waits):
        return "waiting on the person"
    if context.refreshing(root):
        return "refreshing its context"
    if group := lead.group(root):
        why = progress.hold(root, root)
        # Dec 10: a gate on R1 held the whole checkpoint even though its approved R2 could start.
        if why == "blocking decision" and beside_checkpoint_gate(root, waits, group):
            why = None
        if why and why != "no bounded version selected":
            return why
        stopped = continuation.status(root)
        if stopped.get("manual_stop") or stopped.get("native_stop"):
            return "its continuation is stopped"
        if why and group["checkpoints"]:
            # Surface a missed handoff without treating a roadmap mark as a release.
            from . import carryon
            if (not waits and not stopped.get("foreign") and not stopped.get("pending")
                    and all(c["state"] == "accepted" for c in group["checkpoints"])
                    and group["lead"] == str(Path(root).resolve())
                    and not any(board.due(g) for p in group["members"] for g in board.gates(Path(p)))):
                if gap := carryon.missing_checkpoint(root, carryon.startable(root)):
                    return gap + " The lead can select approved work with colony progress --start ID"
            return why
    return None


def ready(root, snap):
    """Whether a note may wake the project now: its console idle, with nothing typed and no one at it, and nothing at
    work for it (its helpers, on its screen or handed, tell it as they end: a note meanwhile wakes it for nothing)."""
    from . import work
    name = console.session_name(root)
    return (snap["state"] == "idle" and not snap.get("scrolled") and not console.drafting(name)
            and not console.attached(name) and not work.of(root, snap=snap).busy)


def settled(root):
    """No reload is on its way, so stronger models arrive before the deeper work starts."""
    return not board.registry()["settings"]["auto_update"] or not console.stale(root)


def unheard(root, nid):
    """Whether turbo's last note there still waits to be handed over."""
    return bool(nid) and any(n["id"] == nid and not n["delivered_at"] and not n["addressed_at"] for n in board.notes(root))


def heard(root, nid):
    """Whether turbo's last note there reached its agent."""
    return bool(nid) and any(n["id"] == nid and n["delivered_at"] for n in board.notes(root))


CALM = ("Turbo is over: {why}. Turbo spent usage that would otherwise go unused on work worth doing even at diminishing "
        "returns; from your next step that usage is gone, so each step should again earn its cost. Return to this project's usual "
        "posture: its current item at its agreed depth, no preparation, prior-art passes, research or extra helpers "
        "taken on because usage was going unused. Let helpers already running finish, finish what is half-done rather "
        "than dropping it, and keep what turbo produced where it serves agreed items. This supersedes turbo's note.")
TURNED = ("Turbo is over: {label}'s week has turned over, with a new week's usage from now. Items you started during "
          "the last stretch are ordinary work now: carry each on at its agreed depth. Preparation, prior-art passes, "
          "research and extra helpers taken on only because usage was going unused stop here; let running helpers "
          "finish. This supersedes turbo's note.")
TURNED_WHY = "its week has just turned over"


def withdraw(root, nid, why):
    """A turbo note that never reached its agent is let go, so nothing hands it over after its moment."""
    board.append(root, "notes.jsonl", {"type": "addressed", "of": nid, "at": board.now(),
                                       "text": f"Let go by colony before it reached you ({why}): nothing to do."})


# ---------------------------------------------------------------- nothing worth doing

def shape(root):
    """What turbo's notes to a project are about, as a fingerprint: its roadmap's items (where each sits, what it
    says, its state, whose it is), the version under way, and the research topic the person typed. Rewording the
    vision or an item's description leaves it; adding, removing, re-stating or moving an item changes it."""
    from . import progress
    opts = options(root)
    items = [[i["milestone"], i["id"], i["state"], i["text"], i.get("owner")]
             for i in board.items(board.roadmap(root)).values()]
    version = (progress.current(root) or {}).get("items")
    topic = opts["turbo_topic"].strip() if opts["turbo_research"] else ""
    return hashlib.sha256(json.dumps([items, version, topic]).encode()).hexdigest()[:16]


def nothing_path(root):
    return Path(root) / ".board" / "turbo-nothing.json"


def said_nothing(root):
    """When the agent answered there's nothing worth doing (colony turbo --nothing), while its roadmap keeps the
    shape it had then; else None."""
    try:
        said = json.loads(nothing_path(root).read_text())
        return said["at"] if said["shape"] == shape(root) else None
    except (OSError, ValueError, KeyError, TypeError):
        return None


def nothing(root, now=None):
    """An agent's answer to turbo's note, colony turbo --nothing: nothing worth doing. The note is answered, and turbo
    sends it no more until its roadmap changes shape; stronger models and research advice, which ask nothing of it,
    go on."""
    now = time.time() if now is None else now
    path = nothing_path(root)
    path.parent.mkdir(exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"at": now, "shape": shape(root)}))
    tmp.replace(path)
    for n in board.notes(root):
        if n["author"] == "colony" and n.get("kind") == "turbo" and not n["addressed_at"]:
            board.append(root, "notes.jsonl", {"type": "addressed", "of": n["id"], "at": board.now(),
                                               "text": "Nothing worth doing: no more from turbo until the roadmap changes."})


# ---------------------------------------------------------------- stronger models

def picks(root):
    """Stronger models for a project: its main agent and routine helpers as Auto picks them two positions toward
    Intelligence, from the same evidence and rules, never a model the person rejected or one awaiting their approval.
    Only the seats that change; the person's pins stay theirs."""
    from . import intelligence, selection
    family = providers.key(providers.of(root))
    base = intelligence.position(board.project_settings(root)[0]["auto_balance"])
    balance = raised(base)
    if balance == base:
        return {}
    state = selection.read()
    if board.registry()["settings"]["model_adoption"] == "ask":
        state["rejected"] += [m for m, _ in providers.available(providers.get(family)) if m not in state["approved"]]
    by_role = selection.pools(state)
    out = {}
    for role in ("main", "routine"):
        if (selection.pin_of(root, role) or {}).get("model"):
            continue                                            # the person's pin is theirs, turbo or not
        ident = selection.key(family, role, selection.scope(root))
        held = state["accepted"].get(ident)
        chosen = selection.recommended(family, role, balance, by_role, state["blocked"].get(ident, []), held=held)
        if chosen and not selection.same(chosen, held):
            out[role] = dict(chosen, why=f"Turbo: {intelligence.POSITIONS[balance]} while "
                             f"{providers.get(family).label} has spare weekly capacity. {chosen['why']}")
    return out


def pick(root, family, role):
    """Turbo's stronger pick for a project's seat while its program's turbo is on, or None (selection asks)."""
    rec = load().get(family) or {}
    boost = ((rec.get("projects") or {}).get(str(root)) or {}).get("boost") or {}
    if (rec.get("on") and role in boost and options(root)["turbo_enabled"]
            and not switched_off(family, board.registry()["settings"], time.time())):
        return boost[role]


def release(state, roots, change):
    """Stronger models end as they came: the helper files go back, and each console, now out of date, returns to its
    usual model and helpers through the watcher's idle reload into the same conversation, once it sits idle with
    nothing typed and no one at it. Each project's part is its own: one's trouble leaves the others' as they should be."""
    from . import bench
    change()
    save(state)
    for r in (r for r in roots if r.exists()):
        try:
            bench.write_helpers(r)
        except Exception as err:
            trouble(err)


# ---------------------------------------------------------------- research advice, apart from the agent

ADVISE = ("Where could research bring this project a gain nobody has considered yet, and what should that research look "
          "like? Take the question from the project's purpose, not its topic, and look past what a strong model "
          "already knows and what the roadmap already plans. At most two suggestions, each with why it would pay here "
          "and how to approach it, in under 400 words. If nothing would clearly pay, answer with the single word NONE.")
LOG = "turbo-advice.jsonl"                  # in each project's .board: when its advice was asked, and what came of it
STATES = {"todo": "to do", "doing": "under way", "verify": "for the person's eye", "done": "done"}
_advising, _guard = {}, threading.Lock()    # advice under way in this process: project → its program


def advice_due(root, key, now):
    """Whether a turned-up project is due research advice: consulting on, none asked for it in the last day, none
    under way for its program (one at a time, so a burst never runs the program's 5-hour window into the safe pause),
    and its last one heard, so none piles up."""
    if not board.registry()["settings"]["consult"] or not providers.supplies(providers.get(key), "consult"):
        return False
    with _guard:
        if key in _advising.values():
            return False
    asked = [e["at"] for e in board.read(root, LOG) if e.get("type") == "asked"]
    if asked and now - asked[-1] < DAY:
        return False
    return not any(n["author"] == "suggestion" and n.get("kind") == "advice" and not n["delivered_at"]
                   and not n["addressed_at"] for n in board.notes(root))


def advise(root, key, now):
    """Start a project's research advice beside the watcher's minute, marked under way so it never runs twice at once.
    Whether it started."""
    with _guard:
        if str(root) in _advising or key in _advising.values():
            return False
        _advising[str(root)] = key
    try:
        board.append(root, LOG, {"type": "asked", "at": now})           # once a day, whatever comes of it
        background(advice, root, key, now)
    except BaseException:
        with _guard:
            _advising.pop(str(root), None)
        raise
    return True


def background(fn, *args):
    """Off the watcher's minute: a slow model never stalls it."""
    threading.Thread(target=fn, args=args, daemon=True, name="colony-turbo-advice").start()


def advice(root, key, now):
    """One project's research advice, apart from its agent: its program's Auto consultant, fresh and read-only in an
    empty folder, reading the project only by path, on a brief colony writes. Its answer is left in the project as a
    report with one quiet note pointing at it: nothing is typed into its console, and the agent decides what to do
    with it. Each is logged with its cost; never raises."""
    out = dict(type="advice", model=None, effort=None, cost=None, report=None, note=None, error=None)
    try:
        model, effort, _ = consult.auto(key)
        out.update(model=model, effort=effort)
        got = consult.ask(key, advice_brief(root), model, effort, root)
        text = (got.get("text") or "").strip()
        out.update(cost=got.get("cost"), error=got.get("error") or (None if text else "no answer"))
        if not out["error"] and text.strip(" .*_`'\"").upper() != "NONE":          # NONE: nothing stood out
            label = providers.get(key).label
            out["report"] = str(keep(root, label, model, effort, text, now))
            out["note"] = board.add_note(root, None, f"Research advice for this project from {model} at {effort} effort, "
                                         f"while {label} has spare weekly capacity: {out['report']}",
                                         author="suggestion", quiet=True, kind="advice")["id"]
    except Exception as err:
        out["error"] = f"{type(err).__name__}: {err}"
    finally:
        try:
            board.append(root, LOG, dict(out, at=time.time()))
            if out["error"]:
                trouble(RuntimeError(f"research advice for {Path(root).name}: {out['error']}"))
        except Exception:
            pass                                                # its project gone, say: no one left to tell
        with _guard:
            _advising.pop(str(root), None)


def advice_brief(root):
    """What the advice is asked from, written by colony rather than the project's agent: the vision and roadmap in
    the person's words, the open items, the recent commits and any research topic the person typed, then the question."""
    road, work = board.roadmap(root), board.workdir(root)
    cut = lambda t: t if len(t) <= 200 else t[:199] + "…"
    plan = "\n\n".join("\n".join([m["id"] + (f" — {m['title']}" if m["title"] else "")]
                                 + [f"- {i['id']} ({STATES[i['state']]}) {cut(i['text'])}" for i in m["items"]])
                       for m in road["milestones"])
    open_ = [f"- {i['id']} ({STATES[i['state']]}) {i['text']}" + (f": {full}" if (full := board.item_full(root, i)) else "")
             for i in board.items(road).values() if i["state"] in ("todo", "doing")]
    commits = [f"- {c}" for c in board.git(work, "log", "-n", "20", "--no-merges", "--format=%s").splitlines() if c.strip()]
    opts = options(root)
    topic = opts["turbo_topic"].strip() if opts["turbo_research"] else ""
    parts = [f"You are `advisor · {Path(root).name} · research only`: a fresh, independent view on someone's project, "
             "asked by colony, the harness they run it in, apart from the project's own agent. You advise; you change "
             "nothing.",
             f"## Its {'vision' if road['vision'] else 'goal'}, in the person's words\n{road['goal'] or '(none recorded)'}",
             f"## Its roadmap\n{plan or '(no items yet)'}",
             "## Its open items\n" + ("\n".join(open_) or "(none)"),
             "## Its recent commits, newest first\n" + ("\n".join(commits) or "(none)")]
    if topic:
        parts.append(f"## The person's own research topic for it\n{topic}\nThey asked their agent to research this: build "
                     "on it or look beside it, never in its place.")
    parts.append(f"## Your task\n{ADVISE} The project is under {work}: read there (read-only) only what your answer turns "
                 "on, and don't survey it.")
    return "\n\n".join(parts)


def keep(root, label, model, effort, text, now):
    """The advice as a report in the project's research/ folder, never over a file already there, ending with the
    safety line every research report carries. Left uncommitted: the agent decides what becomes of it, except in a
    private project, whose repository is told to ignore it, as it is colony's other files."""
    from .supports import NOTICE
    day, folder = time.strftime("%Y-%m-%d", time.localtime(now)), board.workdir(root) / "research"
    folder.mkdir(exist_ok=True)                                 # a project gone meanwhile stays gone
    if board.is_private(root):
        board.exclude_local(board.workdir(root), "research/turbo-advice-*.md")
    body = (f"# Research advice for {Path(root).name}, {day}\n\nFrom {model} at {effort} effort, which colony asked apart "
            f"from this project's agent while {label} had spare weekly capacity (turbo). It read the project's vision, "
            "roadmap, open items and recent commits. A suggestion to weigh, not the person's word.\n\n"
            + text + ("" if text.endswith(NOTICE) else f"\n\n{NOTICE}") + "\n")
    for n in itertools.count(1):
        path = folder / f"turbo-advice-{day}{'' if n == 1 else f'-{n}'}.md"
        try:
            with path.open("x") as fh:
                fh.write(body)
            return path
        except FileExistsError:
            continue


# ---------------------------------------------------------------- the watcher's minute

def path():
    return board.home() / "turbo.json"


def load():
    return read_dict(path())


def save(state):
    board.save_json(path(), state, indent=1)


EARLY_WHY = "its week to be used up for the person's reset"


def judged(key, now, on=False):
    """A program's pace (pace), but a week the person resets as soon as it is used up (pool.early) is as good as at its
    end: turbo is on for its projects now, waking their work hourly, and holds none of it back (Nov 24: Codex's week so
    marked, every build placed there, its own projects not turned up)."""
    from . import pool
    reading = usage.reading(key)
    try:
        began = pool.began(key, now)
    except Exception:
        began = None
    recent = rate(key, now)
    p = pace(reading, now, on, recent, began)
    fresh = bool(reading and reading.get("at") and now - reading["at"] <= STALE)
    if fresh and p.get("used") is not None and (p.get("resets_at") or 0) > now:
        mark = pool.early_mark(key, now)
        if plan := pool.reset_pace(key, mark, now, p["used"]):
            p.update(expected=plan["expected"], ahead_hours=plan["ahead_hours"], recent_rate=recent)
        if mark and p["used"] < 100:
            return dict(p, on=True, stretch=True, hold=False, early=True, why=EARLY_WHY)
        if mark:
            return dict(p, on=False, hold=False, early=False, why="waiting for your reset")
    return dict(p, early=False)


def off_until(key, settings, now):
    until = settings["turbo_until"].get(key, 0)
    return until if until > now else None


def switched_off(key, settings, now):
    if not settings["turbo_by"].get(key, True):
        return "turned off in Settings"
    if until := off_until(key, settings, now):
        return f"turned off until {usage.when(until)}"


def tick(now=None):
    """The watcher's minute, with no tokens: each program's pace, and while turbo is on, what it does for that
    program's projects. What changed, as (program or project, what)."""
    if board.restore_held():
        return []
    now = time.time() if now is None else now
    state, done = load(), []
    s = board.registry()["settings"]
    roots, paused = [p for p in board.projects() if p.exists()], usage.paused()
    for key, prov in providers.PROVIDERS.items():
        rec = state.get(key) or {}
        why = switched_off(key, s, now)
        p = (dict(on=False, disabled=True, why=why) if why
             else dict(on=False, why="its program is off in Settings or not installed") if not providers.usable(prov)
             else judged(key, now, rec.get("on")))
        if not p["on"]:
            if rec.get("on"):
                try:
                    done += end(state, key, dict(p, at=now))
                except Exception as err:                # its record is off already: the rest goes on
                    trouble(err)
            state[key] = dict(p, at=now)
            continue
        if not rec.get("on"):
            rec = dict(since=now, episode=secrets.token_hex(4), projects={})
            done.append((key, "on"))
        elif rec.get("hold") and not p.get("early") and rec.get("resets_at") == p.get("resets_at"):
            # Dec 10, 2026: a hold lifted as the week's recent rate dipped, but its stronger helpers kept burning.
            # Claude ran out 14 hours early, so once on course to run out, the hold lasts to the reset.
            p = dict(p, hold=True)
        state[key] = rec = dict(rec, **p, at=now)
        rec.setdefault("projects", {})
        projects = turned(roots, key, now)
        rec["crosses"] = [str(root) for root, cross in projects if cross]
        attending = {root for root, _ in projects}
        # Dec 10: a Codex note stayed queued after the project's builds went back to Claude, so visit
        # never got to withdraw it. Recheck pending notes even for projects that are no longer visited.
        for root in roots:
            if root in attending:
                continue
            mine = rec["projects"].get(str(root)) or {}
            try:
                if mine and not options(root)["turbo_enabled"]:
                    leave_project(state, rec, root, mine)
                elif unheard(root, mine.get("note")):
                    drop_note(root, mine, "the project is no longer turned up on this program")
            except Exception as err:
                trouble(err)
        for root, cross in projects:
            try:
                done += visit(state, rec, root, key, now, paused, cross)
            except Exception as err:                    # one project's trouble never stops turbo for the rest
                trouble(err)
        rec["projects"] = {r: m for r, m in rec["projects"].items() if m}
    save(state)
    from . import reminders
    try:
        done += reminders.tick(state, roots, now)
    except Exception as err:
        trouble(err)
    return done


def builds_here(root, key, now=None):
    """Whether a project whose agent runs on another program places its new builds on this one now (R183), so this
    program's week is spent through them."""
    from . import hand, pool
    home = providers.of(root)
    if providers.key(home) == key or not hand.caught(home, root):
        return False
    try:
        return pool.choose(root, "routine", now)["program"] == key
    except Exception:                                   # unsure where its builds go: it stays its own program's
        return False


def turned(roots, key, now=None):
    """The projects a program's turbo looks after, as (root, cross): those whose agent runs on it, and, with cross,
    those with queued work whose builds it takes now. Nov 27: a week at 94% four hours before its reset was left at
    'no queued work' while two projects led on the other program, with work queued, started their builds on it."""
    return [(r, False) if providers.key(providers.of(r)) == key else (r, True) for r in roots
            if providers.key(providers.of(r)) == key or project_wanted(r, True) and builds_here(r, key, now)]


def visit(state, rec, root, key, now, paused, cross=False):
    """One project while its program's turbo is on: what turbo did for it now. Its note is quiet: turbo wakes the
    console itself, only at a moment it has checked, and lets a note that still waits go once the project is held, no
    longer turned up, or its console stopped, so nothing else ever types it in later. An agent that said there's
    nothing worth doing hears no more until its roadmap changes shape. Research advice runs apart from the agent and
    wakes nothing. A project that only builds here (cross) keeps its agent's models: its agent runs elsewhere."""
    from . import bench
    mine, done = rec["projects"].setdefault(str(root), {}), []
    opts = options(root)
    if not opts.get("turbo_enabled", True):
        leave_project(state, rec, root, mine)
        return done
    if mine.get("boost") and not opts["turbo_models"]:
        release(state, [root], lambda: mine.update(boost={}))      # unticked: they go, by the idle reload
    from . import selection
    gone = [r for r, v in (mine.get("boost") or {}).items() if not selection.opened(r, v["model"])]
    if gone:    # a model's own week ran out of room: back to the usual model, for the rest of the episode
        release(state, [root], lambda: [mine["boost"].pop(r) for r in gone])
    if mine.get("boost") and rec.get("hold"):
        # Dec 10, 2026: a boosted routine pick outscored Codex's usual pick, so the pool kept helpers on Claude.
        # A week on course to run out drops its stronger models for the rest of the episode.
        release(state, [root], lambda: mine.update(boost={}))
    want = {} if str(root) in paused else project_wanted(root, cross, opts)
    boost = want.get("models") and "boost" not in mine and not rec.get("hold")
    wake = ((want.get("deeper") or want.get("research"))
            and due(mine.get("noted"), now, now if rec.get("early") else rec["resets_at"])
            and not said_nothing(root) and not rec.get("hold"))
    pending = unheard(root, mine.get("note"))
    advice_now = bool(want) and advice_due(root, key, now)
    if not (boost or wake or pending or advice_now):
        return done
    snap = console.snapshot(root, lines=4)
    if snap.get("asleep"):
        snap = dict(snap, state="idle")                         # asleep (R142): its nudge wakes it (console.type_into)
    why = held(root, snap) if want else "no longer turned up"
    if pending and (why or snap["state"] == "off"):
        drop_note(root, mine, why or "its console was stopped")
        pending = False
    if why:
        return done
    if advice_now:
        try:
            if advise(root, key, now):
                done.append((root, "research advice"))
        except Exception as err:                                # extra to the rest: its trouble stops none of it
            trouble(err)
    if boost:
        mine["boost"] = picks(root)                             # once a turbo episode, kept until it ends
        save(state)
        if mine["boost"]:
            bench.write_helpers(root)                           # with the main pick: one idle reload brings both
            done.append((root, "stronger models"))
    if ((pending and not mine.get("woke")) or (wake and not pending)) and ready(root, snap) and settled(root):
        if not pending:
            from . import carryon, lead, progress
            waits = board.waiting_items(root, snap)
            if group := lead.group(root):
                seen = {w["gate"]["id"] for w in waits if w["kind"] == "gate"}
                waits += [{"kind": "gate", "gate": g} for g in checkpoint_gates(group, progress.current(root))
                          if g["id"] not in seen]
            spare = bool(rec.get("stretch") and not rec.get("early") and want.get("deeper"))
            upkeep = spare and rec.setdefault("upkeep", str(root)) == str(root)     # one project a week, C37
            n = board.add_note(root, None, note(providers.get(key).label, rec["resets_at"], want.get("deeper"),
                                                want.get("research", ""), rec.get("stretch"), rec.get("early"),
                                                providers.of(root).label if cross else "",
                                                carryon.waits_line(waits), upkeep),
                               author="colony", quiet=True, kind="turbo")
            mine.update(noted=now, note=n["id"])
            done.append((root, "noted"))
        # a draft that appeared just now keeps it for the next free moment (once woken, never again), or its next turn
        mine["woke"] = console.type_into(console.session_name(root), NUDGE)
    return done


def drop_note(root, mine, why):
    withdraw(root, mine["note"], why)
    for k in ("note", "noted", "woke"):
        mine.pop(k, None)                                      # it never heard: it may hear when it can


def leave_project(state, rec, root, mine):
    """A project opted out of Turbo. Return it to its ordinary models and posture."""
    if mine.get("boost"):
        release(state, [root], lambda: mine.pop("boost"))
    if unheard(root, mine.get("note")):
        withdraw(root, mine["note"], "turbo was turned off for this project")
    elif heard(root, mine.get("note")):
        board.add_note(root, None, CALM.format(why="it was turned off for this project"),
                       author="colony", quiet=True, kind="turbo-end")
    rec["projects"].pop(str(root), None)


def end(state, key, off):
    """Turbo ends for a program: stronger models leave through the idle reload, a note that never reached its project is
    let go, and a project that heard one is told, quietly, to return to its usual posture: it hears on its next turn,
    which after a safe pause is its waking at the reset. Research advice already asked for lands as it would. Where the
    week it ran in has turned over, it is told instead that what it started carries on as ordinary work."""
    was = state.get(key) or {}
    turned = bool(was.get("resets_at")) and was["resets_at"] <= off.get("at", time.time())
    mine = {Path(r): m for r, m in (was.get("projects") or {}).items()}
    release(state, [r for r, m in mine.items() if m.get("boost")], lambda: state.update({key: off}))
    for r, m in mine.items():
        try:
            if m.get("note") and r.exists() and unheard(r, m["note"]):
                withdraw(r, m["note"], "turbo ended")
            elif m.get("note") and r.exists() and heard(r, m["note"]):
                text = (TURNED.format(label=providers.get(key).label) if turned
                        else CALM.format(why=off.get("why") or "its program caught up"))
                board.add_note(r, None, text, author="colony", quiet=True, kind="turbo-end")
        except Exception as err:
            trouble(err)
    return [(key, "off")]


def stand_down(why, stale=False, now=None):
    """Turbo stands down when the watcher can't keep it: the safe pause unable to read usage, or turbo's own trouble lasting (stale: only a turbo not kept for 15 minutes). Every program's turbo
    ends as catching up would end it, and says why. Never raises."""
    now = time.time() if now is None else now
    try:
        state = load()
        for key in providers.PROVIDERS:
            rec = state.get(key) or {}
            if stale and not (rec.get("on") and now - rec.get("at", 0) > FRESH):
                continue
            off = dict(on=False, why=why, down=why, at=now)
            try:
                if rec.get("on"):
                    end(state, key, off)
            except Exception as err:
                trouble(err)
            state[key] = off
        save(state)
    except Exception as err:
        trouble(err)


def trouble(err):
    """Turbo is extra: whatever goes wrong in it does nothing, and is kept for colony turbo to show."""
    board.home().mkdir(parents=True, exist_ok=True)
    (board.home() / "turbo-error.json").write_text(json.dumps({"at": time.time(), "error": f"{type(err).__name__}: {err}"}))


# ---------------------------------------------------------------- what the person sees

def line(key, now=None, named=True):
    """A program's pace in a line: its use against what's expected by now, turbo on or off, and the reset."""
    now = time.time() if now is None else now
    head = f"{providers.get(key).label}: " if named else ""
    settings = board.registry()["settings"]
    if why := switched_off(key, settings, now):
        return f"{head}turbo is off in Settings" if not settings["turbo_by"].get(key, True) else f"{head}turbo is {why}"
    rec = load().get(key) or {}
    if rec.get("down") or (rec and now - rec.get("at", 0) > FRESH):
        return f"{head}turbo isn't running ({rec.get('down') or 'the watcher that runs it has stopped'})"
    p = judged(key, now, rec.get("on"))
    if p["expected"] is None:
        return f"{head}turbo off ({p['why']})"
    use = (f"{head}{p['used']:g}% used, {p['expected']:.0f}% at even pace, "
           f"{hours_text(p['ahead_hours'], p['left_hours'])}")
    if p["early"]:
        return f"{use} · turbo on, {EARLY_WHY}"
    if now >= p["resets_at"] or p["why"].startswith("in the first two days") or p["why"] == "waiting for your reset":
        return f"{use} · turbo off ({p['why']})"
    if p.get("forecast") is not None:
        return (f"{use} · on course for {min(p['forecast'], 100):.0f}% by its reset. "
                + ((f"turbo on for its last stretch" + (", waking no new work: it would run out early" if p["hold"] else "")
                    + f", until it resets {usage.when(p['resets_at'])}") if p["on"]
                   else f"turbo off, {p['why']} (it resets {usage.when(p['resets_at'])})"))
    return (f"{use} · "
            + (f"turbo on until it resets {usage.when(p['resets_at'])}" if p["on"]
               else f"turbo off, {p['why']} (it resets {usage.when(p['resets_at'])})")
            + f" · day {p['day']} threshold {p['threshold']} points behind pace")


def active_pace(key, state, settings, now):
    rec = state.get(key) or {}
    if (rec.get("on") and now - rec.get("at", 0) <= FRESH and (rec.get("resets_at") or 0) > now
            and not switched_off(key, settings, now)):
        return rec
    return {}


def pushing(key, state, settings, now):
    """Whether Turbo is sending work to a program with spare weekly capacity."""
    rec = active_pace(key, state, settings, now)
    return bool(rec) and not rec.get("hold")


def project_pace(root, state, settings, now):
    """The program whose Turbo acts here, preferring the project's own program."""
    key = providers.key(providers.of(root))
    for program in (key, *(k for k in providers.PROVIDERS if k != key)):
        if not (rec := active_pace(program, state, settings, now)):
            continue
        cross = program != key
        if not cross or str(root) in rec.get("crosses", rec.get("projects") or {}):
            return program, rec, cross
    return key, {}, False


def project_status(root, state, settings, now):
    """The program whose Turbo has turned a project up, and what it does there now, for the board's band and Overview:
    the stronger models it gave, while ticked (pick hands them out), and going deeper or research once its note is sent,
    while there is still work for it. Dec 15: a paused project with queued work showed as turned up though the watcher
    leaves it be, and one given stronger models with no queued work left showed nothing."""
    if not any((state.get(k) or {}).get("on") for k in providers.PROVIDERS):
        return None
    key, rec, cross = project_pace(root, state, settings, now)
    mine = (rec.get("projects") or {}).get(str(root)) or {}
    opts = options(root)
    if not (mine and opts.get("turbo_enabled", True)):
        return None
    want = project_wanted(root, cross, opts) if mine.get("note") else {}
    acts = {k: v for k, v in want.items() if k != "models"}
    if mine.get("boost") and opts["turbo_models"] and not cross:
        acts = {"models": True, **acts}
    if acts:
        return key, rec, acts


def project_resting(root, state, settings, now):
    """The program whose Turbo is on for a project it adds nothing to now, else None: the board marks it faintly, since
    no mark read as Turbo being off (Dec 24)."""
    if not options(root).get("turbo_enabled", True) or project_status(root, state, settings, now):
        return None
    key, rec, _ = project_pace(root, state, settings, now)
    return (key, rec) if rec else None


# held()'s words for colony's own use, as the person reads them on the board.
RESTS = {"paused by the person": "you paused this project",
         "no bounded version selected": "its agent hasn't set the next version yet",
         "refreshing its context": "its agent is refreshing its context",
         "waiting on the person": "what's left waits on you"}


def resting_words(root, rec):
    """Why Turbo adds nothing to a project it is on for, in plain words for the person."""
    _, _, cross = project_pace(root, load(), board.registry()["settings"], time.time())
    if not any(options(root)[k] for k in ("turbo_models", "turbo_deeper", "turbo_research")):
        return "nothing is ticked for Turbo in this project's settings"
    if not project_wanted(root, cross):
        return "it has no approved work waiting to start"
    if rec.get("hold"):
        return "this week is on course to be used up before its reset"
    if why := held(root):
        for name in (board.name_of(root), Path(root).name):
            if why.partition(": ")[0] == f"paused by {name}":
                return "its agent asked Colony to hold extra prompts for now" + why[len(f"paused by {name}"):]
        return RESTS.get(why, why)
    if said_nothing(root):
        return "its agent found nothing more worth doing until its plan changes"
    return "it is already at work, and Turbo prompts it at its next free moment"


def project_line(root):
    """What turbo does for a project now, in a line."""
    if not options(root)["turbo_enabled"]:
        return "Turbo is off for this project."
    state, settings, now = load(), board.registry()["settings"], time.time()
    key, rec, cross = project_pace(root, state, settings, now)
    label = providers.get(key).label
    if not rec:
        why = switched_off(key, settings, now) or (state.get(key) or {}).get("why")
        return f"Turbo is off for {label} now" + (f" ({why})." if why else ".")
    want, mine = project_wanted(root, cross), (rec.get("projects") or {}).get(str(root)) or {}
    if not want:
        return f"Turbo is on for {label}, but this project has no queued work or research topic, so it isn't turned up."
    up = "; ".join(f"{role} {v['model']}" + (f" at {v['effort']}" if v.get("effort") else "")
                   for role, v in (mine.get("boost") or {}).items())
    what = [f"stronger models ({up})" if up else "stronger models" if want.get("models") else "",
            "going deeper on its queued work" if want.get("deeper") else "",
            f"research on {want['research']}" if want.get("research") else ""]
    why = held(root)
    said = (want.get("deeper") or want.get("research")) and said_nothing(root)
    return (f"Turbo is on for {label} until it resets {usage.when(rec['resets_at'])}: " + ", ".join(w for w in what if w)
            + (f"; left be for now: {why}." if why
               else "; its agent found nothing worth doing, so no note until its roadmap changes." if said else "."))


WORDS = {"models": "stronger models", "deeper": "going deeper", "research": "research"}


def stamp(t):
    return time.strftime("%a %-I:%M %p", time.localtime(t))


def advised(root):
    """A project's latest research advice, in a few words."""
    log = board.read(root, LOG)
    if not log:
        return ""
    last = log[-1]
    if last.get("type") == "asked":
        return f"; research advice asked {stamp(last['at'])}"
    what = (Path(last["report"]).name if last.get("report") else f"trouble: {last['error']}" if last.get("error")
            else "nothing stood out")
    return f"; research advice {stamp(last['at'])} ({what})"


def report(now=None):
    """Each program's pace, and for one in turbo, what each of its projects gets or why it is left be."""
    from . import lead_moves, pool, reminders, work
    now = time.time() if now is None else now
    settings = board.registry()["settings"]
    out = [lead_moves.report(now)]
    if trial := reminders.report(now):
        out.append(trial)
    if pool._priorities():
        shown = set()
        for root in board.projects():
            active = pool._preference(root, now)
            if not active or active[0] in shown:
                continue
            name, mark = active
            shown.add(name)
            label = providers.get(mark["program"]).label
            scope = "all comparable helper tiers" if mark.get("all_tiers") else "eligible helpers"
            target = "99%, " if mark.get("all_tiers") else ""
            action = "allows only" if mark.get("only") else "prefers"
            out.append(f"{name} {action} {label} for {scope} until {target}reset or {usage.when(mark['until'])}."
                       " Project leads stay in place. Usage stops still apply.")
    for key in providers.PROVIDERS:
        out.append(line(key, now))
        if pool.early(key, now):
            out.append("  Manual reset planned. Eligible builds favor this week after temporary preferences and expiring capacity"
                       + ("" if not usage.on_credits(key)
                          else ", to 100%: they reset it right there, and what crosses it runs on their credits"
                          if pool.full(key, now) else ", and past its limit on their credits, as their setting says"
                          if not usage.stops_short(key, now) else f", to {pool.CEILING}% (past its limit it would run on their credits)")
                       + ".")
        from . import short
        if said := short.line(key):
            out.append(said)
        rec = load().get(key) or {}
        if not rec.get("on") or switched_off(key, settings, now):
            continue
        for root, cross in turned([r for r in board.projects() if r.exists()], key, now):
            opts = options(root)
            want = project_wanted(root, cross, opts)
            snap = console.snapshot(root, lines=4)
            why = ("turbo is off for this project" if not opts["turbo_enabled"] else
                   "no queued work or research topic" if not want else held(root, snap))
            mine = (rec.get("projects") or {}).get(str(root)) or {}
            nudged = want.get("deeper") or want.get("research")
            said = nudged and said_nothing(root)
            noted = (f"; it found nothing worth doing ({stamp(said)}), so no note until its roadmap changes" if said
                     else f"; last note {stamp(mine['noted'])}" if mine.get("noted")
                     else f"; its note waits for its console, now {work.of(root, snap=snap).busy or snap['state']}, to "
                          "sit idle and untouched" if nudged and not ready(root, snap) else "")
            out.append(f"  {root.name}" + (f" (on {providers.of(root).label}, its builds here)" if cross else "") + ": "
                       + (f"left be: {why}" if why else ", ".join(WORDS[k] for k in want) + noted) + advised(root))
    try:
        err = json.loads((board.home() / "turbo-error.json").read_text())
        if time.time() - err["at"] < DAY:
            out.append(f"Last trouble, {stamp(err['at'])}: {err['error']}")
    except (OSError, ValueError, KeyError):
        pass
    return "\n".join(out)
