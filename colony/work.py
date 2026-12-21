"""What runs for a project now, in one place (R195). Every notice and step that depends on whether a project is busy
asks here, so a kind of work none of them knew of is added once. Over Nov 23-24 five worked it out each its own way,
mostly from the screen, and each missed a kind: a helper handed to another program, a helper's row under the box, a
pause kept by the project's path.

What runs for it, in parts, each read once and only when asked:
- turn: its console mid-turn, as its screen shows it
- behind: what runs inside its console's program and ends with it: helpers on its screen, commands it put in the
  background, a turn its program runs apart from the screen (PROVIDER: busy(), at_rest(), commands())
- handed: helpers colony handed to another program for it (hand.py); run apart, they outlive its console, not the
  machine
- pooled: runs in the shared core pool, including those that outlive the shell that started them
- items: the lead's items another seat still has in flight for it (handover.in_flight)
And the questions they answer, each a few words, or "":
- busy: anything at work for it now (turn, behind, handed, pooled): the board shows it at work, and the
  machine's restart, a close or a sleep waits for it
- with_console: what a restart of its console would cut off (turn, behind): reloads and moves wait for it
Apart from what runs, held(root): why colony starts nothing of its own there now (the person's pause, a usage limit's).
"""
import re
import time
from concurrent.futures import ThreadPoolExecutor
from functools import cached_property
from pathlib import Path
from threading import Lock

from . import board, console, cores


def held(root):
    """Why colony starts nothing of its own in the project now, or "": the person paused it, or colony did at a usage
    limit (kept by the project's path: looked up by its program's name, one held at its week limit was told it could
    carry on, Nov 24)."""
    from . import throttle, usage
    if board.paused(root):
        return "paused by the person"
    if usage.paused().get(str(Path(root))):
        return "paused at a usage limit"
    return throttle.reason(root)


def _count(n, what):
    return f"{n} {what}{'s' if n != 1 else ''}"


def handed_words(jobs):
    """Helpers handed to another program, in a few words ("1 helper on Codex"), or ""."""
    where = sorted({j["program"] for j in jobs})
    return f"{_count(len(jobs), 'helper')} on {' and '.join(where)}" if jobs else ""


def on_screen(snap):
    """What its screen shows running under the box, in a few words ("1 helper, 2 shells running"), or "": its helpers'
    rows and its footer's counts. PROVIDER: the footer's words (chat.running)."""
    from . import chat
    lines = (snap.get("lines") or []) + [(snap.get("activity") or {}).get("foot") or ""]
    return chat.running(lines, chat.helpers(snap))


STATUS_BACKGROUND_SECONDS = 5.0
_status_lock = Lock()
_status_reads = {}
_status_checks = ThreadPoolExecutor(max_workers=2, thread_name_prefix="colony-background-status")


def _check_background(root, snap):
    word = of(root, snap=snap).behind
    return time.monotonic(), word


def _background_status(root, snap):
    """Sample hidden work for the board outside the request, with one in-flight check per project."""
    from . import providers
    provider = providers.of(root)
    if provider.screen_reports_background:
        return ""
    key = (str(board.home()), str(Path(root).resolve()), providers.key(provider))
    now = time.monotonic()
    with _status_lock:
        checked, word, pending = _status_reads.get(key, (float("-inf"), "", None))
        if pending is not None and pending.done():
            try:
                checked, word = pending.result()
            except Exception:
                checked, word = now, ""
            pending = None
        if pending is None and now - checked >= STATUS_BACKGROUND_SECONDS:
            pending = _status_checks.submit(_check_background, root, snap)
        _status_reads[key] = checked, word, pending
    return word


def pooled(root):
    n = cores.running(root)
    return f"{_count(n, 'background command')} running" if n else ""


def shown(snap, root=None):
    """What runs behind a console as its screen and colony's records show it, in a few words ("2 helpers, 1 shell,
    1 helper on Codex running"), or "". For the board's label and dots, also sample work hidden by the program's
    screen when given the project, without holding the poll on a process or an app host."""
    said = on_screen(snap)
    parts = [said[:-len(" running")] if said else "", handed_words(snap.get("handed") or [])]
    if any(parts):
        return ", ".join(p for p in parts if p) + " running"
    return (pooled(root) or _background_status(root, snap)) if root is not None else ""


