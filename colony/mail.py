"""Mail between projects: one inbox per project, created with the project, nothing before the first.

A project's address is its name on the board. A message is kept in the recipient's `.board/mail.jsonl`
and copied to the sender's, so each project holds its own conversation. It reaches the recipient's
agent through the board's hooks on its next turn; if that session is idle or not running, the watcher
wakes it. `--ask` marks a message that expects an answer; `colony reply` answers it. `--urgent` is typed
in even while the recipient is mid-turn (Claude Code queues it); otherwise mail waits for the turn to end, unless
the recipient waits on its mail then (R237, below).
Mail itself is provider-agnostic: files and the `colony` command. PROVIDER: only the mid-turn typing assumes
Claude Code (see console.type_into).
"""
import re as _re
import secrets
import sys
from contextlib import contextmanager
from pathlib import Path

from . import board

FILE = "mail.jsonl"


def names(roots=None):
    """Each project's address: its folder name, made unique on the board if two share one."""
    out, seen = {}, {}
    for p in board.projects() if roots is None else roots:
        base = p.name
        seen[base] = seen.get(base, 0) + 1
        out[p] = base if seen[base] == 1 else f"{base}-{seen[base]}"
    return out


def address(root):
    return names().get(Path(root), Path(root).name)


def resolve(name):
    """The project an address names: its folder's address first, else the one project the person named so (a second
    agent called Onyx, an original renamed Amber whose folder keeps its old name), else the one they also call so,
    in any case (R273)."""
    every = names()
    for p, n in every.items():
        if n == name:
            return p
    from .project_names import known_as, name_of
    named = [p for p in every if name_of(p) == name]
    if len(named) == 1:
        return named[0]
    called = known_as(name, every)
    if len(called) == 1:
        return called[0]
    raise KeyError(name)


def send_name(root):
    """The name `colony send` reaches a project by: its own name where that alone reaches it, else its address."""
    from .project_names import name_of
    called = name_of(root)
    try:
        return called if resolve(called) == Path(root) else address(root)
    except KeyError:
        return address(root)


def reader(root):
    """Who reads mail addressed to a project: the project, or, once its lead has moved to another agent sharing its
    folder (colony track --role lead), that lead, since the others know the project by its own name. On Nov 24 two
    projects' mail waited unseen in the outgoing lead's inbox. Mail to a member by its own name stays its own. While
    the lead moves, the incoming one reads it (Nov 24: an outgoing lead's handover to the project came back to it), and
    a sender's own mail never comes back to it."""
    from . import lead
    g = lead.group(root)
    if not g or str(Path(root).resolve()) != g['canonical']:
        return root
    reads = (g.get('handoff') or {}).get('incoming') or g['lead']
    mine = board.root_of()
    if reads == g['canonical'] or (mine and str(Path(mine).resolve()) == reads):
        return root
    return next((p for p in names() if str(Path(p).resolve()) == reads), root)


def shown(name):
    """A sender's name as people and agents read it: mail from colony's retired steward (R152) is stored as from
    "monitor", and still reads as its own."""
    return "the steward (retired)" if name == "monitor" else name


def sender():
    """Who is writing: the project whose folder this runs in, or the person."""
    here = board.root_of()
    if here in names():
        return here, address(here)
    return None, "the person"


def blocker(root, snap=None, *, person=False):
    """Known local reasons for delay. Cached authentication is explicitly a last check, not a fresh probe."""
    from . import providers, usage
    if board.paused(root):
        return {'code': 'project-paused', 'reason': "the person paused the recipient; it hears its mail when they resume it"}
    if why := usage.turn_hold(root, person=person):
        return {'code': 'usage-limit', 'reason': why}
    paused = usage.paused().get(str(root))
    if paused:
        window = paused.get('window', 'usage')
        reset = usage.when(paused.get('resets_at'))
        # colony won't start it before the reset, but a recipient the person is working with reads its mail at its next
        # turn: said so, since "delayed; resets Saturday" was relayed to the person as a project paused until then
        held = (paused.get('windows') or {}).get(window) or {}
        if held.get('program'):
            other = providers.PROVIDERS.get(held['program'])
            share = usage.week_limits(root).get(held['program'])
            where = (f"recipient is in its week pause (set to stop at {share:g}% of its program's week; " if share else
                     "recipient is in its week pause (") + f"{other.label if other else held['program']}'s week is past that, resets {reset}): "
        else:
            where = f"recipient is in its configured {window} safe-pause window (resets {reset}): "
        return {'code': 'usage-pause', 'reason': where +
                "colony won't start it for this before then; it reads it at its next turn, which can be sooner"}
    if snap and snap.get('delivery_blocker'):
        known = snap['delivery_blocker']
        return {'code': known.get('code', ''), 'reason': known['reason']}
    provider = providers.of(root)
    signed_out = board.signed_out().get(providers.key(provider))
    if signed_out:
        return {'code': 'signed-out',
                'reason': f"{provider.label} was signed out at the last check ({signed_out}); current authentication is unconfirmed"}
    if snap and snap.get('state') == 'off':
        return {'code': 'console-off', 'reason': 'recipient console is not running; no underlying cause is known'}
    return None


