"""The person's conversation on the top model (R169, part 7): while they are talking with a project's agent, its
console runs on the model with a small week of its own (Fable, inside Claude's) for that session only; once they go
quiet, or that week has no room left for it, the console goes back to its usual model. The roles at the top of the
scale (consultants, the step-up helper) keep first claim on that week: conversations give it up first.

Nothing in selection or the launch command changes: the switch is the program's own session-only model choice, made
on an idle console (PROVIDER: Provider.session_model; only Claude Code has one), and a console that restarts is back
on its launch model.
"""
import fcntl
import json
import time
from contextlib import contextmanager
from pathlib import Path

from . import board, console, providers

QUIET = 20 * 60          # a conversation is open from the person's message until this long after their last one
ONTO = QUIET // 2        # the watcher puts an idle console onto it only this soon after their message: a console busy
                         # longer was answering them all along, and their next message switches it as it goes in
SIZE = 1070.0            # dollars at API prices one Fable week held (Nov 13-16), until a run-out measures it again
TOP_SHARE = 0.36         # the share of that week consultants and the step-up helper took: kept for them, pro rata
LINE = 0.95              # conversations stop short of the whole week: colony's own count lags the program's
RETRY = 300              # seconds before a console whose switch failed is tried again: no picker opened every pass
KEY = "claude"           # PROVIDER: the program whose models have weeks of their own inside its week

_failed = {}             # console: when its last switch failed


def _path():
    return board.home() / "conversing.json"


def _load():
    try:
        return json.loads(_path().read_text())
    except (OSError, ValueError):
        return {}


@contextmanager
def _changing():
    """The state, changed under a lock and written whole: the board's threads and the watcher both write it."""
    path = _path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        have = _load()
        yield have
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(have))
        tmp.replace(path)


def _last_message(root):
    """When the person last wrote to the project (its Messages, `.board/messages.jsonl`): read from the end."""
    path = Path(root) / ".board" / "messages.jsonl"
    try:
        with path.open("rb") as fh:
            fh.seek(0, 2)
            fh.seek(max(0, fh.tell() - 65536))
            tail = fh.read().decode(errors="replace").splitlines()
    except OSError:
        return None
    for line in reversed(tail):
        try:
            row = json.loads(line)
            if row.get("type") == "message" and row.get("at"):
                return board.epoch(row["at"])
        except (ValueError, TypeError, AttributeError):
            continue                                  # the first line of the tail may be cut: the next one up counts
    return None


def said(root):
    """When the person last wrote to the project (kept in its Messages after it is typed in, or as colony delivered
    it, which also covers a reply to its question), or None."""
    times = [t for t in (_last_message(root), _load().get("said", {}).get(console.session_name(root))) if t]
    return max(times) if times else None


def talking(root, now=None):
    """Whether the person's conversation with a project is open: their last message less than QUIET ago."""
    now = time.time() if now is None else now
    last = said(root)
    return last is not None and now - last < QUIET


def top(now=None):
    """The scarce model a conversation may have, not spent now; None where there is none."""
    from . import usage
    spent = usage.spent(KEY, now)
    return next((m for m in usage.scarce(KEY) if m not in spent), None)


def room(now=None, model=None):
    """Whether the scarce model's week has room for conversations: what it has spent since the week began, with the
    top roles' share of a week kept for the time still to run, under LINE of what a week of it holds."""
    from . import pool, tokens, usage
    now = time.time() if now is None else now
    model = model or top(now)
    if not model or model in usage.spent(KEY, now):
        return False
    _, resets = pool.week(KEY)
    if not resets or resets <= now:
        return False                                  # no reading of the week: its room can't be told
    size = usage.held(KEY, model, usage.scarce(KEY).get(model, "")) or SIZE
    spent = tokens.dollars(KEY, resets - pool.WEEK, now, model=model)
    left = min(resets - now, pool.WEEK)
    return spent + TOP_SHARE * size * left / pool.WEEK < LINE * size


