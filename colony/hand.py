"""A helper handed to another program (R169): where pool.choose finds another program does a tier's work better for
what it costs of its week, the agent's own start of the helper (by the tier's name) is caught before it runs, and the
same brief, word for word, runs on that program in the same folder. The agent is told at once, as it would be of a
background helper, and the report comes to it as a note when the run ends. Each program's start is read through its
provider (helper_start); where it hands colony no readable brief (R202), the start is refused with the one command
that runs it there, `colony hand --start TIER`, the brief on stdin.

A project's own helper definitions (any name but colony's tiers) are its choice, and run as they are. A start that
asked for a worktree of its own gets one here too (R183): beside colony's records, on a branch named for the job.
"""
import json
import os
import secrets
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

from . import board, connections, providers

LONGEST = 8 * 3600                  # a run that has not ended by then is stopped, and asked for its report
# At four hours a run is checked in on, not stopped: its agent hears how it is going, and can stop it. Four was the
# stop until Dec 9, when the person asked whether it held good work back: of 322 handed runs, the 6 stopped there had
# all built and committed their work, and at least 3 lost their last wide test run to the cut (on a machine at 90-100%
# use, Bookflow's suites queue for one slot); a run that only waits is caught sooner by the clock refusal (waiting.py)
CHECK_IN = 4 * 3600
# A run that changes no file and commits nothing for QUIET, not counting time inside a command it runs (a test, a wait
# for a test slot), is checked in on then too, once: the person, Dec 9, on a project's proposal, set the window at 20
# to 30 minutes, and left out a count of repeated commands (much work reruns the same ones). A step-up writes nothing
# until its report, so it isn't watched; a review or research run may be told falsely, which costs its agent one look.
QUIET = 25 * 60
# A program names its conversation within seconds of starting. Dec 27, 2026: Codex waited on the desktop's crashed
# password store at every start, and three told helpers sat for three hours, said to be carrying on.
BEGINS = 10 * 60
QUIET_LOOK = 15                     # how often a run's log and processes are looked at for it
SHELLS = {"bash", "sh", "dash", "zsh", "fish"}
WRAP = 15 * 60                      # how long a run stopped at LONGEST has to give it, before it is ended
STEP = 5                            # how often a run looks for the agent's word to stop or carry on with an amendment
SETTLE = 30                         # seconds a paused run has to stop its turn itself before it is ended
TELL_WAIT = 60                      # seconds an amendment waits for the helper's next command to take it (hear), before a
                                    # run that is inside no command is interrupted for it
AMENDED = ("Carry on with your task in this conversation. If the pause cut off a command you still need, run it "
           "again. Your final message is still your report to the agent.")
TOLD = ("From the agent you work for, while you work (colony hand --tell). It amends your brief; what you have running "
        "carries on unless this says otherwise:\n\n")
GO_ON = ("Colony paused you mid-task at your program's usage limit, and the limit has since reset. Carry on with your "
         "task where you stopped: what you did before is kept, but a command that was running when you paused was "
         "cut off, so run it again if you still need it. Your final message is still your report to the agent.")
LINGER = 60                         # a command running this long when its run ends was one the run had waited on
TICK = 1                            # how often the commands a run is inside are looked at for their end
GRACE = 2                           # a command gone this close to its run's end went with it (a report takes longer)
OPENING = 10                        # a process its program starts this soon, under another name, is one it opens with:
                                    # a plugin's server, run through npm and a shell (Dec 16), never a command of the run
CARRY = 2                           # how many times one run is carried on past such an end
OUTLAST = 2 * 3600                  # the longest colony waits for what lives on of it, before it carries the run on
LEFT_RUNNING = ("Your run ended while a command you started was still running: `{command}` ({minutes} min in). "
                "Ending a run can end the commands it started, so its result never reached you. Colony waited for "
                "whatever of it lived on, and carried you on in your conversation. Look whether it finished (its "
                "output, where you sent it); if it didn't, run it again and wait for it in long steps (minutes, not "
                "seconds) until it ends. Then finish your task as your brief asks. If you meant to leave it behind (a "
                "server you no longer needed), say so. Your final message is still your report to the agent, and "
                "replaces the one before: give it in full.")
WRAP_UP = (f"Colony stopped you: your run passed its {LONGEST // 3600}-hour limit. What you did is kept, but a command "
           "that was running was cut off. Start nothing more: give your final report to the agent now, as your task "
           "asks, saying plainly what is done and checked, what was still running or waiting when you were stopped, "
           "and what is left.")
PREAMBLE = ("You are a helper for this project's agent, which handed you the task below. This folder's {doc} holds the "
            "project's instructions: read it first, and keep to them, except what they ask of the project's own agent "
            "(talking to the person, notes, gates, roadmap, `colony` commands that ask or report): those stay the "
            "agent's. " + providers.CHILD_CLEANUP + " Do the task within its brief. Your final message is your "
            "report to the agent.\n\nThe task:\n\n")
BLIND_PREAMBLE = ("Review independently. Use only the brief and the material it explicitly identifies. "
                  "Leave project startup files, shared notes and prior reviews alone. "
                  + providers.CHILD_CLEANUP + " Return your report in your final message.\n\nThe task:\n\n")


def _blind_folder(cwd):
    """A fresh session still loads instructions from parent directories, even with an empty conversation. A program's
    own folder in the home folder (~/.claude) isn't one of them: it is read wherever a session starts."""
    here = Path(cwd).resolve()
    names = {".board"}
    for provider in providers.PROVIDERS.values():
        if provider.instructions:
            names.add(provider.instructions)
        names.update(provider.other_instruction_paths)
    if any((base / name).exists() for base in (here, *here.parents) for name in names
           if base != Path.home() or "/" not in name):
        return "Run --blind from an empty scratch folder outside projects and their startup instructions."


REVIEW_FIRST = "_paired_review_1"
REVIEW_SECOND = "_paired_review_2"


def _review_choice(root, tier, description, usual, now=None):
    if tier != "routine" or not description or not description.endswith(REVIEW_SECOND):
        return usual
    first = description.removesuffix(REVIEW_SECOND) + REVIEW_FIRST
    for row in reversed(board.read(root, "job-starts.jsonl")):
        if (isinstance(row, dict) and row.get("description") == first and row.get("tier") == "routine"
                and row.get("program") in providers.PROVIDERS):
            from . import pool
            return pool.choose_second_review(root, usual, row["program"], now)
    return usual


def tiers(provider):
    """{helper name: tier} for a program's colony tiers."""
    from . import bench
    return {provider.helper_name(t): t for t in bench.TIERS if provider.helper_name(t)}


def caught(provider, root=None):
    """Whether colony catches a program's own start of a helper (the hook below): only then can its builds be placed.
    For a project (root), also whether a start caught there can run on another program at its permissions."""
    if not any(c.split(" --console")[0] == "colony hand --hook" for _, c in provider.tool_hooks.get("PreToolUse", [])):
        return False
    return root is None or provider.hands_out(board.project_settings(root)[0].get("permissions") or "ask")


def folder(root):
    return Path(root) / ".board" / "hands"