NO_REPLY = _re.compile(r"\bno (reply|answer|response)s? (is )?(needed|necessary|required|expected)\b"
                       r"|\bno need to (reply|answer|respond)\b", _re.I)


def asks_answer(text, ask=True):
    """A message marked as asking whose own words say no reply is needed doesn't ask: it would wait unanswered at
    every session start, and a reply would tell the sender nothing. Where it also puts a question, the ask stands:
    the words were about one part of it (a project's report: five questions, then a paragraph for information, sent
    as plain mail and asked again). Read only for mail sent before Nov 23: since then the sender's --ask is kept and
    the sender warned (`says_no_reply`), since requests put without a question mark read as needing none (a
    project's report: five points to settle, one ending 'no reply needed on this unless a point is wrong')."""
    return bool(ask) and not (NO_REPLY.search(text or "") and "?" not in (text or ""))


def says_no_reply(text):
    """The words of an asking message say no reply is needed and it puts no question: the sender is told, and the
    ask is kept as they set it."""
    return bool(NO_REPLY.search(text or "")) and "?" not in (text or "")


def send(to, text, ask=False, re=None, urgent=False, dev=False, quiet=False, by=None, *, ident=None, next_turn=False,
         idea=False):
    """`dev`: a report of where colony's shape got in the way (R148), tagged and quiet. `quiet`: any mail with nothing
    to act on at once (the person, Nov 28: a low-priority note needn't take a turn of its own). Quiet mail waits for
    the recipient's next turn, handed with its prompt, or its idle mark (50 minutes quiet: monitor.py, Dec 7); past
    the mark or asleep, a small model reads it and it wakes them only if it needs them. `by`: who writes, where it is colony's own code and not the project or person it runs
    beside ("colony": the daily check, R210)."""
    if idea:
        own = board.dev_mode()
        if not own or resolve(to) != own:
            raise ValueError("Ideas go to Colony with Dev mode on.")
        if dev or not text.strip():
            raise ValueError("Send a concrete observation with --idea alone. Use --dev for a problem.")
        if not sender()[0]:
            raise ValueError("Send an idea from a tracked project so Colony can answer it.")
        next_turn = True
    if next_turn and (ask or urgent):
        raise ValueError("Next-turn mail cannot also request a reply or interrupt a turn.")
    if not board.registry()["settings"]["messaging"]:
        raise PermissionError("messaging between projects is off (colony settings messaging on)")
    try:
        dest, msg, src_root = _compose(to, text, ask, re, urgent, dev, quiet or next_turn, by, ident=ident)
        if next_turn:
            msg["low"] = True  # like a next-turn note, never start a turn at the idle mark or on a sleeper
        if idea:
            msg["idea"] = True  # Separate from dev reports, which count as friction and keep replay snapshots.
    except (KeyError, PermissionError, OSError):
        raise
    except Exception as err:
        # colony's own fault, said as whether anything went (Nov 29: a send met colony's code mid-change, and its
        # sender couldn't tell whether to send again)
        raise RuntimeError(f"not sent, nothing was queued ({err.__class__.__name__}: {err}); sending it again is "
                           "safe") from err
    # Keep the sender's record first: a source failure must not look like a successful send.
    if src_root and src_root != dest:
        try:
            board.append(src_root, FILE, msg)
        except OSError as err:
            raise OSError(f"{msg['id']}: could not record sender copy; recipient was not queued: {err}") from err
    try:
        board.append(dest, FILE, msg)
    except OSError as err:
        reason = f"recipient inbox write was not confirmed (a partial write may have queued it): {err}"
        if src_root and src_root != dest:
            try:
                board.append(src_root, FILE, {'type': 'delivery', 'of': msg['id'], 'at': board.now(),
                                            'status': 'failed', 'reason': reason, 'code': 'file-write'})
            except OSError as source_err:
                reason += f"; could not record failure in sender log: {source_err}"
        raise OSError(f"{msg['id']}: {reason}") from err
    try:
        known = blocker(dest)
        if known:
            # The command returns this reason directly, so a second note would only repeat it.
            return report(dest, [msg], 'delayed', **known, notify=False)[0]
    except Exception as err:
        raise (OSError if isinstance(err, OSError) else RuntimeError)(
            f"{msg['id']}: message is queued, so don't send it again, but its delivery status could not be recorded "
            f"({err.__class__.__name__}: {err})") from err
    return msg


