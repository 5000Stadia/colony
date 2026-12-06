"""Carry on: an agent sitting idle with roadmap work it can start is told so, by rule, with no model.

Once a project's console has sat idle a while, with nothing typed into it and no one looking at it, no question of
its own waiting on the person, the person not talking with it lately, no version under way (that carries on by
itself), its program not at a usage limit, and roadmap items it owns that can start (not done, not under Later,
nothing they wait on unfinished, no decision about them open), colony types one short wake into its console: those
items, and to carry on with the smartest next one or record what holds it where this rule reads it (a gate on the
item, or "on hold" in its text), since a reply is read by no one. Once per stretch: it is woken again only after something
has changed (a commit, the plan, the person's words); that memory is the project's own carryon.jsonl, so a restart of
the board forgets nothing. An item the person parked (its text says so) is not work to start. A project can turn it
off (its carry_on setting).
"""
import re
import subprocess
import time
from pathlib import Path

from . import board, console, work

IDLE = 10 * 60               # seconds idle before a wake
TALKING = 15 * 60            # the person spoke to it this recently: they're in a conversation, leave it to them
# The roadmap has no mark for "the person parked this", only their words in the item, so those are read; reading one
# wrongly only leaves out a nudge, which costs less than waking an agent for work it was told to leave. The last word
# stands: "On hold: … Off hold 2026-11-20" is free (board.still_held).
_idle = {}


def roadmap_work(root):
    """Owned items ready now, and those waiting only by their position in a sequence."""
    from . import progress
    road = board.roadmap(root)
    its = board.items(road)
    gates = board.gates(root)
    if any(board.due(g) and not g.get("item") for g in gates):
        return [], []
    open_gates = {g.get("item") for g in gates if not g.get("answer")}
    later = progress.unscheduled(root, include_unnumbered=False)
    owner = str(Path(root).resolve())
    ready, ordered = [], []
    for m in road["milestones"]:
        if "later" in (m["id"] + " " + m["title"]).lower():
            continue
        for it in m["items"]:
            if it["state"] not in ("todo", "doing") or it["id"] in open_gates or it["id"] in later:
                continue
            if it["held"]:          # its words hold it: its line, its indented lines, or its details file
                continue
            if it["owner"] != owner:
                continue
            if board.predecessors_done(it, its):
                ready.append(it["id"])
            elif not it["links"]:
                ordered.append(it["id"])
    return ready, ordered


def startable(root):
    return roadmap_work(root)[0]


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


def signature(root):
    """What has to change before an agent is woken again."""
    head = subprocess.run(["git", "-C", str(root), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    from . import lead
    plan = lead.plan_path(root)
    said = board.read(root, "said.jsonl")
    return (head, plan.stat().st_mtime if plan.exists() else 0, len(said))


def woke(root):
    """The signature the last wake was sent under, from the log (a list, as it was written), or None."""
    sent = [r for r in board.read(root, "carryon.jsonl") if r.get("sig")]
    return sent[-1]["sig"] if sent else None


def wanted(root, *, handoff=False):
    """Whether this project may be woken to carry on now, by everything but time."""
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
    if board.asks(root) or board.waiting_items(root) and any(
            w["kind"] in ("ask", "choice", "screen") for w in board.waiting_items(root)):
        return False
    said = [r for r in board.read(root, "said.jsonl") if r.get("text")]
    if said and time.time() - board.epoch(said[-1]["at"]) < TALKING:
        return False
    return True


def tick(now=None):
    """Called by the watcher: wake each project that has sat idle long enough with work it can start."""
    if board.restore_held():
        return
    from . import continuation, hibernate, progress
    now = time.time() if now is None else now
    for root in board.projects():
        if not root.exists():
            continue
        name = console.session_name(root)
        key = str(root)
        try:
            running = console.running(name)
            # asleep (R142) counts as idle: its nudge wakes it (console.type_into), so startable work doesn't wait on it
            state = console.snapshot(root, lines=1)["state"] if running else "idle" if hibernate.asleep(root) else "off"
        except Exception:
            continue
        if state != "idle" or console.drafting(name) or console.attached(name):
            _idle.pop(key, None)
            continue
        first = _idle.setdefault(key, now)
        if now - first < IDLE:
            continue
        try:
            # its helpers or background work tell it when they end, on its screen or handed to another program: a nudge
            # meanwhile wakes it for nothing (one project's lead, two weeks to 2026-11-01: 80 nudges, 69 ending within
            # three steps while its helpers still ran)
            if work.of(root, name=name, now=now).busy:
                continue
            version = progress.under_way(root)
            sig = ('handoff', version['id'], version.get('run', 0)) if version else signature(root)
            accepted = None if version else accepted_handoff(root)
            if accepted:
                sig = (*sig, accepted)
            check_order = False
            if version:
                items = version['items']
            else:
                items, ordered = roadmap_work(root)
                if not items and ordered and accepted:
                    if any(r.get('order_checked') == accepted for r in board.read(root, 'carryon.jsonl')):
                        continue
                    items, check_order = ordered, True
                    sig = ('order', *accepted)
            if not items or woke(root) == list(sig) or not wanted(root, handoff=bool(version)):
                continue
            if version and not continuation.missing_handoff(root, version):
                continue
        except Exception:
            continue
        text = (f"[colony] Idle, with roadmap items that can start: {', '.join(items[:6])}"
                f"{' and more' if len(items) > 6 else ''}. Carry on with the smartest next one toward the vision. "
                f"The project lead starts the next approved checkpoint with colony progress --start ID, defining it if needed. "
                f"During review, only take work already approved to run alongside it. "
                # a hold said only in the reply is read by no one: the next commit would wake it for the same item
                f"If something holds one, record it where it lasts: a decision for the person as a gate on it "
                f"(colony gate ... --item {items[0]}), anything else as \"on hold: why\" in its text.")
        if version:
            text = (f"[colony] The goal for {version['id']} ended while its checkpoint is still open. "
                    f"Check what was delivered, finish its handoff, or record what holds it. {progress.LEAD_HANDOFF}")
        elif check_order:
            text = (f"[colony] {accepted[0]} was accepted. Roadmap order is the only recorded dependency for "
                    f"{', '.join(items[:6])}. Check whether any approved work can proceed independently. "
                    "If so, put it in the appropriate order and start its checkpoint with colony progress --start ID. "
                    "Otherwise record the dependency or that the approved work is finished.")
        if console.type_into(name, text):
            _idle.pop(key, None)
            board.append(root, "carryon.jsonl", {"at": board.now(), "items": items[:6], "sig": list(sig),
                                                 **({"order_checked": accepted} if check_order else {})})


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
