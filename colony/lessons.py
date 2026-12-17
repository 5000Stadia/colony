"""Evidence-based lessons agents adopt, kept together for the person to retire.

Command lessons show when an agent takes the action, once in each context window: what was shown stays in the agent's
context until the next compaction, and repeats only clutter it. Project correction lessons show at session start and
on the first turn after adoption, where the agent can apply their pattern with judgment.
"""
import fcntl
import json
import os
import secrets
import time
from contextlib import contextmanager
from pathlib import Path

from . import board

ACTIONS = ("gate", "show", "ready", "connect", "consult", "vision", "send", "reply", "pin", "research", "needs-you",
           "progress", "nest", "noted")
MOST = 3
LONGEST = 240
HELPER_KEPT = 24 * 3600   # how long a helper's window is kept untouched before the agent's next one drops it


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


def _window_file(root):
    return Path(root) / ".board" / "lessons-window.json"


def _windows(file):
    try:
        value = json.loads(file.read_text())
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _reader():
    """Whose context window a command runs in: a helper colony handed the work to (hand.py names its job in
    COLONY_HAND), else the project's agent. A helper the agent starts inside its own program shares its environment,
    so it reads as the agent."""
    hand = os.environ.get("COLONY_HAND")
    return f"helper {hand}" if hand else "agent"


def new_window(root, resumed=False):
    """A new context window (the session hook: a session's start, a /clear, after each compaction): each command's
    lessons show once more. A resume brings the conversation back whole, so its window carries on (Dec 16: a console
    restart showed the session's text a second time in a window that still held it); it starts one only where none is
    marked. Other readers' windows carry on; a helper's untouched for a day is dropped."""
    file = _window_file(root)
    if not file.parent.is_dir():
        return
    cut = time.time() - HELPER_KEPT
    with edit():                                    # the lessons' lock: remind() reads and writes this file under it
        windows = {k: w for k, w in _windows(file).items()
                   if isinstance(w, dict) and (k == "agent" or w.get("at", 0) > cut)}
        if resumed and isinstance(windows.get(_reader()), dict):
            return
        windows[_reader()] = {"at": time.time(), "shown": []}
        board.save_json(file, windows, indent=1)


def seen_in_window(root, kind, keys):
    """Of the keys of something colony hands an agent (open decisions' ids, the session text's digest), those already
    shown in the reader's current context window; the rest are marked shown now. Where no window is marked, none."""
    file = _window_file(root) if root else None
    if not keys or not file or not file.parent.is_dir():
        return set()
    with edit():
        windows = _windows(file)
        window = windows.get(_reader())
        if not isinstance(window, dict):
            return set()
        before = window.get(kind) if isinstance(window.get(kind), list) else []
        fresh = [k for k in keys if k not in before]
        if fresh:
            window[kind] = before + fresh
            board.save_json(file, windows, indent=1)
        return set(keys) - set(fresh)


def _unseen(root, found):
    """Of an action's lessons, those not yet shown in the reader's current context window, marked shown there now.
    Where no window is marked (an older project, no session hook yet) every one, every time, as before. A helper's
    window is its job's, from its first command."""
    file = _window_file(root) if root else None
    if not file or not file.parent.is_dir():
        return found
    windows, reader = _windows(file), _reader()
    window = windows.get(reader)
    if not isinstance(window, dict):
        if reader == "agent":
            return found
        window = windows[reader] = {"shown": []}
    shown = window.get("shown") if isinstance(window.get("shown"), list) else []
    fresh = [r for r in found if r["id"] not in shown]
    if fresh:
        window.update(shown=shown + [r["id"] for r in fresh], at=time.time())
        board.save_json(file, windows, indent=1)
    return fresh


def remind(action, root):
    """What an agent sees after it runs an action: its lessons the first time in a context window, and one adopted
    since on the next run, each showing counted."""
    if not standing(action, root):
        return ""
    with edit() as rows:
        scope = _scope(root)
        found = _unseen(root, [r for r in rows if r["action"] == action and r["state"] == "adopted"
                               and r["scope"] in ("colony", scope)][:MOST])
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