def _pair(choice):
    return choice["model"] + (f" at {choice['effort']}" if choice.get("effort") else "")


def told(tier, choice, job, instead=True):
    """What the agent is told of a helper colony started on another program: where, why, and how it reports."""
    where = (f"in a worktree of its own, {job['cwd']} (branch {job['branch']})" if job.get("branch")
             else f"in {job['cwd']}")
    return (f"Colony ran this {tier} helper on {providers.get(choice['program']).label}"
            + (" instead" if instead else "") + f" ({_pair(choice)}; {choice['why']}), {where}, as job {job['id']}. "
            "It is running now, like a background helper: carry on with other work, and its report comes to you as a "
            f"note when it ends (to stop it sooner: colony hand --stop {job['id']}). Don't start the helper again for "
            "this task.")


def elsewhere(tier, choice, given):
    """Why a start whose brief colony can't read is refused, and the one command that runs it where it goes."""
    import shlex
    own = given.get("isolation") == "worktree"
    cmd = (f"colony hand --start {tier}" + (" --worktree" if own else "")
           + (f" --description {shlex.quote(given['description'])}" if given.get("description") else ""))
    return (f"Colony runs this {tier} helper on {providers.get(choice['program']).label} this time ({_pair(choice)}; "
            f"{choice['why']}), but can't read its brief from here, so it didn't start it. Start it there with the "
            f"same brief, word for word, on stdin, in one command:\n\n{cmd} <<'BRIEF'\n<the brief>\nBRIEF\n\n"
            + ("" if own else "Add --worktree if it should work in a worktree of its own. ")
            + "It then runs like a background helper, and its report comes to you as a note. Don't spawn the helper "
            "again for this task.")


def _start_stop(root, key, tier, now=None):
    """A home fallback can precede the project pause. Check the limit at the actual start too."""
    from . import pool, usage
    only = pool.workers_only(root, now)
    if only and key != only:
        return (f"New helpers can use only {providers.get(only).label} during the temporary window. "
                "Wait if no comparable helper is available.")
    stop = usage.builds_stop(key, now)
    if stop:
        return stop
    if pool._limited(root, key) and pool.worker_priority(root, now, tier=tier) != key:
        return f"{providers.get(key).label} is past this project's week limit."


def hook(stdin=None, stdout=None, console=None):
    """The PreToolUse hook on starting a helper: where the tier goes to another program this time, the start is
    refused with what happens instead, and the run begins there; where its brief can't be read, the refusal gives the
    command that runs it there. On error allow the usual start unless the person ruled it out. console: the program whose hook this is
    (else the project's), for one that answers in JSON even where it lets a call through."""
    stdin, stdout = stdin or sys.stdin, stdout or sys.stdout
    try:
        quiet = "{}" if console and providers.get(console).HOOK_NEEDS_JSON else ""
    except Exception:
        quiet = ""
    out, fallback = quiet, quiet
    try:
        payload = json.loads(stdin.read() or "null") or {}
        root = board.root_of(payload.get("cwd") or ".")
        home = providers.get(console) if console else providers.of(root)
        given = home.helper_start(payload) or {}
        tier = tiers(home).get(given.get("name")) or home.GENERIC_HELPERS.get(given.get("name"))
        readable = given.get("prompt") is not None
        if (tier and (given.get("prompt") or not readable) and (root / ".board").is_dir()
                and given.get("isolation") != "remote"):
            from . import pool, worknotes
            only = pool.workers_only(root)
            if only and providers.key(home) != only:
                fallback = json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse",
                    "permissionDecision": "deny", "permissionDecisionReason":
                    f"Could not verify the required {providers.get(only).label} placement. Wait before retrying."}})
            choice = _review_choice(root, tier, given.get("description"), pool.choose(root, tier))
            # The guides' fresh reader for a blind review is the program's all-purpose helper, given only its brief:
            # it is placed as a tier but gets no item's running notes (Dec 16, a project's report: blind readers
            # opened notes headed by the hypothesis under test, and added notes to an exact-output reply).
            notes = (None if given.get("name") in home.GENERIC_HELPERS else
                     worknotes.for_start(root, tier, given.get("description"), given.get("prompt")))
            if notes and readable:
                given = dict(given, prompt=worknotes.brief_with(given["prompt"], notes))
            away = choice["program"] != providers.key(home)
            redirect = away and caught(home, root)
            # Dec 10: when the pool already picked home, short-circuiting left the override for the next helper.
            kept = _explicit_home(root, tier)
            local = not redirect or bool(kept)
            why = _start_stop(root, providers.key(home) if local else choice["program"], tier)
            if local and not why:
                if away and not kept:
                    kept = "this project's permissions prevent a handoff"
                noted(root, payload, tier, given, home, choice, notes=notes and notes[0], kept=kept)
                if notes and readable:
                    # PROVIDER: Claude Code takes the brief with its notes line (updatedInput, no decision of colony's)
                    out = home.helper_brief(payload, given["prompt"]) or quiet
            else:
                if not local and not why:
                    why = (told(tier, choice, start(root, tier, choice, given, payload.get("cwd") or str(root)))
                           if readable else elsewhere(tier, choice, given))
                out = json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                                         "permissionDecisionReason": why}})
    except Exception:
        out = fallback
    if out:
        print(out, file=stdout, flush=True)
    return 0