def _compose(to, text, ask, re, urgent, dev, quiet, by=None, *, ident=None):
    """(the recipient's root, the message, the sender's root where it keeps a copy)."""
    dest = reader(resolve(to))
    to = address(dest)
    src_root, src = (None, by) if by else sender()
    msg = {"type": "message", "id": ident or "m" + secrets.token_hex(4), "at": board.now(), "from": src, "to": to,
           "text": text.strip(), "ask": bool(ask), "asked": bool(ask), "re": re, "urgent": urgent,
           **({"dev": True} if dev else {}), **({"quiet": True} if dev or quiet else {}),
           "delivery": {'status': 'queued', 'reason': '', 'code': '', 'at': board.now()}}
    if src_root and Path(src_root) in names():
        msg['source_root'] = str(src_root)
    else:
        src_root = None
    return dest, msg, src_root


def messages(root):
    """Every message this project holds, folded with whether it was delivered and answered."""
    out = {}
    for e in board.read(root, FILE):
        if e["type"] == "message":
            out.setdefault(e["id"], dict(e, delivered_at=None, answer=None, ask=e["ask"] if "asked" in e else asks_answer(e["text"], e["ask"])))
            out[e['id']].setdefault('delivery', {'status': 'queued', 'reason': '', 'code': '', 'at': e['at']})
        elif e["type"] == "delivered" and e["of"] in out:
            out[e["of"]]["delivered_at"] = e["at"]
            out[e['of']]['delivery'] = {'status': 'handed', 'reason': '', 'code': '', 'at': e['at']}
        elif e['type'] == 'delivery' and e['of'] in out:
            out[e['of']]['delivery'] = {k: v for k, v in e.items() if k not in ('type', 'of')}
            if not out[e['of']]['delivered_at']:
                out[e['of']]['delivered_at'] = e.get('handed_at') or (e['at'] if e['status'] == 'handed' else None)
    for m in out.values():
        if m["re"] in out and m["delivery"].get("status") != "failed":
            out[m["re"]]["answer"] = m
    return sorted(out.values(), key=lambda m: m["at"])


def inbox(root):
    me = address(root)
    return [m for m in messages(root) if m["to"] == me]


def read_inbox(root):
    """Inbox rows for readers that only inspect them."""
    root = Path(root)
    try:
        rows = _messages_at(root, board.file_stamp(root / ".board" / FILE))
    except FileNotFoundError:
        return []
    me = address(root)
    return [m for m in rows if m["to"] == me]


@board.newest
def _messages_at(root, stamp):
    return messages(root)


def unanswered(root):
    return [m for m in inbox(root) if m["ask"] and not m["answer"]]


def open_ideas(root):
    """A handoff only means the agent saw the ticket. Its linked reply records the decision."""
    return [m for m in read_inbox(root) if m.get("idea") and not m["answer"]]


def deliver(root, session=False, mark=True):
    """Mail the agent has not been handed, marked as handed (mark=False: the caller marks it once shown); at a
    session's start instead the questions it has not answered yet, so nothing waits unseen. New mail waits for a
    prompt, as new notes do (board.deliver): a session's start starts no turn."""
    if session:
        return [], [m for m in unanswered(root) if m["delivered_at"]]
    fresh = [m for m in inbox(root) if not m["delivered_at"]]
    still = []
    if mark:
        delivered(root, fresh)
    return fresh, still


@contextmanager
def _lock(root):
    import fcntl
    path = Path(root) / '.board' / 'mail.lock'
    with path.open('a') as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield


def report(root, originals, status, reason='', code='', *, notify=True):
    """Record the recipient's reality first, then finish sender feedback, retrying after partial writes.

    Handed means a hook handed the message to the session, never proof that it was read or answered.
    """
    with _lock(root):
        updated = _report(root, originals, status, reason, code, notify=notify)
        current, _ = _repair(root)
        return [current[m['id']] for m in updated]