def want(root, now=None, delivering=False):
    """The scarce model while the project runs on Claude, the person's conversation with it is open and the week
    has room; else None (its usual model)."""
    now = time.time() if now is None else now
    if providers.key(providers.of(root)) != KEY or not (delivering or talking(root, now)):
        return None
    model = top(now)
    return model if model and room(now, model) else None


def usual(root):
    """The model a project's agent starts on: its main model, as chosen."""
    from . import selection
    try:
        return (selection.main(root) or {}).get("model")
    except Exception:
        return None


def current(name):
    """The model colony last put a console on for its session, or None: on its launch model (never switched, or
    restarted since, which starts it on that again)."""
    kept = _load().get("consoles", {}).get(name)
    if not kept:
        return None
    try:
        began = (json.loads(console._started_path().read_text()).get(name) or {}).get("at")
    except (OSError, ValueError):
        began = None
    return None if began and began > kept["at"] else kept["model"]


def _claude(root, name):
    """A running console of a Claude project that runs Claude Code, and is set to: the only kind switched."""
    return (providers.key(providers.of(root)) == KEY and console.running(name)
            and console.running_program(name) == KEY and not console.switching(root, name))


def idle(root, name):
    """At rest with its box on screen and empty: no turn, no choice, nothing typed, nothing at work out of sight."""
    p = providers.of(root)
    from . import work
    return (p.classify(console.screen(name)) == "idle" and console.draft(name) == ""
            and not work.of(root, name=name).with_console)


def switch(root, name, model, now=None):
    """Put a console on `model` for its session (None: back on its usual model). True once it is."""
    now = time.time() if now is None else now
    p = providers.of(root)
    target = model or usual(root)
    label = dict(providers.available(p)).get(target) or (p.model_name(target) if target else None)
    if not label:
        return False
    with console._typing(name, wait=0) as mine:
        done = bool(mine) and idle(root, name) and p.session_model(name, label)
    if not done:
        _failed[name] = now
        return False
    _failed.pop(name, None)
    if not model:
        _forget(name)
        return True
    with _changing() as have:
        have.setdefault("consoles", {})[name] = {"model": model, "at": time.time()}
    return True


def _forget(name):
    """A console back on its usual model: no record of a switch."""
    with _changing() as have:
        have.setdefault("consoles", {}).pop(name, None)


def delivering(name, now=None):
    """The person's own message about to be typed into a console (console.paste_into): it opens their conversation,
    and an idle Claude console goes onto the scarce model first, while its week has room. A switch that fails stops
    nothing: the message goes either way. True where it switched."""
    now = time.time() if now is None else now
    root = console._input_root(name)
    if root is None:
        return False
    root = Path(root)
    with _changing() as have:
        have.setdefault("said", {})[name] = now
    if console.held(name) or now - _failed.get(name, 0) < RETRY or not _claude(root, name):
        return False
    model = want(root, now, delivering=True)
    if not model or (current(name) or usual(root)) == model or not idle(root, name):
        return False                                  # already on it: by a switch, or started on it (turbo's pick)
    return switch(root, name, model, now)


def tick(now=None):
    """The watcher's pass: one idle Claude console whose session runs on another model than it should (the scarce
    one while its conversation is open with room; its usual one once quiet, or the room is gone) is switched. One a
    pass; a paused project's console and a Codex one are never touched."""
    now = time.time() if now is None else now
    roomy = None                                      # the week's room, read once a pass, only when needed
    for root in board.projects():
        name = console.session_name(root)
        on = current(name)
        open_ = talking(root, now)
        if not on and not open_:
            continue                                  # on its usual model, no one talking: the common case, cheaply
        if now - _failed.get(name, 0) < RETRY or console.held(name) or not _claude(root, name):
            continue
        if open_ and roomy is None:
            model = top(now)
            roomy = model if model and room(now, model) else False
        model = (roomy or None) if open_ else None
        if (model or usual(root)) == (on or usual(root)):
            if on and not model:
                _forget(name)                         # its usual model is the scarce one now (turbo's): no switch
            continue
        if model and now - (said(root) or now) > ONTO:
            continue                                  # late in the window: its own work next, not the conversation
        if not idle(root, name):
            continue
        switch(root, name, model, now)
        return