def begin(root, tier, brief, cwd, worktree=False, description="", now=None, popen=None, program=None, asked="",
          blind=False, needs=None):
    """colony hand --start (R202): a helper of a tier started on the program the pool picks, its brief given whole,
    for a program whose start hands colony no readable brief. (what to tell the agent, whether it started).
    blind: launch in the scratch folder even on the lead's program. The description stays in the job record.
    Neither the item's running notes nor the project's startup instructions belong in a blind review.
    program: the one the person named for this helper (asked: their ask, for its record), in place of the pool's pick
    (Dec 9, a project's report: the person asked for one Codex and one Claude helper, and no start could name one).
    needs: something only some programs can do (Provider.can), which settles the program before pace and price."""
    from . import pool
    root, home = Path(root), providers.of(root)
    named = tiers(home)
    tier = named.get(tier, tier)                       # its helper's name does too
    if tier not in named.values():
        return f"No helper tier {tier!r} here: one of {', '.join(named.values())}.", False
    if program and program not in providers.PROVIDERS:
        return f"No program {program!r}: one of {', '.join(providers.PROVIDERS)}.", False
    why = f"the person asked for {providers.get(program).label}: {asked.strip()}" if program else ""
    if needs:
        able = providers.able(needs)
        if not able:
            known = sorted({n for p in providers.PROVIDERS.values() for n in p.can})
            return f"No need {needs!r}: one of {', '.join(known)}.", False
        if program and program not in able:
            return f"{providers.get(program).label} can't do that here ({needs}): leave --program out.", False
        if providers.key(home) in able and not program:
            return f"{home.label} can do that itself ({needs}): do it in this session, or start a helper by its name.", False
        if not program:
            program = next((k for k in able if providers.usable(providers.get(k))), able[0])
            asked = why = f"only {providers.get(program).label} can {providers.get(program).can[needs][0]}"
    if program and not asked.strip():
        return "--program is for a program the person named: say their ask with --why.", False
    if program:
        if stop := _start_stop(root, program, tier, now):
            return stop, False
        active = pool._preference(root, now)
        if active and active[1].get("all_tiers") and active[1]["program"] == program:
            if not pool.choose(root, tier, now).get("all_tiers"):
                return "No eligible match under the temporary preference. Start by tier for normal routing.", False
    if blind:
        if worktree:
            return "--blind cannot use a project --worktree. Name the review material in the brief.", False
        if why := _blind_folder(cwd):
            return why, False
        if not caught(home, root):
            return "Project permissions do not allow a standalone blind review. No helper started.", False
    if program == providers.key(home) and not blind:   # their own program: the next start by name stays here
        with board.board_lock("hand-kept"):
            kept = _kept(root)
            when = time.time() if now is None else now
            if _pending(kept, tier, when):
                return (f"The next {tier} helper is already reserved. No new reservation was made. "
                        f"Start the reserved helper by name ({home.helper_name(tier)}) before reserving another.", False)
            kept[tier] = {"at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(when)), "why": asked.strip()}
            board.save_json(folder(root) / KEPT, kept)
        return (f"Colony keeps the next {tier} helper on {home.label}, as the person asked: start it by its name "
                f"({home.helper_name(tier)}) before reserving another of this tier.", True)
    if not brief.strip():
        return "No brief: give the helper's brief on stdin, word for word.", False
    if program:
        from . import selection
        try:
            theirs = selection.helper(root, tier) if program == providers.key(home) else selection.auto(program, tier)
        except selection.Unavailable:
            return f"{providers.get(program).label} has no pick for the {tier} tier here.", False
        choice = dict(program=program, model=theirs["model"], effort=theirs.get("effort"),
                      why=why)
    else:
        choice = _review_choice(root, tier, description, pool.choose(root, tier, now), now)
    away = choice["program"] != providers.key(home)
    shut = away and not blind and not caught(home, root)
    kept = away and not shut and not program and _explicit_home(root, tier, now, use=False)
    if not blind and (not away or shut or kept):   # the start by name uses it up
        if stop := _start_stop(root, providers.key(home), tier, now):
            return stop, False
        why = (choice["why"] if not away else
               "at this project's permissions a run on another program can't be started from here" if shut else
               kept)
        return (f"Colony keeps this {tier} helper on {home.label} this time ({why}), so it started nothing: start it "
                f"as usual, by its name ({home.helper_name(tier)}).", False)
    # A native helper inherits the lead's project even with a fresh conversation. Keep the selected
    # program, but run a blind reader through the standalone runner in the caller's scratch folder.
    if kept:
        from . import selection
        try:
            mine = selection.helper(root, tier)
        except selection.Unavailable:
            return f"{home.label} has no pick for the {tier} tier here.", False
        choice = dict(choice, program=providers.key(home), model=mine["model"], effort=mine.get("effort"), why=kept)
    if stop := _start_stop(root, choice["program"], tier, now):
        return stop, False
    from . import worknotes
    notes = None if blind else worknotes.for_start(root, tier, description, brief)
    brief = worknotes.brief_with(brief, notes) if notes else brief
    given = {"prompt": brief, "description": description or "", "isolation": "worktree" if worktree else None}
    if blind:
        given["blind"] = True
        if kept or (not away and not program):
            _explicit_home(root, tier, now)
    return told(tier, choice, start(root, tier, choice, given, cwd, popen=popen), instead=False), True


def noted(root, payload, tier, given, home, choice, notes=None, kept=None):
    """A helper starting at home, noted for its record (R191): the pair it runs at, which its transcript doesn't say
    in full (PROVIDER: Claude Code writes no effort there), the pool's placement, and the item whose running notes
    it was given (R206)."""
    from . import console, selection
    program = providers.key(home)
    loaded = console.loaded_helper(root, tier, program) if given.get("name") == home.helper_name(tier) else None
    try:
        pick = selection.pair(selection.helper(root, tier))
    except Exception:
        pick = None
    pair = loaded or pick or {}
    pending = pick if loaded and pick and not selection.same(loaded, pick) else None
    if pending and not kept:
        kept = "takes hold at the console's next reload"
    board.append(root, "job-starts.jsonl", {"use": payload.get("tool_use_id"), "at": board.now(), "tier": tier,
                                            "program": program, "model": pair.get("model"),
                                            "effort": pair.get("effort"), "description": given.get("description") or "",
                                            "why": choice["why"], "passed": choice.get("passed", {}),
                                            "zones": choice.get("zones", {}), **({"kept": kept} if kept else {}),
                                            **({"pick": pending} if pending else {}),
                                            **({"notes": notes} if notes else {})})


KEPT = "kept-home.json"             # {tier: {at, why}}: the person named this program for the tier's next start
KEPT_FOR = 3600                     # how long that holds, unused


def _kept(root):
    try:
        return json.loads((folder(root) / KEPT).read_text())
    except (OSError, ValueError):
        return {}


EXPLICIT = "explicit program override"


def _pending(kept, tier, now):
    return tier in kept and now - board.epoch(kept[tier]["at"]) < KEPT_FOR


def _explicit_home(root, tier, now=None, use=True):
    """Whether the person asked for the next start of this tier at home, consuming the request on start."""
    now = time.time() if now is None else now
    if tier not in _kept(root):
        return False
    with board.board_lock("hand-kept"):
        kept = _kept(root)
        if not _pending(kept, tier, now):
            return False
        if use:
            board.save_json(folder(root) / KEPT, {k: v for k, v in kept.items() if k != tier})
        return EXPLICIT


def _git(cwd, *args):
    return subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, timeout=120)


def tree(root, ident, cwd):
    """A worktree of its own for a handed helper whose start asked for one: beside colony's records, on a new branch
    from what the agent's folder has checked out. (path, branch, the commit it began at), or None where the folder is
    no git checkout: then the run goes in the folder, as a start without the ask does."""
    path, branch = folder(root) / "trees" / ident, f"hand-{ident}"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        if _git(cwd, "worktree", "add", "-b", branch, str(path)).returncode:
            return None
        return path, branch, _git(path, "rev-parse", "HEAD").stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None


def stop(root, ident, why=""):
    """The agent's word to stop a handed helper (colony hand --stop): its run ends it within a few seconds, with every
    process it started, and reports as it would at its end. Returns what to tell the agent."""
    path = folder(root) / f"{ident}.json"
    if not path.exists():
        raise KeyError(ident)
    job = json.loads(path.read_text())
    if job.get("state") != "running":
        return f"Job {ident} is not running ({job.get('state')}); nothing to stop."
    (folder(root) / f"{ident}.stop").write_text(why.strip() or "the agent asked")
    return (f"Stopping job {ident}: its run ends it within {STEP * 2} seconds, with what it started, and its report "
            "(what it left, its last lines) comes to you as a note.")