def _record(root, message, status, reason='', code='', *, notify=True):
    previous = message['delivery']
    event = {'type': 'delivery', 'of': message['id'], 'at': board.now(), 'status': status,
             'reason': reason, 'code': code}
    if message['delivered_at'] or status == 'handed':
        event['handed_at'] = message['delivered_at'] or event['at']
    if status in ('delayed', 'reply-delayed'):
        event['reported'] = bool(previous.get('reported') or not notify)
        if notify:
            event['note_id'] = 'n' + secrets.token_hex(4)
    elif previous['status'] in ('delayed', 'reply-delayed'):
        event['note_id'] = 'n' + secrets.token_hex(4)
    # The stable note identity must exist here before any sender log or note can be changed.
    board.append(root, FILE, event)
    message['delivery'] = {k: v for k, v in event.items() if k not in ('type', 'of')}
    if status == 'handed' and not message['delivered_at']:
        message['delivered_at'] = event['at']
    return event


def _report(root, originals, status, reason, code, *, notify):
    if status not in ('delayed', 'reply-delayed', 'handed'):
        raise ValueError(f'unknown mail delivery status: {status}')
    current = {m['id']: m for m in inbox(root)}
    updated = []
    for original in originals:
        m = current.get(original['id'])
        if not m:
            continue
        previous = m['delivery']
        if status == 'delayed' and m['delivered_at']:
            updated.append(m)
            continue
        if status == 'reply-delayed' and (not m['delivered_at'] or not m['ask'] or m['answer']):
            updated.append(m)
            continue
        if status == 'handed' and previous['status'] == 'handed':
            updated.append(m)
            continue
        if (previous.get('status'), previous.get('reason', ''), previous.get('code', '')) == (status, reason, code):
            updated.append(m)
            continue
        _record(root, m, status, reason, code, notify=notify)
        updated.append(m)
    return updated


def repair(root):
    """Finish pending sender feedback, even for handed FYI or answered asks, without delivering mail again."""
    # An idle watcher must not create bookkeeping before a project's first message. Once a log has work,
    # _repair reads it under the lock; a message arriving after this look waits for the next tick.
    path = Path(root) / '.board' / FILE
    try:
        if not path.stat().st_size:
            return
    except FileNotFoundError:
        return
    # Repaired whole, with no mailbox written to since, it has nothing to finish: reading each one twice a pass was the
    # watcher's largest single cost (Dec 23).
    projects = names()
    if _repaired.get(path) == _mailboxes(projects):
        return
    with _lock(root):
        look = _mailboxes(projects)                          # before they are read: what arrives meanwhile is read next pass
        if _repair(root, projects)[1]:
            _repaired[path] = look
        else:
            _repaired.pop(path, None)


_repaired = {}                       # a mailbox -> every mailbox's stamp when its feedback was last all written


def _mailboxes(projects):
    """Each project's mailbox as it stands: its stamp, or None before its first message."""
    out = {}
    for root in projects:
        try:
            out[str(root)] = board.file_stamp(Path(root) / '.board' / FILE)
        except OSError:
            out[str(root)] = None
    return out


def _repair(root, projects=None):
    """(this project's messages by id, whether every sender's feedback got written)."""
    whole = True
    current = {m['id']: m for m in inbox(root)}
    history = {ident: [] for ident in current}
    originals = {}
    for event in board.read(root, FILE):
        if event['type'] == 'message' and event['id'] in current:
            originals.setdefault(event['id'], event)
        elif event['type'] == 'delivery' and event['of'] in history:
            history[event['of']].append(event)
    projects, sources = names() if projects is None else projects, {}
    for ident, m in current.items():
        if m['delivery']['status'] == 'reply-delayed' and m['answer']:
            answer = m['answer']
            state = ('was handed to the sender session' if answer['delivered_at'] else
                     'was recorded; its delivery is unconfirmed' if answer['delivery']['status'] == 'failed' else
                     'is queued for the sender')
            history[ident].append(_record(root, m, 'handed', f"answer {answer['id']} {state}"))
        if history[ident]:
            try:
                _feedback(root, m, history[ident], originals[ident], projects, sources)
            except OSError:
                # Sender storage cannot revoke an already flushed handoff. The watcher retries this log.
                # A failed flush may still have appended: reload before another message uses the cache.
                sources.clear()
                whole = False
    return current, whole


