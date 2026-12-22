"""Carry on: an agent sitting idle with roadmap work it can start is told so, by rule, with no model.

Once a project's console has sat idle a while, with nothing typed into it and no one looking at it, no choice drawn
on its screen, the person not talking with it lately, its program not at a usage limit, and roadmap items it
owns that can start (not done, not under Later, nothing they wait on
unfinished, no decision about them open, not at the person's try), colony types one short wake into its console: those
items, and to carry on with the smartest next one or record what holds it where this rule reads it (a gate on the
item, or "on hold" in its text), since a reply is read by no one. A wait on the person (a gate, a question, a try)
holds only its own item (R227): the wake names what waits, so nothing is built on top of it, and the question's card
stays on their list (only their own words answer it, cli._persons). Once per stretch: it is woken again only after
something has changed (a commit, the plan, the person's words); that memory is the project's own carryon.jsonl, so a
restart of the board forgets nothing. An idle lead with helpers or background work gets a wake only for a new set of
ready items its helpers do not hold. For a version under way, check the actual turns before reminding an idle
lead to continue its own goal or finish its handoff. An item the person parked is not work to start. A lead whose
plan has just run out (nothing open outside Later, nothing with the person) is told once to review Later against
work already done. A project can turn it off (its carry_on setting).
"""
import collections
import functools
import re
import subprocess
import time
from pathlib import Path

from . import board, console, work

IDLE = 10 * 60               # seconds idle before a wake
# Just after an acceptance the lead was told to start its next checkpoint, so a turn that ends without one missed
# it: a wake comes sooner (a project's report, Dec 15: accepted, its handoff missed, then a turn of mail restarted
# the ten idle minutes, and it sat with ready work until the person stepped in)
SOON, JUST_ACCEPTED = 2 * 60, 60 * 60
TALKING = 15 * 60            # the person spoke to it this recently: they're in a conversation, leave it to them
# The plan's last item outside Later finished this recently: the next milestone is the lead's to choose, and a lead that
# closed its last item sat idle until something else came (Dec 16, 5 hours). A plan that ran out longer ago is a project
# left idle, not a step missed: it is not woken.
RUN_OUT = 12 * 60 * 60
# The roadmap has no mark for "the person parked this", only their words in the item, so those are read; reading one
# wrongly only leaves out a nudge, which costs less than waking an agent for work it was told to leave. The last word
# stands: "On hold: … Off hold 2026-11-20" is free (board.still_held).
_idle = {}


def roadmap_work(root, rests=None, *, held=None):
    """Owned items ready now, and those waiting only by their position in a sequence. An item that names a
    prerequisite at the person's try or under their open gate rests on what waits, so it is neither: `rests`, a list
    given, gets each as (id, the prerequisites it waits with). `held` collects started work on hold in the same pass. The wake says "build nothing that rests on it", and
    offered such an item beside it (R227; the architect's reading, Dec 7: 19 repeat tries on 78 items in two weeks)."""
    from . import progress
    road = board.roadmap(root)
    its = board.items(road)
    gates = board.gates(root)          # a gate naming no item holds nothing but itself (R227)
    open_gates = {g.get("item") for g in gates if not g.get("answer")}
    later = progress.unscheduled(root, include_unnumbered=False)
    owner = str(Path(root).resolve())
    waits_on = {i for i, x in its.items() if x["state"] == "verify"} | {g for g in open_gates if g}
    ready, ordered = [], []
    for m in road["milestones"]:
        if "later" in (m["id"] + " " + m["title"]).lower():
            continue
        for it in m["items"]:
            if it["state"] not in ("todo", "doing") or it["id"] in open_gates or it["id"] in later:
                continue
            if it["held"]:          # its words hold it: its line, its indented lines, or its details file
                if held is not None and it["state"] == "doing" and it["owner"] == owner:
                    held.append(it)
                continue
            if it["owner"] != owner:
                continue
            if board.predecessors_done(it, its):
                if on := [i for i in it["links"] if i in waits_on]:      # named only: list order alone is not resting
                    if rests is not None:
                        rests.append((it["id"], on))
                    continue
                ready.append(it["id"])
            elif not it["links"]:
                ordered.append(it["id"])
    return ready, ordered