def tell(root, ident, line, now=False):
    """Queue an amendment: the helper gets it with its next command (hear), nothing it runs cut off. now: its run is
    interrupted for it, with whatever it is running. (message, queued)."""
    directory = folder(root)
    path = directory / f"{ident}.json"
    restart = "Stop and restart the helper with the amended brief if you still need it."
    if path.parent != directory or not path.is_file():
        # PROVIDER: Claude Code's own Agent helpers are reached with SendMessage.
        return (f"No handed job {ident} in this project. {restart} For a Claude Code Agent helper started at home, "
                "use SendMessage.", False)
    with board.board_lock(f"hand-{ident}"):
        job = json.loads(path.read_text())
        state = job.get("state")
        if state == "done":
            return (f"Job {ident} is not running (done). A completed hand cannot resume. Continue from its report "
                    "and branch yourself or give a new hand the remaining fixes.", False)
        if state != "running":
            return f"Job {ident} is not running ({state}). {restart}", False
        if (directory / f"{ident}.stop").exists() or pause_path(root, ident).exists():
            return f"Job {ident} is stopping or pausing. {restart}", False
        if time.time() - board.epoch(job.get("resumed") or job["at"]) >= LONGEST + 600:
            return f"Job {ident} is no longer running. {restart}", False
        p = providers.get(job["program"])
        perms = board.project_settings(root)[0].get("permissions") or "ask"
        session = job.get("session") or p.hand_session(_since(directory / f"{ident}.progress.log", 0))
        # As in hold(), check support even if a new helper has yet to print its session.
        if not p.hand_resume_command(job["model"], job.get("effort"), job["cwd"], directory / f"{ident}.out.md",
                                     perms, session or "s"):
            return f"{p.label} cannot resume job {ident}. {restart}", False
        if "tells" not in job:
            return f"Job {ident} started with a runner that cannot take amendments. {restart}", False
        if not line.strip():
            return "Give the helper a nonempty line.", False
        job["tells"].append(dict(at=board.now(), line=line, **({"now": True} if now else {})))
        board.save_json(path, job)
    return (f"Queued an amendment for job {ident} in its current conversation: " +
            ("its run is interrupted for it, and what it was running is cut off." if now else
             "it gets it with its next command, and what it is running carries on. To cut that off for it, add --now."),
            True)


def hear(payload):
    """The amendments waiting for the handed helper whose command this hook sees, marked sent, as text to go in with the
    command; "" when there are none. Until Jan 2 each one interrupted the run after a minute, and the program ended what
    it had started with it: 57 of 219 cut a command off, one a project's walk of 338 steps, twice."""
    ident, root = os.environ.get("COLONY_HAND"), os.environ.get("COLONY_PROJECT")
    if not ident or not root or payload.get("agent_id"):            # a helper's own helper is not the one told
        return ""
    path = folder(root) / f"{ident}.json"
    job = json.loads(path.read_text())
    if job.get("state") != "running" or all("sent" in entry for entry in job.get("tells", [])):
        return ""
    session = providers.get(job["program"]).hand_session(_since(folder(root) / f"{ident}.progress.log", 0))
    if not session or payload.get("session_id") != session:         # another program it started, in its environment
        return ""
    with board.board_lock(f"hand-{ident}"):
        job = json.loads(path.read_text())
        fresh = [entry for entry in job.get("tells", []) if "sent" not in entry]
        for entry in fresh:
            entry["sent"] = board.now()
        board.save_json(path, job)
    return TOLD + "\n\n".join(entry["line"] for entry in fresh) if fresh else ""


def descendants(pid):
    """Every process under pid, children first found before any is ended (an orphan is re-parented and lost)."""
    kids = {}
    for stat in Path("/proc").glob("[0-9]*/stat"):
        try:
            text = stat.read_text()
            kids.setdefault(int(text.rsplit(")", 1)[1].split()[1]), []).append(int(stat.parent.name))
        except (OSError, ValueError, IndexError):
            pass
    out, todo = [], [pid]
    while todo:
        for kid in kids.get(todo.pop(), []):
            out.append(kid)
            todo.append(kid)
    return out


def end(proc):
    """End a run and everything it started (a test suite it ran, a server), so nothing is left holding a port or a
    half-written file. How many processes that was."""
    pids = [proc.pid] + descendants(proc.pid)
    for sig in (signal.SIGTERM, signal.SIGKILL):
        for pid in pids:
            try:
                os.kill(pid, sig)
            except (ProcessLookupError, PermissionError):
                pass
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass
        time.sleep(0.5)
        if not any(Path(f"/proc/{pid}").exists() for pid in pids[1:]):
            break
    return len(pids)


def tail(path, lines=30):
    """The run's last lines of progress, for a run that ended before its report."""
    try:        # each line cut short: a program that logs JSON events writes whole files' contents on one line
        return "\n".join(line if len(line) <= 400 else line[:400] + " ..."
                         for line in path.read_text(errors="replace").strip().splitlines()[-lines:])
    except OSError:
        return ""


def left(job):
    """What a handed helper left in its worktree, in words for the agent; an untouched one is taken away, with its
    branch, and says nothing."""
    path, branch = job["cwd"], job["branch"]
    try:
        commits = _git(path, "rev-list", "--count", f"{job['base']}..HEAD").stdout.strip() or "0"
        loose = bool(_git(path, "status", "--porcelain").stdout.strip())
        if commits == "0" and not loose:
            main = _git(path, "rev-parse", "--path-format=absolute", "--git-common-dir").stdout.strip()
            run = lambda *args: subprocess.run(["git", f"--git-dir={main}", *args], capture_output=True, text=True,
                                               timeout=120, cwd=Path(main).parent)
            if main and not run("worktree", "remove", path).returncode:
                run("branch", "-D", branch)
            return ""
    except (OSError, subprocess.SubprocessError):
        return f"\n\nIts worktree: {path} (branch {branch})."
    held = " and ".join(x for x in (f"{commits} commit{'' if commits == '1' else 's'}" if commits != "0" else "",
                                    "changes not committed" if loose else "") if x)
    try:
        log = _git(path, "log", "--format=%h %s", "-n", "20", f"{job['base']}..HEAD").stdout.strip()
    except (OSError, subprocess.SubprocessError):
        log = ""
    return (f"\n\nIts work is in its own worktree, {path}, on branch {branch} ({held}): merge the branch or take what "
            f"you need, then `git worktree remove {path}`." + (f" Its commits:\n{log}" if log else ""))


_running_lock = threading.Lock()
_running_reads = {}


def _job_stamp(path):
    try:
        st = path.stat()
    except OSError:
        return None
    return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns


