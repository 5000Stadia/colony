"""Messages the person left for the agent's next turn (R213, R214): one sent With its next turn is kept here, not sent.
It takes no turn of its own and wakes no one, a sleeping console included: it is handed in at the agent's next turn of
any kind (colony's continuation, a note, mail, a wake, the person's own message), with that turn's prompt (the notes
hook, cli.py). Until then it shows in their Chat as waiting, and they can send it at once or remove it; once handed
in, Chat shows it where it went in. A reply to a question the agent asked (re: the question) waits the same way.

Kept in the project's .board/parked.jsonl: a line as each is left, and a line as each leaves.
"""
import secrets
import time

from . import board

FILE = "parked.jsonl"


def add(root, text, now=None, re="", *, words=""):
    """Leave the person's message for the next turn, as it would have been sent; its id.
    re: the question it answers. words: the draft to restore if a Send now that queues is taken back."""
    pid = "k" + secrets.token_hex(4)
    board.append(root, FILE, {"type": "parked", "id": pid, "at": time.time() if now is None else now, "text": text,
                              **({"re": re} if re else {}), **({"words": words} if words else {})})
    return pid


def _all(root):
    """Every message left, oldest first, each with how and when it left: {id, at, text, re, by, taken}."""
    out = {}
    for e in board.read(root, FILE):
        if e.get("type") == "parked":
            out[e["id"]] = {"id": e["id"], "at": e.get("at"), "text": e.get("text") or "", "re": e.get("re") or "",
                            "by": None, "taken": None}
            if e.get("words"):
                out[e["id"]]["words"] = e["words"]
        elif e.get("type") == "taken" and e.get("of") in out and not out[e["of"]]["by"]:
            out[e["of"]].update(by=e.get("by"), taken=e.get("at"))
    return sorted(out.values(), key=lambda m: m["at"] or 0)


def waiting(root):
    """The messages still waiting, oldest first: id, at, text, re and optional original words."""
    return [{k: v for k, v in m.items() if k not in ("by", "taken")} for m in _all(root) if not m["by"]]


def handed(root):
    """The ones handed in at a turn, oldest first, with when (taken): for Chat, to show where each went in."""
    return [m for m in _all(root) if m["by"] == "turn"]


def taken(root, ids, by, now=None):
    """Mark messages as no longer waiting. by: how they left: "turn" (handed in with the agent's next turn), "message"
    (carried in a Strongest, now paste), "now" (the person sent it at once), or "removed" (the person took it back).
    The ones that were waiting, as waiting() gave them."""
    mine = [m for m in waiting(root) if m["id"] in set(ids)]
    for m in mine:
        board.append(root, FILE, {"type": "taken", "of": m["id"], "by": by, "at": time.time() if now is None else now})
    return mine


def when(at):
    """When a message was left, in local time, as the person and the agent read it: "14:05 on Nov 30"."""
    t = time.localtime(at or 0)
    return f"{time.strftime('%H:%M', t)} on {time.strftime('%b', t)} {t.tm_mday}"


def said(m):
    """One left message as the agent reads it: a reply names the question it answers."""
    return (f"(Their reply to your question: \"{m['re']}\")\n" if m.get("re") else "") + m["text"]


HEADING = ("The person left these for your next turn (low priority: they took no turn of their own), oldest first. "
           "Each is their own words:")


def render(held):
    """The messages handed to a turn, for its context: '' where none."""
    if not held:
        return ""
    return "\n\n".join([HEADING] + [f"(Written at {when(m['at'])}:)\n{said(m)}" for m in held])


def prefix(m):
    return f"(Left earlier, at {when(m['at'])}, for your next turn:)\n{said(m)}"


def carried(root, text):
    """The person's message on the strongest model with what waits for the next turn, as one text for one turn: each
    left one first, oldest first, under a line saying when it was written, then theirs. (text, the ids): the caller
    marks those taken (by "message") only once the text has gone in."""
    held = waiting(root)
    if not held:
        return text, []
    parts = [prefix(m) for m in held]
    return "\n\n".join(parts + [f"(Sent now:)\n{text}"]), [m["id"] for m in held]
