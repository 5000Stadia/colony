"""The person's messages a console didn't take when they sent them (R180, the person's idea, 2026-11-20). Each waits
here, in the order sent, shown in their Chat with why it waits, and goes in by itself once its console takes it, one
at a time behind the console's typing lock, so none is lost and none goes ahead of one sent before it. A draft typed
at the console itself and left there, unchanged, while a message waits behind it is sent first with an Enter, as the
person asked; one that runs a command (/, !, #) is theirs to send, and its message waits for them.

A message the person marked for the strongest model (R213) keeps its mark ("top") while it waits, and goes in with it,
carrying what the person left for the agent's next turn as it goes (parked.carried).

Kept in the project's .board/outbox.json (private, never pushed): [{"id", "at", "text", "cc", "words", "why", "top"}]."""
import fcntl
import json
import secrets
import time
from contextlib import contextmanager
from pathlib import Path

LEFT_FOR = 60            # seconds a draft typed at the console stays unchanged, a message waiting behind it, before its Enter


def _path(root):
    return Path(root) / ".board" / "outbox.json"


@contextmanager
def _locked(root, wait=True):
    """The project's outbox held: by every reader that changes it (short), or, without `wait`, by one delivery at a
    time (yields False while another delivers: it carries these too)."""
    path = Path(root) / ".board" / ("outbox.lock" if wait else "outbox.delivering")
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a") as fh:
        try:
            fcntl.flock(fh, fcntl.LOCK_EX if wait else fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            yield False
            return
        try:
            yield True
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


def waiting(root):
    """What waits to go into the project's console, first sent first."""
    try:
        rows = json.loads(_path(root).read_text())
    except (OSError, ValueError):
        return []
    return [r for r in rows if isinstance(r, dict) and isinstance(r.get("text"), str)] if isinstance(rows, list) else []


def _save(root, rows):
    path = _path(root)
    if not rows:
        path.unlink(missing_ok=True)
        return
    tmp = path.with_name(path.name + "." + secrets.token_hex(4))
    tmp.write_text(json.dumps(rows))
    tmp.replace(path)


def _change(root, fn):
    with _locked(root):
        rows = waiting(root)
        out = fn(rows)
        _save(root, rows)
        return out


def put(root, text, why, cc=(), words="", top=False, began=None, mentions="", fwd=None):
    """A message to wait, behind any already waiting (`top`: marked for the strongest model; `began`: when the person
    began writing it, board.answered_line; `fwd`: the reply it forwards, board.forward_from, for its copies). Keep
    mention hints for the copies and the original words for Take back."""
    row = {"id": secrets.token_hex(6), "at": time.time(), "text": text, "why": why,
           "cc": [str(c) for c in cc], "words": words}
    if mentions:
        row["mentions"] = mentions
    if top:
        row["top"] = True
    if began:
        row["began"] = began
    if fwd:
        row["fwd"] = fwd
    _change(root, lambda rows: rows.append(row))
    return row


def take(root, mid):
    """The person taking a waiting message back (into their box): its record, or None where it is not waiting, or is
    going in at this moment."""
    def out(rows):
        row = next((r for r in rows if r["id"] == mid and not r.get("going")), None)
        if row:
            rows.remove(row)
        return row
    return _change(root, out)


def _mark(root, mid, **fields):
    def out(rows):
        for r in rows:
            if r["id"] == mid:
                r.update(fields)
                for k in [k for k, v in fields.items() if v is None]:
                    r.pop(k, None)
    _change(root, out)


def why_waiting(root, name):
    """Why the console doesn't take a message now, as the person reads it under the message."""
    from . import console
    if not console.live(root):
        return "its agent isn't running. It goes in once it is."
    if console.asking(name):
        return "its console is asking you something. Answer that, and this goes in."
    left = console.draft(name)
    if left is None:
        return "its console isn't showing its box yet."
    if left.strip() and not console.typed_by_colony(name, left):
        if left.lstrip()[:1] in "/!#":
            return "a command is typed in its console, unsent. Send or clear it there, and this goes in."
        return "something is typed in its console. Left as it is for a minute, it is sent first, then this."
    return "its console didn't take it yet. Trying again."


def deliver(root):
    """Each waiting message into the project's console in turn, while it takes them; it stops at the first it doesn't
    take, which then says why. The ones that went in, in order."""
    from . import board, console, parked, usage
    gone = []
    with _locked(root, wait=False) as mine:
        if not mine:
            return gone
        name = console.session_name(root)
        while True:
            rows = waiting(root)
            if not rows:
                return gone
            head = rows[0]
            if why := usage.turn_hold(root, person=True):
                if head["why"] != why or head.get("going"):
                    _mark(root, head["id"], why=why, going=None, seen=None)
                return gone
            from . import hibernate
            if not console.live(root) and not hibernate.asleep(root):   # asleep, the typing wakes it; stopped, it waits
                _mark(root, head["id"], why=why_waiting(root, name))
                return gone
            _mark(root, head["id"], going=True)
            top = bool(head.get("top"))
            text, ids = parked.carried(root, head["text"]) if top else (head["text"], [])
            try:
                sent = console.paste_into(name, text, answer=False, wait=0, top=top)
            except Exception:
                sent = False
            if not sent:
                why = why_waiting(root, name)
                _mark(root, head["id"], going=None, why=why)
                _left_there(root, name, head)
                return gone
            _change(root, lambda rows: rows.remove(next(r for r in rows if r["id"] == head["id"])))
            if ids:
                parked.taken(root, ids, "message")
            words = head.get("words", "") + head.get("mentions", "")
            board.sent_on(root, text, [Path(c) for c in head.get("cc", [])], words, head.get("began"), fwd=head.get("fwd"))
            gone.append(head)


def _left_there(root, name, head):
    """A draft typed at the console itself, in the way of what waits: once it has stayed the same for LEFT_FOR seconds
    since a message began waiting behind it, it is sent with an Enter (the person, 2026-11-20). A command is never."""
    from . import console
    left = console.draft(name)
    if not left or not left.strip() or left.lstrip()[:1] in "/!#" or console.asking(name) or console.typed_by_colony(name, left):
        _mark(root, head["id"], seen=None)          # colony's own typing left there is cleared or sent by the next try
        return
    now, mark = time.time(), console._input_normal(left)
    seen = head.get("seen") or {}
    if seen.get("draft") != mark:
        _mark(root, head["id"], seen={"draft": mark, "since": now})
        return
    if now - seen.get("since", now) >= LEFT_FOR and console.send_left(name, mark):
        _mark(root, head["id"], seen=None)


def tick():
    """The monitor's look, every few seconds: each project with messages waiting has them tried again."""
    from . import board
    for root in board.projects():
        if _path(root).exists():
            try:
                deliver(root)
            except Exception:
                pass