def _running_records(directory):
    with _running_lock:
        try:
            st = directory.stat()
            version = (st.st_dev, st.st_ino, st.st_mtime_ns, st.st_ctime_ns)
            now = time.monotonic()
            previous, checked, records, active = _running_reads.get(directory, (None, 0, {}, {}))
            if (previous == version and now - checked < 1
                    and all(_job_stamp(directory / name) == records[name][0] for name in active)):
                return active.values()
            updated, active = {}, {}
            # Job state changes normally replace the file. Check running jobs on each look and other files once a
            # second so in-place edits are seen too.
            with os.scandir(directory) as entries:
                for entry in sorted(entries, key=lambda entry: entry.name):
                    if not (entry.name.startswith("h") and entry.name.endswith(".json")):
                        continue
                    try:
                        stamp = _job_stamp(entry)
                        if stamp is None:
                            continue
                        was, record = records.get(entry.name, (None, None))
                        if was != stamp:
                            job = json.loads(Path(entry.path).read_text())
                            record = ((board.epoch(job.get("resumed") or job["at"]), job)
                                      if isinstance(job, dict) and job.get("state") == "running" else None)
                        updated[entry.name] = stamp, record
                        if record is not None:
                            active[entry.name] = record
                    except (OSError, ValueError, KeyError, TypeError):
                        continue
        except OSError:
            _running_reads.pop(directory, None)
            return ()
        _running_reads[directory] = version, now, updated, active
        while len(_running_reads) > 128:
            _running_reads.pop(next(iter(_running_reads)))
        return active.values()


def running(root, now=None):
    """The project's handed helpers still at work: [job]. A run is stopped by LONGEST, so a job marked running long
    past it was cut off with its runner (a reboot) and is not counted."""
    now = time.time() if now is None else now
    return [board.plain_copy(job) for started, job in _running_records(folder(root))
            if now - started < LONGEST + 600]


def runners():
    """The pids of handed helpers' runs (python -m colony.hand ROOT ID) whose job is still open: started detached from
    a console, they outlive it, and are no leftover of it (Nov 24: one two hours into its checks was named one)."""
    out = []
    for cmd in Path("/proc").glob("[0-9]*/cmdline"):
        try:
            args = cmd.read_bytes().split(b"\0")
        except OSError:
            continue
        args = [a.decode(errors="replace") for a in args if a]
        at = next((i for i in range(1, len(args) - 2) if args[i:i + 2] == ["-m", "colony.hand"]), None)
        if at is not None:
            try:
                job = json.loads((folder(args[at + 2]) / f"{args[at + 3]}.json").read_text())
            except (OSError, ValueError):
                continue
            if job.get("state") == "running":
                out.append(int(cmd.parent.name))
    return out


def start(root, tier, choice, given, cwd, popen=None):
    """Keep the job and start its run, detached: it outlives the hook and the agent's turn."""
    job = dict(id="h" + secrets.token_hex(4), at=board.now(), tier=tier, cwd=str(cwd), program=choice["program"],
               model=choice["model"], effort=choice.get("effort"), why=choice["why"],
               passed=choice.get("passed", {}), zones=choice.get("zones", {}),
               description=given.get("description") or "", prompt=given["prompt"], state="running", tells=[])
    if given.get("blind"):
        job["blind"] = True
    own = tree(root, job["id"], cwd) if given.get("isolation") == "worktree" else None
    if own:
        job.update(cwd=str(own[0]), branch=own[1], base=own[2])
    folder(root).mkdir(parents=True, exist_ok=True)
    board.save_json(folder(root) / f"{job['id']}.json", job)
    with open(folder(root) / f"{job['id']}.log", "ab") as log:
        (popen or subprocess.Popen)([sys.executable, "-m", "colony.hand", str(root), job["id"]], stdin=subprocess.DEVNULL,
                                    stdout=log, stderr=log, start_new_session=True,
                                    env=dict(os.environ, COLONY_PROJECT=str(root)))
    if tier == "routine" and job["description"].endswith(REVIEW_FIRST):
        try:
            board.append(root, "job-starts.jsonl", dict(at=job["at"], tier=tier, program=job["program"],
                         description=job["description"], handed=job["id"]))
        except OSError:
            pass                              # a missing record must not repeat a launch already handed over
    return job


def pause_path(root, ident):
    return folder(root) / f"{ident}.pause"


LIMIT_REFUSAL = "its program's usage limit stopped it"


def _may_resume(job, now):
    """A missing report is not room. A provider refusal also outranks the last pre-refusal reading."""
    from . import usage
    key = job["program"]
    report = usage.reading(key) or {}
    windows = report.get("windows")
    if not windows:
        return False
    if job.get("paused_why") == LIMIT_REFUSAL and job.get("paused"):
        paused = board.epoch(job["paused"])
        if int(report.get("at") or 0) <= paused and not any(
                paused < (v.get("resets_at") or 0) <= now for v in windows.values()):
            return False
    return usage.builds_stop(key, now, margin=usage.RESUME_MARGIN, report=report) is None


def hold(now=None):
    """At each usage check (usage.check): the builds running on a program at its stop (usage.builds_stop) are paused,
    each kept to carry on in its own conversation, and those paused there carry on once it has room again: the person
    wants nothing half done and redone (Nov 24). What changed: [(job id, "paused"|"resumed")]."""
    from . import usage
    now = time.time() if now is None else now
    why, changed = {}, []
    for root in board.projects():
        for path in sorted(folder(root).glob("h*.json")) if folder(root).is_dir() else []:
            try:
                job = json.loads(path.read_text())
            except (OSError, ValueError):
                continue
            key, state = job.get("program"), job.get("state")
            if key not in providers.PROVIDERS or state not in ("running", "paused"):
                continue
            try:
                if state == "running" and not pause_path(root, job["id"]).exists():
                    if key not in why:
                        why[key] = usage.builds_stop(key, now)
                    if why[key] and providers.get(key).hand_resume_command("m", None, ".", "o", "all", "s"):
                        pause_path(root, job["id"]).write_text(why[key])
                        changed.append((job["id"], "paused"))
                elif state == "paused" and _may_resume(job, now):
                    carry_on(root, job)
                    changed.append((job["id"], "resumed"))
            except (OSError, KeyError, ValueError):
                continue                                # one job's trouble holds no other, nor the usage check
    return changed


def carry_on(root, job, popen=None):
    """Start a paused job again, resuming its conversation when it has one."""
    path = folder(root) / f"{job['id']}.json"
    updated = dict(job, state="running", resumed=board.now())
    updated.setdefault("tells", [])
    with open(folder(root) / f"{job['id']}.log", "ab") as log:
        board.save_json(path, updated)
        try:
            (popen or subprocess.Popen)([sys.executable, "-m", "colony.hand", str(root), job["id"],
                                         *(["--resume"] if job.get("session") else [])],
                                        stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True,
                                        env=dict(os.environ, COLONY_PROJECT=str(root)))
        except OSError:
            board.save_json(path, job)  # still paused, with the same session, for the next check
            raise
    job.update(updated)
    # A limit can reset before the lead's next prompt. Retire the old notice only after
    # launch succeeds, and correct it even if the lead already copied it into a handoff.
    action = "resumed in its original conversation" if job.get("session") else "restarted with its original brief"
    message = f"Helper job {job['id']} {action} on {providers.get(job['program']).label} at {job['resumed']}."
    notice = job.get("pause_note")
    if notice and any(n["id"] == notice and not n["addressed_at"] for n in board.notes(root)):
        board.append(root, "notes.jsonl", dict(type="addressed", of=notice, at=board.now(), text=message))
    board.add_note(root, None, message + " This supersedes its earlier usage pause. Check its report before repeating work.",
                   author="colony", kind="helper", quiet=True)