def startable(root):
    return roadmap_work(root)[0]


def parallel_advice(root):
    """On an existing lead turn only. Roadmap order can rule work out, never prove independence."""
    from . import cores, lead, lessons, progress
    try:
        version = progress.current(root)
        if not version or version['state'] != 'active':
            return ""
        g = lead.info(root)
        me = str(root.resolve())
        if g['lead'] != me or g['goals'].get(me, {}).get('error'):
            return ""
        # A checkpoint whose every open item is on hold can only wait (Praxis R3: a lead idle six hours beside some
        # twenty items free to start): the others are named then, this milestone's first. Any other hold stays silent.
        why = progress.hold(root, root) or ""
        stuck = why.startswith("roadmap work is on hold")
        if (not wanted(root, handoff=True, waits=[], notify_lead=True) or (why and not stuck)
                or not (room := cores.headroom())):
            return ""
        scope = set(version['items'])
        milestone = next(m for m in board.roadmap(root)['milestones'] if m['id'] == version['milestone'])
        ready = set(startable(root)) - {i for c in progress.reviews(root) for i in c['items']}
        group = [i['id'] for i in milestone['items'] if i['id'] in ready]
        if stuck:
            group += [i for i in board.items(board.roadmap(root)) if i in ready and i not in group]
        if not stuck and (len(group) < 2 or not scope.intersection(group)):
            return ""
        claimed = work.of(root).helper_items
        inside = [i for i in group if i in scope and i not in claimed][:5]
        outside = [i for i in group if i not in scope and i not in claimed][:5]
        # A change in load or a shrinking list is no reason to repeat the same options.
        keys = [f"{version['id']}/{version['run']}/{'stuck' if stuck else i in scope}/{i}" for i in inside + outside]
        if not keys or len(lessons.seen_in_window(root, "parallel", keys)) == len(keys):
            return ""
        parts = [f"At this check, {room}. Keep the priority moving."]
        if inside:
            parts.append("Check for independent work in scope (" + ", ".join(inside) +
                         "). Run it in parallel where faster at equal quality.")
        if outside and stuck:
            parts = [f"At this check, {room}. Every open item in this checkpoint is on hold; that pauses those items, not "
                     "the rest of the plan. Free to start outside it (" + ", ".join(outside) + "): take one up now if the "
                     "person already approved it. Use colony progress --define with --items and --words first."]
        elif outside:
            parts.append("Outside this checkpoint (" + ", ".join(outside) +
                         "), only add independent items if the person already authorized expansion "
                         "and delivery won't wait. Use colony progress --define with --items and --words first.")
        return " ".join(parts)
    except Exception:
        return ""  # Optional advice must never suppress the person's messages or break a checkpoint.


def missing_checkpoint(root, ready):
    """A lead between accepted versions has work marked in progress but no checkpoint for it."""
    if not ready:
        return ""
    items = board.items(board.roadmap(root))
    doing = [i for i in ready if items.get(i, {}).get("state") == "doing"]
    if not doing:
        return ""
    return f"The roadmap shows {', '.join(doing[:6])} in progress without an active checkpoint."


def run_out(root, now):
    """The plan's items outside Later, sorted, where it has just run out: this project leads it, every one is done,
    the last within RUN_OUT, and nothing waits with the person (an item at their try, a gate, a question, a version
    at their review: then the close is with them). Else None."""
    from . import lead, progress
    if lead.info(root)['lead'] != str(Path(root).resolve()):
        return None
    road = board.roadmap(root)
    later = progress.unscheduled(root, include_unnumbered=False)
    outside = [it for m in road["milestones"] if "later" not in (m["id"] + " " + m["title"]).lower()
               for it in m["items"] if it["id"] not in later]
    if not outside or any(it["state"] != "done" for it in outside):
        return None
    if (any(it["state"] == "verify" for it in board.items(road).values())
            or any(not g.get("answer") for g in board.gates(root)) or board.asks(root) or progress.reviews(root)):
        return None
    times = board.item_times(root)
    if now - max((times.get(it["id"]) or {}).get("at") or 0 for it in outside) >= RUN_OUT:
        return None
    return sorted(it["id"] for it in outside)


