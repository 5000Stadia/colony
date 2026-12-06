"""The person's message on the top model (R169, part 7): as it is typed into a project's idle console, the console
goes onto the model with a small week of its own (Fable, inside Claude's) for that session only, while that week has
room. By the setting conversation_model, only a message the person marked for it goes there ("marked", the
default, R213: the Chat box's Strongest, now), or every message of theirs does ("turn"); either way it stays for one
turn: once the turn that answers them has ended, the watcher puts it back on its usual model, though helpers or
background commands still run out of sight, so the turns nothing of theirs began (a task's notice, colony's nudges,
mail) run on the usual model.
Or ("quiet") it stays while they talk: the watcher also puts an idle console onto it soon after their message, and
takes it back once they have been quiet QUIET with nothing at work out of sight, or the room is gone. The roles at the
top of the scale (consultants, the step-up helper) keep first claim on that week: conversations give it up first.

Nothing in selection or the launch command changes: the switch is the program's own session-only model choice, made
on a console at rest under its typing lock (PROVIDER: Provider.session_model; only Claude Code has one), and a console
that restarts is back on its launch model.
"""
import fcntl
import json
import time
from contextlib import contextmanager, nullcontext
from pathlib import Path

from . import board, console, providers

QUIET = 20 * 60          # "quiet": a conversation is open from the person's message until this long after their last
ONTO = QUIET // 2        # "quiet": the watcher puts an idle console onto it only this soon after their message: a
                         # console busy longer was answering them all along, and their next message switches it as it
                         # goes in. In "turn" only a delivery puts a console onto it
SETTLE = 20              # "turn": seconds after the person's message is handed over (or the console put on the scarce
                         # model, if later) before a console at rest counts as done answering: a message pasted a
                         # moment ago has begun its turn by then
SIZE = 636.0             # dollars at API prices one Fable week held (Nov 13-16, at the listed cache prices: R203;
                         # 1,055 at the old ones), until a run-out measures it again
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


def mode():
    """Which of the person's messages have the top model, and for how long: "marked" (only one they marked, for the
    turn that answers it), "turn" (every one, for the turn that answers it) or "quiet" (every one, while they talk);
    the board's setting conversation_model, "marked" where it is unset."""
    try:
        have = board.registry()["settings"].get("conversation_model")
    except Exception:
        have = None
    return have if have in ("turn", "quiet") else "marked"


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
    spent = tokens.dollars(KEY, pool.began(KEY, now)[0], now, model=model)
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


def at_rest(root, name):
    """Its box on screen and empty: no turn, no choice, nothing typed. Work may still run out of sight."""
    return providers.of(root).classify(console.screen(name)) == "idle" and console.draft(name) == ""


def idle(root, name):
    """At rest, with nothing at work out of sight either."""
    from . import work
    return at_rest(root, name) and not work.of(root, name=name).with_console


def answered(root, name, now=None):
    """The turn that answers the person over: at rest, and SETTLE past the later of their last message handed to it
    and its switch onto the scarce model (both read again each time: one handed over since `now` was taken counts as
    just now, and a slow picker doesn't use the time up before the paste)."""
    now = time.time() if now is None else now
    put = (_load().get("consoles", {}).get(console.session_name(root)) or {}).get("at")
    return now - max(said(root) or 0, put or 0) >= SETTLE and at_rest(root, name)


def switch(root, name, model, now=None, ready=idle, locked=False):
    """Put a console on `model` for its session (None: back on its usual model). True once it is. Under the typing
    lock (`locked`: the caller holds it already) `ready` is checked again and the record kept before the lock is let go,
    so a delivery waiting on it decides on the true state. Only a picker that was tried and failed waits RETRY: a lock
    in use or a console no longer ready is tried again on the next pass."""
    now = time.time() if now is None else now
    p = providers.of(root)
    target = model or usual(root)
    label = dict(providers.available(p)).get(target) or (p.model_name(target) if target else None)
    if not label:
        return False
    with (nullcontext(True) if locked else console._typing(name, wait=0)) as mine:
        if not mine or not ready(root, name):
            return False
        if not p.session_model(name, label):
            _failed[name] = now
            return False
        _failed.pop(name, None)
        with _changing() as have:
            if model:
                have.setdefault("consoles", {})[name] = {"model": model, "at": time.time()}
            else:
                have.setdefault("consoles", {}).pop(name, None)
    return True


def _forget(name):
    """A console back on its usual model: no record of a switch."""
    with _changing() as have:
        have.setdefault("consoles", {}).pop(name, None)


def delivering(name, now=None, marked=False):
    """The person's own message about to be typed into a console (console.paste_into, under its typing lock, the box
    cleared): it opens their conversation (in "turn", the turn that answers it), and a Claude console at rest goes
    onto the scarce model first, while its week has room; in "quiet", only one idle (nothing at work out of sight
    either); in "marked", only for a message they `marked` for it, and one not marked, to a console colony put on it
    for an earlier one and now at rest, takes it back to its usual model first, so it is answered there. A switch that
    fails stops nothing: the message goes either way. True where it switched onto the scarce model."""
    now = time.time() if now is None else now
    root = console._input_root(name)
    if root is None:
        return False
    root = Path(root)
    # "marked", a message not marked: back first only where the turn that answered the last one is over, as the
    # watcher would put it back (read before this message counts as said: a turn still beginning is left alone)
    back = mode() == "marked" and not marked and current(name) and answered(root, name, now)
    with _changing() as have:
        have.setdefault("said", {})[name] = now
    if console.held(name) or now - _failed.get(name, 0) < RETRY or not _claude(root, name):
        return False
    if mode() == "marked" and not marked:
        if back:
            switch(root, name, None, now, ready=at_rest, locked=True)
        return False
    model = want(root, now, delivering=True)
    ready = idle if mode() == "quiet" else at_rest
    if not model or (current(name) or usual(root)) == model or not ready(root, name):
        return False                                  # already on it: by a switch, or started on it (turbo's pick)
    return switch(root, name, model, now, ready=ready, locked=True)


def tick(now=None):
    """The watcher's pass: one Claude console whose session runs on another model than it should is switched. In
    "turn" and "marked", one colony put on the scarce model goes back to its usual one once the turn that answers the
    person has ended (answered). In "quiet", an idle one goes onto the scarce model while its conversation is open
    with room, and back once quiet or the room is gone. One a pass; a paused project's console and a Codex one are never touched."""
    now = time.time() if now is None else now
    turn = mode() != "quiet"                          # "marked" goes back as "turn" does
    roomy = None                                      # the week's room, read once a pass, only when needed
    for root in board.projects():
        name = console.session_name(root)
        on = current(name)
        open_ = not turn and talking(root, now)       # "turn": never onto it here, and back whatever the room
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
        ready = (lambda r, n: answered(r, n, now)) if turn else idle
        if not ready(root, name):
            continue
        switch(root, name, model, now, ready=ready)
        return