def settle(proc):
    """Pause a run: its program's own interrupt (SIGINT: Codex ends the turn there and keeps the conversation, the
    cut-off command in it), again every few seconds in case it came too early to land, and only past SETTLE ended."""
    began = time.monotonic()
    while time.monotonic() - began < SETTLE:
        try:
            os.kill(proc.pid, signal.SIGINT)
        except (ProcessLookupError, PermissionError):
            pass
        try:
            proc.wait(timeout=STEP)
            return
        except subprocess.TimeoutExpired:
            continue
    end(proc)


def run(root, ident, popen=None, resume=False):
    """A handed helper's run, to its end: the report goes to the agent as a note, and the job keeps how it went. Paused
    at a usage limit, it stops in its own conversation, kept, and its next run (resume) carries that on."""
    root = Path(root)
    path = folder(root) / f"{ident}.json"
    lock = f"hand-{ident}"
    job = json.loads(path.read_text())
    p = providers.get(job["program"])
    settings = board.project_settings(root)[0]
    home = providers.of(root)
    answer = folder(root) / f"{ident}.out.md"
    perms = settings.get("permissions") or "ask"
    if resume:
        cmd, brief = p.hand_resume_command(job["model"], job.get("effort"), job["cwd"], answer, perms,
                                           job["session"]), GO_ON
    else:
        cmd = p.hand_command(job["model"], job.get("effort"), job["cwd"], answer, perms)
        prefix = BLIND_PREAMBLE if job.get("blind") else PREAMBLE.format(doc=home.instructions or "instructions file")
        brief = prefix + job["prompt"]
    error, stopped, paused, late, told, hushed = None, None, None, False, False, False
    word, progress = folder(root) / f"{ident}.stop", folder(root) / f"{ident}.progress.log"
    hold_word = pause_path(root, ident)
    report_at = start_at = progress.stat().st_size if progress.exists() else 0
    tell_since = None
    launched, launched_at = None, start_at      # launched: when the program was last started, until it is seen to begin
    usage_at = start_at if providers.supplies(p, "hand_usage") else None

    def read_usage():
        nonlocal usage_at
        if usage_at is not None:
            fresh, usage_at = _lines(progress, usage_at)
            if fresh:
                try:
                    p.hand_usage(fresh)
                except OSError:
                    pass  # a usage write must never interrupt a running helper

    def save(**updates):
        with board.board_lock(lock):
            current = json.loads(path.read_text())
            current.update(updates)
            board.save_json(path, current)
        job.update(current)

    def resume_command():
        session = job.get("session") or p.hand_session(_since(progress, start_at))
        return session and p.hand_resume_command(job["model"], job.get("effort"), job["cwd"], answer, perms, session)

    def launch(cmd, brief, since=None):
        nonlocal report_at, tell_since, launched, launched_at
        if job.get("blind") and (why := _blind_folder(job["cwd"])):
            raise OSError(why)
        current = json.loads(path.read_text())
        # since: one the helper's hook took as the run was being interrupted may be lost with that command: given again
        batch = [(i, entry["line"]) for i, entry in enumerate(current.get("tells", []))
                 if "sent" not in entry or (since and entry["sent"] >= since)]
        if batch:
            brief += "\n\nAmendments from the agent, in order:\n\n" + "\n\n".join(line for _, line in batch)
            # The report needs to answer the amended brief, even if the previous turn wrote one as it ended.
            answer.unlink(missing_ok=True)
            report_at = progress.stat().st_size if progress.exists() else 0
        cmd = connections.for_helper(cmd, job["program"], root)      # what the project has off, its helper has off
        launched, launched_at = time.monotonic(), progress.stat().st_size if progress.exists() else 0
        with open(progress, "a") as said:
            proc = (popen or subprocess.Popen)(cmd, stdin=subprocess.PIPE, stdout=said, stderr=said, text=True,
                                               cwd=job["cwd"], env=dict(os.environ, **p.hand_env(), COLONY_HAND=ident))
        proc.stdin.write(brief)
        proc.stdin.close()
        if batch:
            with board.board_lock(lock):
                current = json.loads(path.read_text())
                for i, _ in batch:
                    current["tells"][i]["sent"] = board.now()
                board.save_json(path, current)
        tell_since = None
        return proc
    try:
        proc = launch(cmd, brief)
        began, limit = time.monotonic(), LONGEST
        watch = job["tier"] != "step-up" and p.hand_changed("") is not None
        looked, quiet, seen = began, 0.0, start_at
        running, scanned, carried = [], began, job.get("carried", 0)
        while True:
            try:
                proc.wait(timeout=TICK if any(c["gone"] is None for c in running) else STEP)
                # Dec 12, a project's report: a helper twice ended its run while its own test run still waited for
                # cores, its work unchecked and uncommitted, though its brief said to commit first; its program ended
                # the run with it. One that ends inside a command it had run a while is carried on, at most CARRY
                # times, once what lives on of the command has ended (that wait costs no tokens).
                at = time.monotonic()
                inside = [c for c in running if c["age"] >= LINGER and (c["gone"] is None or at - c["gone"] <= GRACE)
                        ] if not late and not proc.returncode else []
                session = (inside and carried < CARRY and not word.exists() and not hold_word.exists()
                           and (job.get("session") or p.hand_session(_since(progress, start_at))))
                again = session and p.hand_resume_command(job["model"], job.get("effort"), job["cwd"], answer,
                                                          perms, session)
                if not again:
                    # A tell can land just as the helper finishes. Check the queue and close it under the same lock
                    # so every accepted tell either gets a turn or is visible as unsent in the hand-in.
                    with board.board_lock(lock):
                        current = json.loads(path.read_text())
                        if (any("sent" not in entry for entry in current.get("tells", []))
                                and not word.exists() and not hold_word.exists() and at - began <= limit):
                            failure = _since(progress, report_at) if proc.returncode else ""
                            if not failure or not (_cut(failure) or _refusal(_cause(failure))):
                                again = resume_command()
                        if not again:
                            current["state"] = "finishing"
                            board.save_json(path, current)
                    if not again:
                        break
                    proc, running = launch(again, WRAP_UP if late else AMENDED), []
                    continue
                if not outlast(inside, min(began + limit, time.monotonic() + OUTLAST), word, hold_word):
                    if word.exists():
                        stopped = error = f"you stopped it ({word.read_text().strip()})"
                    elif hold_word.exists():
                        paused = hold_word.read_text().strip() or "its program reached its usage limit"
                    break
                if time.monotonic() - began > limit:
                    break                               # its time ran out meanwhile: the report it gave stands
                carried += 1
                save(carried=carried)
                proc, running = launch(again, LEFT_RUNNING.format(command=inside[0]["command"],
                                                                  minutes=max(1, round(inside[0]["age"] / 60)))), []
                continue
            except subprocess.TimeoutExpired:
                read_usage()
                at = time.monotonic()
                current = json.loads(path.read_text())
                waiting = [entry for entry in current.get("tells", []) if "sent" not in entry]
                pending, cut = bool(waiting), any(entry.get("now") for entry in waiting)
                tell_since = tell_since if pending else None
                if launched is not None and (not providers.supplies(p, "hand_session")
                                             or p.hand_session(_since(progress, launched_at))):
                    launched = None
                scan = (not late or pending) and (at - scanned >= QUIET_LOOK or pending)
                running = watched(running, proc.pid, scan) if not late or pending else []
                scanned = at if scan else scanned
                if pending and tell_since is None:
                    tell_since = at
                if word.exists():
                    stopped = f"you stopped it ({word.read_text().strip()})"
                elif hold_word.exists():
                    paused = hold_word.read_text().strip() or "its program reached its usage limit"
                    settle(proc)
                    break
                elif launched is not None and at - launched > BEGINS:
                    stopped = (f"{p.label} never began: it said nothing in the {round(BEGINS / 60)} minutes after "
                               + ("colony resumed its conversation" if job.get("session") or launched_at > start_at else
                                  "it was started") + ", so the fault is in starting it, not in the brief")
                elif at - began > limit:
                    # past its time, a run is paused in its own conversation and asked for its report, as at a usage
                    # limit: a project's run stopped here (Nov 24) had spent half of it waiting for a test slot, its
                    # work done, and its report was lost with it
                    again = not late and resume_command()
                    if again:
                        settle(proc)
                        proc, began, limit, late = launch(again, WRAP_UP), time.monotonic(), WRAP, True
                        running = []
                        continue
                    stopped = (f"it ran past {LONGEST // 3600} hours and was stopped"
                               + (f", and gave no report in the {WRAP // 60} minutes it was given" if late else ""))
                # The helper's next command takes an amendment in (hear). One that runs none for a while is interrupted
                # for it; one inside a command is not, however long, unless the agent said --now.
                elif (pending and (cut or (at - tell_since >= TELL_WAIT
                                           and not any(c["gone"] is None for c in running)))
                      and (again := resume_command())):
                    since = board.now()
                    settle(proc)
                    proc, running = launch(again, WRAP_UP if late else AMENDED, since), []
                    continue
                elif not late and not told and time.monotonic() - began > CHECK_IN:
                    told = True
                    what = f"Your {job['tier']} helper" + (f" ({job['description']})" if job.get("description") else "")
                    board.add_note(root, None, f"{what}, which colony runs on {p.label} as job {ident}, has run "
                                   f"{CHECK_IN // 3600} hours. It carries on, up to {LONGEST // 3600}, and then is asked "
                                   f"for its report. Its last lines, from {progress}:\n\n{tail(progress, 12)}\n\nIf it "
                                   f"is going in circles, stop it now: colony hand --stop {ident}", author="colony",
                                   kind="helper", quiet=True)
                elif watch and not late and not hushed and time.monotonic() - looked >= QUIET_LOOK:
                    at = time.monotonic()
                    fresh, seen = _lines(progress, seen)
                    if p.hand_changed(fresh):
                        quiet = 0.0
                    elif not any(c["gone"] is None for c in running):
                        quiet += at - looked
                    looked = at
                    if quiet >= QUIET:
                        hushed = True
                        what = f"Your {job['tier']} helper" + (f" ({job['description']})" if job.get("description") else "")
                        board.add_note(root, None, f"{what}, which colony runs on {p.label} as job {ident}, has changed "
                                       f"no file and committed nothing for {round(QUIET / 60)} minutes, not counting time "
                                       f"in a command it ran (a test). It carries on. A review or research run writes "
                                       f"nothing until its report, so for one of those this means nothing. Its last "
                                       f"lines, from {progress}:\n\n{tail(progress, 12)}\n\nIf it is going in circles, "
                                       f"stop it now: colony hand --stop {ident}", author="colony", kind="helper",
                                       quiet=True)
                if stopped:
                    n = end(proc) - 1
                    error = stopped + ("; its run was ended" if not n else
                                       f"; its run and the {n} process{'' if n == 1 else 'es'} it had started were ended")
                    break
        if proc.returncode and not error and not paused:
            error = f"it ended with exit status {proc.returncode}"
    except OSError as err:
        error = f"it could not start ({err.__class__.__name__})"
        if job.get("blind") and (why := _blind_folder(job["cwd"])):
            error = why
    read_usage()
    word.unlink(missing_ok=True)
    hold_word.unlink(missing_ok=True)
    said = _since(progress, report_at)
    p.hand_report(said, answer)                         # its final message, from a program that can't write it itself
    session = job.get("session") or p.hand_session(_since(progress, start_at))
    report = answer.read_text().strip() if answer.exists() else ""
    cause = _cause(said) if not stopped and (error or paused or not report) else ""
    refused = _refusal(cause)
    if refused:
        paused = None  # Even a simultaneous usage limit must not schedule a safety stop for retry.
    elif error and not stopped and session and _cut(said):    # its program's limit stopped it: it waits for the reset
        paused, error = LIMIT_REFUSAL, None
    if paused:
        # Dec 10: an interrupt before the startup session ID left the job stopped forever. Keep its original
        # brief for the reset when startup was interrupted before a conversation could be recovered.
        at = board.now()
        what = f"Your {job['tier']} helper" + (f" ({job['description']})" if job.get("description") else "")
        kept = "conversation and work so far" if session else "original brief and any work so far"
        next_run = "carries it on where it stopped" if session else "restarts it with that brief"
        message = (f"{what}, which colony runs on {p.label} as job {ident}, is paused: {paused}. Its "
                   f"{kept} are kept, in {job['cwd']}"
                   + (f" (branch {job['branch']})" if job.get("branch") else "")
                   + f"; colony {next_run} once {p.label}'s limit resets, and its report comes "
                   "to you then. Don't start it again; carry on with other work meanwhile.")
        # Publish the notice before the watcher can resume this job, even on an immediate reset.
        notice = None
        try:
            notice = board.add_note(root, None, message, author="colony", kind="helper", quiet=True)
        finally:
            save(state="paused", session=session, paused=at, paused_why=paused, pause_note=(notice or {}).get("id"))
        return job
    if late and not stopped:
        stopped = error = f"it ran past {LONGEST // 3600} hours, so colony stopped it there and asked for its report"
    if stopped and not report and tail(progress):
        report = f"(It was stopped before its final message. Its run's last lines, from {progress}:)\n\n{tail(progress)}"
    label = p.label
    what = f"Your {job['tier']} helper" + (f" ({job['description']})" if job.get("description") else "")
    kept = left(job) if job.get("branch") else ""
    if refused:
        error = f"{error or 'safety stop'}; {label} said: {cause}"
        text = (f"{what}, which colony ran on {label} as job {ident}, hit a safety stop. "
                f"{label} said: “{cause}” Keep this task and its dependent work on hold. Do not retry or "
                "switch providers for it. Tell the person what remains unverified and what could unblock it. "
                "Continue independent approved work." + kept)
    elif report:
        text = (f"{what}, which colony ran on {label} ({job['model']}) as job {ident}, "
                + (f"was stopped: {error}" if stopped else "has finished" + (f", though {error}" if error else ""))
                + (f" (colony carried it on {'once' if job['carried'] == 1 else str(job['carried']) + ' times'} after "
                   "it ended inside a command it had started)" if job.get("carried") else "")
                + f". Its report:\n\n{report}{kept}\n\nOnce you have weighed it: colony job {ident} "
                "accepted|corrected|redone.")
    else:
        changed = not job.get("branch") or kept
        again = (" Check the cause and any partial work. For a confirmed service outage only, try another "
                 "eligible provider once if safe to resume. Respect safety stops, approvals and usage holds. "
                 "Continue independent work and tell the person if blocked.")
        if job.get("blind"):
            again += " Use --blind from an empty scratch folder for any further review."
        text = (f"{what}, which colony ran on {label} as job {ident}, gave no report: {error or 'it wrote none'}. "
                + (f"{label} said: \u201c{cause}\u201d " if cause else "") + f"Its brief is kept in {path}; "
                + (f"see what it changed in {job['cwd']}" if changed else "it changed nothing")
                + "." + again + kept)
        if cause:
            error = f"{error or 'it wrote none'}; {label} said: {cause}"
    save(state="stopped" if stopped else "failed" if error or not report else "done", ended=board.now(), error=error,
         **({"refused": True} if refused else {}))
    if job.get("tells"):
        amendments = "\n".join(f"- {entry['at']}{' (unsent)' if 'sent' not in entry else ''} — {entry['line']}"
                               for entry in job["tells"])
        text += f"\n\nAmendments from the agent:\n{amendments}"
    board.add_note(root, None, text, author="colony", kind="helper")
    return job