def _feedback(root, message, history, original, projects, sources):
    stored = message.get('source_root')
    source = Path(stored) if stored else next((p for p, name in projects.items() if name == message['from']), None)
    if source not in projects:
        return
    if source not in sources:
        copies = {m['id']: m['delivery'] for m in messages(source)} if source != Path(root) else {}
        sources[source] = copies, {n['id']: n for n in board.notes(source)}
    copies, notes = sources[source]
    event = history[-1]
    if source != Path(root):
        if message['id'] not in copies:
            board.append(source, FILE, original)
            copies[message['id']] = None
        if copies[message['id']] != message['delivery']:
            board.append(source, FILE, event)
            copies[message['id']] = message['delivery']
    superseded = 'Superseded by the current mail delivery status.'
    seen = False
    for earlier in reversed(history[:-1]):
        if earlier['status'] not in ('delayed', 'reply-delayed'):
            break
        note = notes.get(earlier.get('note_id'), {})
        seen = seen or earlier.get('reported') or note.get('delivered_at') or (
            note.get('addressed_at') and note.get('reply') != superseded)
    for earlier in history[:-1]:
        note = notes.get(earlier.get('note_id'))
        if note and not note['addressed_at']:
            stamp = board.now()
            board.append(source, 'notes.jsonl', {'type': 'addressed', 'of': note['id'],
                                                'at': stamp, 'text': superseded})
            note.update(addressed_at=stamp, reply=superseded)
    note_id = event.get('note_id')
    delayed = event['status'] in ('delayed', 'reply-delayed')
    if not note_id or note_id in notes or (not delayed and not seen):
        return
    if delayed:
        phase = ('reply delayed (the message was already handed to its session)' if event['status'] == 'reply-delayed'
                 else 'delivery delayed; message remains queued')
        # the reason is the recipient's hold; unnamed, a sender read another project's Throttle as its own and capped
        # its helpers for hours (a business project's dev report, Dec 16)
        text = f"{phase}: {message['to']} waits, not your project: {event['reason']}"
    else:
        phase = (event['reason'] or
                 ('the previously reported block is no longer observed; the message was already handed to its session'
                  if history[-2]['status'] == 'reply-delayed' else 'handed to the recipient session'))
        text = phase + ('.' if message['answer'] else '. This confirms no read or answer.')
    # low: read on the sender's next turn, waking no one and taking no turn of its own (the Dec 9 cleaning reading: 75
    # in four weeks, every one sampled neutral; the person's yes, gate g0510370f)
    note = {'type': 'note', 'id': note_id, 'at': event['at'], 'author': 'colony',
            'anchor': None, 'kind': 'mail-delivery', 'quiet': True, 'low': True,
            'text': f"Mail {message['id']} to {message['to']}: {text}"}
    board.append(source, 'notes.jsonl', note)
    notes[note_id] = dict(note, reply=None, addressed_at=None, delivered_at=None)


def delivered(root, ms):
    report(root, ms, 'handed')


def render(ms, heading):
    if not ms:
        return ""
    lines = [heading]
    for m in ms:
        kind = "asks" if m["ask"] else "writes"
        kind += " (Dev idea)" if m.get("idea") else " (dev report)" if m.get("dev") else " (low priority)" if m.get("quiet") else ""
        lines.append(f"- [{m['id']}] {shown(m['from'])} {kind}: {m['text']}")
    if any(m["ask"] for m in ms):
        lines.append('Answer a question with: colony reply ID "your answer"')
    return "\n".join(lines)


def reply(msg_id, text):
    here, _ = sender()
    roots = [here] if here else list(names())
    for root in roots:
        original = next((m for m in messages(root) if m["id"] == msg_id), None)
        if original:
            idea = original.get("idea", False)
            if idea and (original["to"] != address(root) or not text.strip()):
                raise ValueError("Answer the idea from the receiving project with a decision and reason.")
            return send(original["from"], text, ask=False, re=msg_id, next_turn=idea)
    raise KeyError(msg_id)


def instruction(dest, text):
    """What the board types into the sending project's console when the person asks it to write to another
    project: the person's intent; the agent writes the message with its own context."""
    return (f"[colony] The person asks you to message the {dest} project in the colony. What it should be about: {text} — "
            f"Write it so their agent can act on it without our context. If you need an answer, "
            f"`colony send {dest} --ask \"...\"`; otherwise `colony send {dest} \"...\"`. "
            f"Then tell the person the returned queue or delivery status and any known reason.")