class Work:
    """What runs for one project now. Each part is read the first time it is asked for, cheapest first, so a question
    answered by the screen looks no further."""

    def __init__(self, root, snap=None, name=None, now=None):
        self.root, self.name, self.now = Path(root), name or console.session_name(root), now
        if snap is not None:
            self.__dict__["snap"] = snap

    @cached_property
    def live(self):
        return console.running(self.name)

    @cached_property
    def snap(self):
        return console.snapshot(self.root, lines=4, name=self.name)

    @property
    def turn(self):
        """Its console mid-turn, as its screen shows it: "mid-turn", or ""."""
        return "mid-turn" if self.snap.get("state") == "working" else ""

    @cached_property
    def behind(self):
        """What runs inside its console's program and ends with it, in a few words, or "": what its screen shows
        under the box, then what its program says it runs apart from the screen, then its background commands.
        What can't be read counts as running."""
        from . import lingering
        if not self.live:
            try:                                       # a program whose turns run in a host of their own (Codex)
                if not board.at_rest(self.root):
                    return "its program still runs a turn"
            except Exception:
                return "its program couldn't say whether anything still runs"
            return console.busy(self.root, self.name) or ""
        said = on_screen(self.snap)
        if said:
            return said
        why = console.busy(self.root, self.name)        # PROVIDER: busy(), each program's own reading
        if why:
            return why
        try:
            cmds = lingering.commands(self.root, self.name)
        except Exception:
            return "its background commands couldn't be read"
        return f"{_count(len(cmds), 'background command')} running" if cmds else ""

    @cached_property
    def handed_jobs(self):
        from . import hand
        return hand.running(self.root, self.now)

    @cached_property
    def handed(self):
        """Helpers colony handed to another program for it, in a few words, or ""."""
        from . import providers
        jobs = [dict(j, program=providers.get(j["program"]).label) if j.get("program") in providers.PROVIDERS
                else dict(j, program="another program") for j in self.handed_jobs]
        return handed_words(jobs) + " running" if jobs else ""

    @cached_property
    def items(self):
        """The lead's items another seat still has in flight for it: [id]."""
        from . import handover
        return handover.in_flight(self.root)

    @cached_property
    def screen_helpers(self):
        from . import chat
        return chat.helpers(self.snap) if self.live else []

    @cached_property
    def helper_items(self):
        """In-flight assignments and IDs named by running helpers. Helpers in the lead's own programs have no
        formal claim here, so count mentions in their available briefs and labels."""
        from . import jobs, lingering, providers
        rows = [" ".join(h.get(k) or "" for k in ("name", "what")) for h in self.screen_helpers]
        words = [re.sub(r"\bR\d*…", "", row) for row in rows]      # a cut "R33…" may be R331: not R33
        words.extend(j.get(k) or "" for j in self.handed_jobs for k in ("description", "prompt"))
        unsaid = sum(not h.get("what") or h["what"].endswith("…") for h in self.screen_helpers)
        try:
            given = (providers.of(self.root).assignments(self.root, self.name, lingering.commands(self.root, self.name))
                     if self.live else None)
        except Exception:
            given = []
        words.extend(given or ())
        items = set(self.items) | {f"R{n}" for text in words for n in jobs.ITEM.findall(text.replace("_", " "))}
        if given is not None and unsaid > len(given):
            # a helper whose work can't be told: any item under way may be its own; one not begun is still free
            items |= {i for i, item in board.items(board.roadmap(self.root)).items() if item["state"] == "doing"}
        return items

    @property
    def clear_at_prompt(self):
        """Check for background work at a prompt hook, when the host may already report this turn."""
        from . import lingering, providers
        if self.handed or self.items or self.pooled:
            return False
        if providers.of(self.root).screen_reports_background:
            return not self.behind
        return not (on_screen(self.snap) or lingering.commands(self.root, self.name))

    @property
    def idle_except_host(self):
        """For a checkpoint wake only. The caller must verify the host's turns and goals separately."""
        from . import lingering
        return (self.live and self.snap.get("state") == "idle" and not self.handed and not self.items
                and not self.pooled and not on_screen(self.snap) and not console.switching(self.root, self.name)
                and not lingering.commands(self.root, self.name))

    @cached_property
    def pooled(self):
        return pooled(self.root)

    @property
    def only_background(self):
        """The lead's turn is over and only helpers or commands are known to run."""
        if self.turn and not self.snap.get("resting"):
            return False
        behind = self.behind
        if not behind:
            return bool(self.handed_jobs or self.pooled)
        # The background reports count helpers or commands as running or still at work. A hidden turn or an
        # unreadable state also counts as busy, with a different report.
        return self.live and behind.endswith((" running", " still at work"))

    def _first(self, *parts):
        return next((w for w in (getattr(self, p) for p in parts) if w), "")

    @property
    def busy(self):
        """Anything at work for it now, in a few words, or "": its turn, what runs behind it, its handed helpers."""
        return self._first("turn", "handed", "behind", "pooled")

    @property
    def with_console(self):
        """What a restart of its console would cut off, or "": its turn and what runs inside its program."""
        return self._first("turn", "behind")


def of(root, snap=None, name=None, now=None):
    return Work(root, snap, name, now)


def apart():
    """The processes that run for projects' work apart from any console, and all they started: what each program keeps
    running on purpose (PROVIDER: keeps()), and handed helpers' runs while their jobs are open (named left behind by
    an ended console, one was two hours into its checks, Nov 24). Never named as leftovers."""
    from . import hand, providers
    kept = set()
    for prog in providers.PROVIDERS.values():
        try:
            for pid in prog.keeps():
                kept.update(console._descendants(pid))
        except Exception:
            continue
    for pid in hand.runners():
        kept.update(console._descendants(pid))
    return kept