def _stat(pid):
    """(name, start, state, parent) of a process, or None once it is gone."""
    try:
        text = Path(f"/proc/{pid}/stat").read_text()
        rest = text.rsplit(")", 1)[1].split()
        return text[text.index("(") + 1:text.rindex(")")], int(rest[19]), rest[0], int(rest[1])
    except (OSError, ValueError, IndexError):
        return None


def _lives(pid, start):
    """Whether a process is still the one that started at start, and not ended (a zombie waits only to be reaped)."""
    got = _stat(pid)
    return bool(got) and got[1] == start and got[2] not in ("Z", "X")


def commands(pid):
    """The commands a run is inside now: each shell under its program that no shell started (a test it ran, a wait
    for a test slot; the program's own long-lived helpers, an MCP server or a host, are no shell, and nothing under
    a process it opened with counts: OPENING), with its command
    line, how long it has run (seconds), and every process under it by start: [{pid, command, age, tree: {pid:
    start}}], the longest running first."""
    kids, info = {}, {}
    for stat in Path("/proc").glob("[0-9]*"):
        n = int(stat.name)
        got = _stat(n)
        if got:
            info[n] = got
            kids.setdefault(got[3], []).append(n)
    try:
        tick, up = os.sysconf("SC_CLK_TCK"), float(Path("/proc/uptime").read_text().split()[0])
    except (OSError, ValueError):
        return []
    born, own = (info[pid][1], info[pid][0]) if pid in info else (None, None)
    out, todo = [], list(kids.get(pid, []))
    while todo:
        kid = todo.pop()
        if kid not in info:
            continue
        if info[kid][0] not in SHELLS:
            opened = (born is not None and info[kid][3] == pid and info[kid][0] != own
                      and (info[kid][1] - born) / tick < OPENING)
            if not opened:
                todo.extend(kids.get(kid, []))
            continue
        tree, under = {}, [kid]
        while under:
            n = under.pop()
            if n in info:
                tree[n] = info[n][1]
                under.extend(kids.get(n, []))
        try:
            line = Path(f"/proc/{kid}/cmdline").read_bytes().replace(b"\0", b" ").decode(errors="replace").strip()
        except OSError:
            line = info[kid][0]
        out.append(dict(pid=kid, command=line if len(line) <= 200 else line[:200] + " ...",
                        age=up - info[kid][1] / tick, tree=tree))
    return sorted(out, key=lambda c: -c["age"])