def read_text(value):
    return sys.stdin.read() if value == "-" else value


# Mail at the right moment (R237, the person's idea and yes, Dec 7). A busy agent that waits on its mail (waiting.py)
# is handed new mail at once; one that works gets it when its turn ends. To an agent between turns, plain mail (not
# urgent, not a question, not the answer to one of its questions) is read first by a small model, which holds what
# needs nothing until the agent's next turn: senders' own marks miss most questions (Nov 22 - Dec 5: 121 of the 541
# messages that got answers had been marked as asks), so the marks alone can't decide it. When unsure, it goes through.
JUDGED = "mail-judged.jsonl"        # in the recipient's .board: one verdict per message read
JUDGE_PATIENCE = 180                # seconds a message waits on its verdict before it goes through anyway
WAIT_LONGEST = 2 * 3600             # a waiting mark older than this is taken as left behind
JUDGE_BRIEF = """You sort one message between two AI agents, each building its own project for the same person. The
recipient's agent is idle. If this message wakes it, the agent starts a whole working session just for it, which costs
real money. If it is held, the agent reads it at the start of its next session anyway (usually within hours), so
nothing in it is lost.

WAKE if the recipient has something to do because of it: answer a question (asked outright or implied), act, check,
decide, fix, or change its current work; or if it answers a question the recipient asked and is waiting on; or if it
is urgent.
HOLD if it only informs, acknowledges, thanks, agrees, confirms or closes a thread, so the recipient has nothing to do
about it before then.
When it truly could go either way, WAKE.

Reply with one line only: WAKE or HOLD, then ' — ' and a short reason.
"""


def waiting_on(root):
    """When this project's agent began waiting on its mail mid-turn (waiting.py's mark), or None."""
    import time
    from . import waiting
    try:
        at = float((Path(root) / ".board" / waiting.WAITING).read_text().strip())
    except (OSError, ValueError):
        return None
    return at if time.time() - at < WAIT_LONGEST else None


def plain(m, every, quiet=False):
    """Mail a small model reads before it starts a turn: not urgent, not a question, not quiet (that waits for the
    next turn or the idle mark) unless it reaches an agent past its mark (quiet), not the answer to a question the
    recipient asked. every: this project's messages by id."""
    if m.get("urgent") or m["ask"] or (m.get("quiet") and not quiet):
        return False
    original = every.get(m.get("re"))
    return not (original and original["ask"])


def verdicts(root):
    """Each message's verdict so far, by id."""
    return {e["of"]: e for e in board.read(root, JUDGED) if e.get("type") == "judged"}


def judge(root, m, original=None, ask=None):
    """Only ambiguous wake decisions need a reader. Any failure lets mail through."""
    from . import consult, pool
    wake, why, model, cost, error, family = True, "", "", None, None, None
    try:
        pick = pool.mail_reader(root)
        if not pick:
            raise LookupError("No eligible mail reader")
        family, model = pick["program"], pick["model"]
        text = m["text"] if len(m["text"]) <= 8000 else m["text"][:8000] + " […]"
        brief = JUDGE_BRIEF
        if original:
            earlier = original["text"] if len(original["text"]) <= 3000 else original["text"][:3000] + " […]"
            brief += f"\nEarlier message FROM the recipient (context only):\n{earlier}\n"
        brief += f"\nNew message to classify, from {shown(m['from'])} to {m['to']}:\n{text}\n"
        from . import tokens
        source = m.get("source_root")
        with tokens.for_project(source if source and Path(source) in names() else root):
            said = (ask or consult.ask)(family, brief, model, pick.get("effort") or "low", root, tools=False)
        cost, error = said.get("cost"), said.get("error")
        line = " ".join((said.get("text") or "").strip().splitlines()[:1]).strip(" *#\"'")
        if not error and _re.fullmatch(r"HOLD(?:\s+—\s+.+)?", line, _re.IGNORECASE):
            wake = False
        why = line.split("—", 1)[1].strip()[:300] if "—" in line else line[:300]
    except Exception as err:
        error = type(err).__name__
    board.append(root, JUDGED, {"type": "judged", "of": m["id"], "at": board.now(), "wake": wake, "why": why,
                                "program": family, "model": model, "cost": cost, **({"error": error} if error else {}),
                                **({"quiet": True} if m.get("quiet") else {})})
    return wake