def accepted_handoff(root):
    """A lead with no current version can check its sequence once after an acceptance."""
    from . import lead
    g = lead.info(root)
    if (g['lead'] != str(Path(root).resolve()) or g.get('active_checkpoint')
            or any(c['state'] == 'review' for c in g['checkpoints'])):
        return None
    last = max((c for c in g['checkpoints'] if c['state'] == 'accepted'),
               key=lambda c: c.get('decided_at', ''), default=None)
    if last:
        return [last['id'], last.get('run', 0), last.get('decided_at')]


def just_accepted(root, now):
    """A lead whose last version was accepted within the hour, with none started since."""
    try:
        accepted = accepted_handoff(root)
        return bool(accepted and accepted[2]) and now - board.epoch(accepted[2]) < JUST_ACCEPTED
    except Exception:
        return False


def signature(root):
    """What has to change before an agent is woken again."""
    head = subprocess.run(["git", "-C", str(root), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    from . import lead
    plan = lead.plan_path(root)
    said = board.read(root, "said.jsonl")
    return (head, plan.stat().st_mtime if plan.exists() else 0, len(said))


def woke(root):
    """The signature of the last wake sent while no background work ran, or None."""
    sent = [r for r in board.read(root, "carryon.jsonl") if r.get("sig") and r.get("kind") != "alongside"]
    return sent[-1]["sig"] if sent else None


ON_SCREEN = ("choice", "screen")     # waits drawn in its console: typing in would answer the menu or send their draft


def last_spoke(root):
    last = next((r for r in reversed(board.read(root, "said.jsonl")) if r.get("text")), None)
    return board.epoch(last["at"]) if last else 0


def talking(root, now=None, within=TALKING):
    """The person spoke directly in its console within this window (a quarter hour for carry-on)."""
    now = time.time() if now is None else now
    last = last_spoke(root)
    return bool(last and now - last < within)


def waits_line(waits, rests=()):
    """What waits on the person, as a sentence for a wake (R227), or "": the agent carries on beside it, building
    nothing on top of it; `rests` (roadmap_work's) names the items that wait with it."""
    said = []
    for w in waits:
        if w["kind"] == "gate":
            g = w["gate"]
            said.append(f'the gate "{board.short(g["question"], 80)}"' + (f" on {g['item']}" if g.get("item") else ""))
        elif w["kind"] == "ask":
            a = w["ask"]
            asked = a.get("question") or (board.questions(a["text"]) or [a["text"]])[-1]
            said.append(f'your question "{board.short(asked, 80)}"')
        elif w["kind"] == "verify":
            said.append(f"{w['item']['id']} at their try")
        elif w["kind"] == "checkpoint":
            said.append(f"{w['checkpoint']['id']} at their review")
    if not said:
        return ""
    rest = ", ".join(f"{i} (after {', '.join(on)})" for i, on in rests[:6]) + (" and more" if len(rests) > 6 else "")
    return (f"Waiting on the person: {'; '.join(said[:3])}{' and more' if len(said) > 3 else ''}. "
            f"Build nothing that rests on {'it' if len(said) == 1 else 'those'}"
            + (f": {rest} {'waits' if len(rests) == 1 else 'wait'} with {'it' if len(said) == 1 else 'them'}." if rests else "."))


def wanted(root, *, handoff=False, waits=None, notify_lead=False):
    """Whether this project may be woken to carry on now, by everything but time. What waits on the person holds only
    its own item (startable leaves it out), except a choice drawn on its screen: typing in would answer it. `waits`:
    board.waiting_items, where the caller has read them."""
    from . import lead, progress
    if board.project_settings(root)[1].get("carry_on") == "off" or work.held(root) or board.fenced(root):
        return False
    g = lead.info(root)
    receipt = g['goals'].get(str(Path(root).resolve()), {})
    if (g.get('paused') or g.get('handoff')
            or any(receipt.get(k) for k in ('manual_stop', 'native_stop', 'foreign', 'pending'))):
        return False
    if not handoff and progress.under_way(root):     # a version under way normally carries itself on
        return False
    if any(w["kind"] in ON_SCREEN for w in (board.waiting_items(root) if waits is None else waits)):
        return False
    # A leadership note sends nothing into the builder’s console.
    return notify_lead or not talking(root)


# R201: a version waiting only on the person's review is set aside, and the next starts beside it; the items listed
# name nothing waiting on the person (roadmap_work leaves out what rests on an item at their try or a gate)
REVIEW_ASIDE = ("A version waiting on the person's review is set aside: none of these rests on it, so the next version "
                "can start meanwhile. ")


def tick(now=None):
    """Called by the watcher: wake each project that has sat idle long enough with work it can start."""
    if board.restore_held():
        return
    from . import continuation, hibernate, lead, nest, progress
    now = time.time() if now is None else now
    for root in board.projects():
        if not root.exists():
            continue
        name = console.session_name(root)
        key = str(root)
        try:
            running = console.running(name)
            # asleep (R142) counts as idle: its nudge wakes it (console.type_into), so startable work doesn't wait on it
            snap = (console.snapshot(root, lines=1) if running else
                    {"state": "idle" if hibernate.asleep(root) else "off"})
            state = snap["state"]
        except Exception:
            continue
        if (state != "idle" and not snap.get("resting")) or console.drafting(name) or console.attached(name):
            _idle.pop(key, None)
            continue
        first = _idle.setdefault(key, now)
        if running and state == "idle":
            try:
                nest.stalled(root)
            except Exception:
                pass    # a missing leadership record must not interrupt ordinary carry-on
        if now - first < (SOON if just_accepted(root, now) else IDLE):
            continue
        try:
            current = work.of(root, name=name, now=now)
            version = progress.under_way(root)
            # An active goal blocks restarts even between turns. Only the wake may look past it,
            # after checking the live goal and every thread on its host below.
            active = version and continuation.status(root).get('last_status') == 'active'
            if active and (now - first < IDLE or not current.idle_except_host):
                continue
            busy = not active and bool(current.busy)
            check_order, plan_end, rests, accepted = False, None, [], None
            if busy:
                # Generic wakes while helpers ran mostly went nowhere (80 nudges, 69 ending within three steps).
                # Only unclaimed work changes the signature here. A helper's commits do not re-arm the wake.
                if (now - first < IDLE or version or not current.only_background
                        or lead.info(root)['lead'] != str(root.resolve())):
                    continue
                held = current.helper_items
                ready, _ = roadmap_work(root, rests)
                items = [i for i in ready if i not in held]
                sig = sorted(set(items))
                if not items or any(r.get("kind") == "alongside" and r.get("sig") == sig
                                    for r in board.read(root, "carryon.jsonl")):
                    continue
                # Its console reloads onto a newer model at its next idle point, and more helpers here would put that
                # off (Bookflow's report me1e65f05). Asked again once it has reloaded.
                if (board.registry()["settings"]["auto_update"]
                        and dict(console.model_rollout([root])).get(root) == "waiting"):
                    continue
            else:
                if state != "idle":
                    continue
                if version:
                    items = version['items']
                    run = version['id'], version.get('run', 0)
                    sig = ('idle-goal', *run, *signature(root)) if active else ('handoff', *run)
                else:
                    sig = signature(root)
                    accepted = accepted_handoff(root)
                    if accepted:
                        sig = (*sig, accepted)
                    items, ordered = roadmap_work(root, rests)
                    if not items and ordered and accepted:
                        if any(r.get('order_checked') == accepted for r in board.read(root, 'carryon.jsonl')):
                            continue
                        items, check_order = ordered, True
                        sig = ('order', *accepted)
                    elif not items and (plan_end := run_out(root, now)):
                        sig = ('plan-end', *plan_end)       # once for this plan: a commit or a word doesn't renew it
                        if any(r.get('plan_end') == plan_end for r in board.read(root, 'carryon.jsonl')):
                            continue
                if not (items or plan_end) or woke(root) == list(sig):
                    continue
            waits = board.waiting_items(root)
            if not wanted(root, handoff=bool(version), waits=waits):
                continue
            if version and not continuation.missing_handoff(root, version, active=active):
                continue
        except Exception:
            continue
        if plan_end:                # guides/roadmap.md: the next step on the vision's path is the lead's
            text = ("[colony] Idle, and the plan has nothing open outside Later. Read the roadmap guide. "
                    "First compare Later with planned and finished work. If only deferred ideas remain, ask the "
                    "person once which, if any, to plan. Leave them unscheduled until they choose. Otherwise "
                    "continue the agreed path with the next approved milestone.")
        else:
            gap = missing_checkpoint(root, items) if accepted and not check_order else ""
            text = (f"[colony] {gap + ' ' if gap else ''}Idle, with roadmap items that can start: {', '.join(items[:6])}"
                    f"{' and more' if len(items) > 6 else ''}. Start the priority and run independent approved items alongside it where that saves time. "
                    f"The project lead starts the next approved checkpoint with colony progress --start ID, defining it if needed. "
                    # Dec 16 (dev report): "only work already approved to run alongside it" named nothing a lead could check
                    f"{REVIEW_ASIDE if not version and progress.reviews(root) else ''}"
                    # a hold said only in the reply is read by no one: the next commit would wake it for the same item
                    f"If something holds one, record it where it lasts: a decision for the person as a gate on it "
                    f"(colony gate ... --item {items[0]}), anything else as \"on hold: why\" in its text.")
        if busy:
            running_work = "your helpers" if current.handed_jobs or current.screen_helpers else "your background work"
            listed = ", ".join(items[:6]) + (" and more" if len(items) > 6 else "")
            text = (f"[colony] With {running_work} still running, {listed} {'look' if len(items) > 1 else 'looks'} "
                    "free to start. Start each you are confident runs alongside without trouble (no shared files, no result "
                    "it needs first), or record why each waits with \"on hold: why\" in its item text or a gate on the "
                    "item.")
            if waits:
                text += " Take only work already approved to run alongside what waits for the person."
        elif active:
            text = (f"[colony] Your goal for {version['id']} is active but no turn is running. "
                    f"Continue its approved work, present it if verified, or record what holds it. {progress.LEAD_HANDOFF}")
        elif version:
            text = (f"[colony] The goal for {version['id']} ended while its checkpoint is still open. "
                    f"Check what was delivered, finish its handoff, or record what holds it. {progress.LEAD_HANDOFF}")
        elif check_order:
            text = (f"[colony] {accepted[0]} was accepted. Roadmap order is the only recorded dependency for "
                    f"{', '.join(items[:6])}. Check whether any approved work can proceed independently. "
                    "If so, put it in the appropriate order and start its checkpoint with colony progress --start ID. "
                    "Otherwise record the dependency or that the approved work is finished.")
        aside = "" if busy or version else waits_line(waits, rests)   # R227: carry on beside what waits
        if aside:
            text += " " + aside
        if console.type_into(name, text):
            _idle.pop(key, None)
            board.append(root, "carryon.jsonl", {"at": board.now(), "items": items[:6], "sig": list(sig),
                                                 "kind": "alongside" if busy else "idle",
                                                 "waits": [w["key"] for w in waits or []],   # what it carried on beside
                                                 **({"resting": [i for i, _ in rests]} if rests else {}),
                                                 **({"order_checked": accepted} if check_order else {}),
                                                 **({"plan_end": plan_end} if plan_end else {})})


# --- an item taken up that the person didn't just ask for: its shape, said at the mark (R154) ----------------------

SHAPE = 10 * 60              # seconds after an item is first taken up in which its reminder may still be sent


def shape_due(root, now=None):
    """Items this project took up for the first time in the last few minutes, while the person wasn't in conversation
    with it, and not yet reminded of: [(id, its words)]. Across 33 starts on every project, the shape was told in
    full at 5, and the guide that asks for it was read before the moment and not acted on at it; the one start that
    followed colony's own line gave all five lines. Half the starts were things the person had asked for minutes
    before: those are left alone (their answer, gate g794c00db), by the only sign colony has, that they had just
    spoken to it. Whether they asked for the item longer ago, or a rule of theirs covers it, the agent knows and
    colony doesn't, so the line says so."""
    from . import lead
    now = time.time() if now is None else now
    recs, its = board.item_times(root), board.items(board.roadmap(root))
    told = {i for r in board.read(root, "carryon.jsonl") for i in r.get("shape") or ()}
    said = [r for r in board.read(root, "said.jsonl") if r.get("text")]
    spoke = board.epoch(said[-1]["at"]) if said else 0
    shared = lead.group(root)
    due, quiet = [], []
    for iid, r in recs.items():
        first = r.get("first")
        if r.get("state") != "doing" or not first or first != r.get("started") or now - first > SHAPE or iid in told:
            continue                                  # not under way, taken up again, long since, or already said
        if shared and Path(lead.owner(root, iid)).resolve() != Path(root).resolve():
            continue
        (quiet if first - spoke < TALKING else due).append((iid, (its.get(iid) or {}).get("text", "")))
    if quiet:
        board.append(root, "carryon.jsonl", {"at": board.now(), "shape": [i for i, _ in quiet], "left": "in conversation"})
    return due


def shape(now=None):
    """Called by the watcher: tell each project's agent, once, at the moment it takes up an item the person didn't
    just ask for, to give them the item's shape."""
    for root in board.projects():
        try:
            if not root.exists() or work.held(root):
                continue
            due = shape_due(root, now)
            if not due:
                continue
            names = ", ".join(f"{i} ({t[:60].rsplit(' ', 1)[0] if len(t) > 60 else t})" if t else i for i, t in due[:3])
            text = (f"[colony] You took up {names}. If the person didn't ask for {'it' if len(due) == 1 else 'these'} or "
                    f"agree to {'it' if len(due) == 1 else 'them'}, and no rule of theirs covers it, tell them "
                    f"{'its' if len(due) == 1 else 'each'} shape now if you haven't, in five short lines: what it is, why "
                    f"now, what it rests on, what done looks like, what it will ask of them. It is not a question: carry on. "
                    f"If they did, nothing is needed.")
            if console.type_into(console.session_name(root), text):
                board.append(root, "carryon.jsonl", {"at": board.now(), "shape": [i for i, _ in due]})
        except Exception:
            continue


# --- a hold on the person that never reached their list (R232) ------------------------------------------------------

# An item under way whose hold waits on the person's word, said only in the plan, reaches no one: one decision sat in a
# plan 27 days before it reached their list, and they answered in 9 minutes. The words must name the person plainly
# (the person's, your or their name's review, answer, OK, verdicts on named items; the person, you or their name to
# answer, decide, approve), after a word of waiting: a wrong nudge costs more than a missed one, so a hold on another
# project, a date or a reading, an act of theirs (a talk, the asks they make), or one that only mentions the person, is
# left alone. Read on the plans across the board, Dec 6: "waiting only on the person's review", "waits for <name>'s R38
# and R43 verdicts" are one; "its reading, Dec 9", "checks still reaching the person", "for your generator" are not.
_WAITING = r"\b(?:wait(?:s|ing)?(?:\s+only)?\s+(?:on|for)|on\s+hold\s+for|await(?:s|ing)?|until|pending|needs?)\b"
_WORD = (r"(?:word|answer|decision|approval|ok|okay|go-ahead|yes|review|read|try|sign-off|say|call|choice|verdict|"
         r"feedback)s?")
_ACT = r"(?:answers?|decides?|approves?|signs?\s+off|tr(?:y|ies)|says?|chooses?|confirms?|reviews?)"
# Plans say who said what as "(Name, 2026-11-12)", "(Name, Nov 12)" or "(Name 9 and 10 Nov)": the person's name is the
# one that clearly leads (Dec 6, across every plan: 130 to the next name's 3). Learned as colony runs, never written in.
ATTRIBUTED = re.compile(r"\(([A-Z][a-z]+)(?:,\s*|\s+)(?:\d{4}-\d{2}-\d{2}|\d{1,2}(?:\s+and\s+\d{1,2})?\s+[A-Z][a-z]{2}|"
                        r"[A-Z][a-z]{2}\s+\d{1,2})\b")
NAMED, LEADS = 10, 5            # times said, and times the next name: below either, no name is taken


def person_name(texts):
    """The name the plans attribute the person's words to, or None where none clearly leads."""
    counts = collections.Counter(m[1] for t in texts for m in ATTRIBUTED.finditer(t)).most_common(2)
    if not counts or counts[0][1] < NAMED or len(counts) > 1 and counts[0][1] < LEADS * counts[1][1]:
        return None
    return counts[0][0]


@functools.lru_cache(maxsize=8)
def person_hold(name=None):
    """What a hold says when it waits on the person's word, with their name where the plans give it."""
    name = [re.escape(name)] if name else []
    theirs = r"\b(?:" + "|".join([r"the person['’]s", "your"] + [n + "['’]s" for n in name]) + r")\s+(?:own\s+)?"
    they = r"\b(?:" + "|".join(["the person", "you"] + name) + r")\s+(?:to\s+)?"
    return re.compile(_WAITING + r"[^.]*?(?:" + theirs + r"(?:(?:R\d+|and)[\s,]+){0,6}" + _WORD + r"\b|" + they + _ACT
                      + r"\b)", re.I)


PERSON_HOLD = person_hold()
# Their word recorded after the hold, with its date, has come: the hold waits on no one now (one held "on the
# person's review" was followed by "Approved 2026-11-20"), and telling it again would be a wrong nudge. Undated, the word
# is the item's own prose ("the agreed shape", in a hold on two verdicts that waited 4 days, Nov 16-20), not an answer.
_DATE = r"(?:20\d\d-\d\d-\d\d|(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?\s+\d{1,2}\b|\d{1,2}\s+(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec))"
ANSWERED = re.compile(r"\b(?:approved|answered|accepted|signed off|go-ahead given|agreed)\b\W{0,3}(?:[A-Z][\w’']*,?\s+)?"
                      + _DATE, re.I)


def hold_words(it):
    """The sentence an item's hold is said in, from its plan line and indented lines: the hold to the sentence's end,
    and what its words say after it."""
    words = it["text"] + "\n" + it["desc"]
    held = board.still_held(words)
    if not held:
        return "", ""
    start = held.start() + len(re.match(r"[\s.;:,(—–]*", words[held.start():]).group())
    end = re.search(r"\.(?:\s|$)|\n", words[held.end():])
    stop = held.end() + (end.end() if end else len(words))
    return " ".join(words[start:stop].split()), words[stop:]


def on_the_person(root, name=None, road=None):
    """This project's own items under way whose hold, in its plan, waits on the person: [(id, the hold's words)].
    `name`: the person's, as the plans give it (person_name); `road`: a plan to read in place of today's."""
    me, says = str(Path(root).resolve()), person_hold(name)
    out = []
    for it in board.items(road or board.roadmap(root)).values():
        if it["state"] != "doing" or not it.get("held") or it.get("owner", me) != me:
            continue
        said, after = hold_words(it)
        if said and says.search(said) and not ANSWERED.search(after):
            out.append((it["id"], said))
    return out


def unlisted(root, name=None):
    """Holds on the person with nothing of their item on the person's list (no open gate on it or naming it, no open
    question naming it), not yet told in these words: [(id, words)]."""
    held = on_the_person(root, name)
    if not held:
        return []
    told = {}
    for r in board.read(root, "carryon.jsonl"):
        if r.get("hold"):
            told[r["hold"]] = r.get("words")
    gates = [g for g in board.gates(root) if not g["answer"]]
    listed = " ".join([g["question"] for g in gates] + [a.get("question", "") + " " + a["text"] for a in board.asks(root)])
    gated = {g.get("item") for g in gates}
    return [(i, w) for i, w in held if told.get(i) != w and i not in gated
            and not re.search(rf"\b{re.escape(i)}\b", listed)]


def holds():
    """Called by the watcher: tell each project's agent, quietly and once for each wording, of an item it holds on the
    person that has nothing on their list. The plans are read for the person's name once a pass."""
    from . import lead
    roots, plans = [r for r in board.projects() if r.exists()], {}
    for root in roots:
        try:
            path = lead.plan_path(root).resolve()
            if path not in plans and path.exists():
                plans[path] = path.read_text()
        except (OSError, ValueError):
            continue
    name = person_name(plans.values())
    for root in roots:
        try:
            for iid, words in unlisted(root, name):
                board.add_note(root, None, f"{iid} is on hold for the person (\"{board.short(words, 160)}\"), but "
                               "nothing of it is on their list, so they don't know it waits on them. Put it to them as "
                               f"a gate (colony gate \"the question\" --item {iid}), or say in the hold what else it "
                               "waits on.", author="colony", quiet=True, kind="hold")
                board.append(root, "carryon.jsonl", {"at": board.now(), "hold": iid, "words": words})
        except Exception:
            continue
