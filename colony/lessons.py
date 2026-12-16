"""Evidence-based lessons agents adopt, kept together for the person to retire.

Command lessons show when an agent takes the action. Project correction lessons show at session start and on the
first turn after adoption, where the agent can apply their pattern with judgment.
"""
import fcntl
import json
import secrets
from contextlib import contextmanager
from pathlib import Path

from . import board

ACTIONS = ("gate", "show", "ready", "connect", "consult", "vision", "send", "reply", "pin", "research", "needs-you",
           "progress", "nest", "noted")
MOST = 3
LONGEST = 240


def path():
    return board.home() / "lessons.json"


def load():
    try:
        return json.loads(path().read_text())
    except (OSError, ValueError):
        return []


def _save(rows):
    board.save_json(path(), rows, indent=1)


@contextmanager
def edit():
    """Serialize the command, board, hooks and weekly reader across processes."""
    file = path()
    file.parent.mkdir(parents=True, exist_ok=True)
    with file.with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        rows = load()
        before = json.dumps(rows)
        yield rows
        if json.dumps(rows) != before:
            _save(rows)


def action_label(row):
    return "Correction pattern" if row["action"] == "correction" else f"colony {row['action']}"


def _scope(project):
    return "colony" if not project else str(Path(project).resolve())


def adopt(action, text, evidence, by, project=None):
    """A lesson an agent adopts from evidence: for one project, or (no project) every one."""
    action, text = action.strip(), " ".join(text.split())
    if action not in ACTIONS:
        raise ValueError(f"A lesson rides on one of colony's actions: {', '.join(ACTIONS)}.")
    if not text or len(text) > LONGEST:
        raise ValueError(f"A lesson is one sentence, at most {LONGEST} characters (this is {len(text)}).")
    if not evidence.strip():
        raise ValueError("Say what happened that taught it (--evidence): it stands on that.")
    row = {"id": "l" + secrets.token_hex(4), "action": action, "text": text, "evidence": evidence.strip(),
           "scope": _scope(project), "by": Path(by).name if by else "colony", "state": "adopted",
           "at": board.now(), "decided": board.now(), "shown": 0}
    with edit() as rows:
        rows.append(row)
    return row


def standing(action, root=None, states=("adopted",)):
    """The lessons for an action in this project: its own, then the colony's."""
    mine = str(Path(root).resolve()) if root else None
    return [r for r in load() if r["action"] == action and r["state"] in states and r["scope"] in ("colony", mine)]


def decide(lid, verdict, words=""):
    """The person's tap: retire (or, for one left from when lessons waited on them, adopt, decline or keep)."""
    moves = {"proposed": {"adopt": "adopted", "decline": "declined"},
             "adopted": {"retire": "retired"}, "suspect": {"keep": "adopted", "retire": "retired"}}
    with edit() as rows:
        row = next(r for r in rows if r["id"] == lid)
        to = moves.get(row["state"], {}).get(verdict)
        if not to:
            raise ValueError(f"{lid} is {row['state']}: it can't be {verdict}ed.")
        row.update(state=to, decided=board.now(), **({"words": words.strip()} if words.strip() else {}))
    return row


def retire(lid, why):
    """An agent retires a lesson when the evidence turns against it."""
    with edit() as rows:
        row = next(r for r in rows if r["id"] == lid)
        if row["state"] not in ("adopted", "suspect"):
            raise ValueError(f"{lid} is {row['state']}, not adopted.")
        if not why.strip():
            raise ValueError("Say what turned against it (--why).")
        row.update(state="retired", why=why.strip(), suspected=board.now(), decided=board.now())
    return row


def _shown(row):
    row["shown"] = row.get("shown", 0) + 1
    row["last_shown"] = board.now()


def remind(action, root):
    """What an agent sees after it runs an action, with each showing counted."""
    if not standing(action, root):
        return ""
    with edit() as rows:
        scope = _scope(root)
        found = [r for r in rows if r["action"] == action and r["state"] == "adopted"
                 and r["scope"] in ("colony", scope)][:MOST]
        if not found:
            return ""
        for row in found:
            _shown(row)
    return (f"Lessons adopted for `colony {action}` (if one shows this was off, correct it now):\n"
            + "".join(f"- {r['text']}\n" for r in found))


def correction_rows(root, rows=None):
    scope = _scope(root)
    return [r for r in (load() if rows is None else rows) if r["action"] == "correction" and r["scope"] == scope]


def session_text(root, session=False):
    from . import lead
    scope, seat = lead.plan_root(root), _scope(root)

    def due(row):
        return row["state"] == "adopted" and (session or seat not in row.get("shown_to", []))

    if not any(map(due, correction_rows(scope))):
        return ""
    with edit() as rows:
        found = [r for r in correction_rows(scope, rows) if due(r)][:MOST]
        if not found:
            return ""
        for row in found:
            if seat not in row.setdefault("shown_to", []):
                row["shown_to"].append(seat)
            _shown(row)
    return ("Patterns from earlier corrections (use your judgment about when they apply):\n"
            + "\n".join(f"- {r['text']}" for r in found))