def watched(running, pid, scan):
    """The commands a run is inside, kept up: each marked with when it was first seen gone (gone, monotonic), and
    dropped GRACE after; scan: read every process for new ones too (too slow for each tick). One that ends during
    that read is marked gone by it, not lost."""
    fresh = {c["pid"]: dict(c, gone=None) for c in commands(pid)} if scan else {}
    now = time.monotonic()
    for c in running:
        if c["gone"] is None and c["pid"] not in fresh and (scan or not _lives(c["pid"], c["tree"][c["pid"]])):
            c["gone"] = now
    return [c for c in running if c["pid"] not in fresh and (c["gone"] is None or now - c["gone"] <= GRACE)
            ] + list(fresh.values())


def outlast(left, until, *words):
    """Wait, at no cost, for what lives on of the commands a run ended inside (a test run in a process group of its own
    can outlive its program's end), up to until (monotonic): False if a word to stop or pause the run came first."""
    while time.monotonic() < until and any(_lives(n, start) for c in left for n, start in c["tree"].items()):
        if any(w.exists() for w in words):
            return False
        time.sleep(STEP)
    return not any(w.exists() for w in words)


def _lines(path, offset):
    """The whole lines a run printed to its log from offset on, and the offset after them."""
    try:
        with open(path, "rb") as fh:
            fh.seek(offset)
            data = fh.read()
    except OSError:
        return "", offset
    data = data[:data.rfind(b"\n") + 1]
    return data.decode(errors="replace"), offset + len(data)


def _since(path, offset):
    """What a run printed to its log, from offset on."""
    try:
        with open(path, "rb") as fh:
            fh.seek(offset)
            return fh.read().decode(errors="replace")
    except OSError:
        return ""


def _cause(text):
    """Why a run ended, in its program's own words: the first sentence of each ERROR line among its last lines (a
    refusal of the brief, an account's limit); '' where it printed none."""
    import re
    seen = []
    for line in text.strip().splitlines()[-40:]:
        m = re.match(r"ERROR:\s*(.+?[.!?])(?:\s|$)", line.strip()) or re.match(r"ERROR:\s*(.+)", line.strip())
        if m and m.group(1).strip() not in seen:
            seen.append(m.group(1).strip())
    return " ".join(seen)[:400]


def _refusal(cause):
    """A reported safety stop must never drive a retry or a placement change."""
    import re
    return bool(re.search(r"content was flagged|flagged for possible", cause or "", re.I))


def _cut(text):
    """Whether a run's last lines say its program's usage limit stopped it (asked only of a run that ended in error:
    exec prints the message after its own prefix, not on a line of its own as a console does)."""
    import re
    return bool(re.search(r"You've hit your [A-Za-z0-9 .-]*limit", "\n".join(text.strip().splitlines()[-40:])))


if __name__ == "__main__":
    run(sys.argv[1], sys.argv[2], resume=sys.argv[3:4] == ["--resume"])
