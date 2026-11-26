"""A helper handed to another program (R169): where pool.choose finds another program does a tier's work better for
what it costs of its week, the agent's own start of the helper (Claude Code's Agent tool, by the tier's name) is
caught before it runs, and the same brief, word for word, runs on that program in the same folder. The agent is
told at once, as it would be of a background helper, and the report comes to it as a note when the run ends.

A project's own helper definitions (any name but colony's tiers) are its choice, and run as they are. A start that
asked for a worktree of its own gets one here too (R183): beside colony's records, on a branch named for the job.
"""
import json
import os
import secrets
import signal
import subprocess
import sys
import time
from pathlib import Path

from . import board, providers

LONGEST = 4 * 3600                  # a run that has not ended by then is stopped, and asked for its report
WRAP = 15 * 60                      # how long a run stopped at LONGEST has to give it, before it is ended
STEP = 5                            # how often a run looks for the agent's word to stop
SETTLE = 30                         # seconds a paused run has to stop its turn itself before it is ended
GO_ON = ("Colony paused you mid-task at your program's usage limit, and the limit has since reset. Carry on with your "
         "task where you stopped: what you did before is kept, but a command that was running when you paused was "
         "cut off, so run it again if you still need it. Your final message is still your report to the agent.")
WRAP_UP = (f"Colony stopped you: your run passed its {LONGEST // 3600}-hour limit. What you did is kept, but a command "
           "that was running was cut off. Start nothing more: give your final report to the agent now, as your task "
           "asks, saying plainly what is done and checked, what was still running or waiting when you were stopped, "
           "and what is left.")
PREAMBLE = ("You are a helper for this project's agent, which handed you the task below. This folder's {doc} holds the "
            "project's instructions: read it first, and keep to them, except what they ask of the project's own agent "
            "(talking to the person, notes, gates, roadmap, `colony` commands that ask or report): those stay the "
            "agent's. Do the task within its brief; your final message is your report to the agent.\n\nThe task:\n\n")


def tiers(provider):
    """{helper name: tier} for a program's colony tiers."""
    from . import bench
    return {provider.helper_name(t): t for t in bench.TIERS if provider.helper_name(t)}


def caught(provider):
    """Whether colony catches a program's own start of a helper (the hook below): only then can its builds be placed."""
    return any(c == "colony hand --hook" for _, c in provider.tool_hooks.get("PreToolUse", []))


def folder(root):
    return Path(root) / ".board" / "hands"


def hook(stdin=None, stdout=None):
    """The PreToolUse hook on starting a helper: where the tier goes to another program this time, the start is
    refused with what happens instead, and the run begins there. Any error lets the helper start as usual."""
    stdin, stdout = stdin or sys.stdin, stdout or sys.stdout
    out = ""
    try:
        payload = json.loads(stdin.read() or "null") or {}
        given = payload.get("tool_input") or {}
        root = board.root_of(payload.get("cwd") or ".")
        home = providers.of(root)
        tier = tiers(home).get(given.get("subagent_type"))
        if tier and given.get("prompt") and (root / ".board").is_dir() and given.get("isolation") != "remote":
            from . import pool
            choice = pool.choose(root, tier)
            if choice["program"] == providers.key(home) or excused(root, tier):
                noted(root, payload, tier, given, home)
            else:
                job = start(root, tier, choice, given, payload.get("cwd") or str(root))
                label = providers.get(choice["program"]).label
                where = (f"in a worktree of its own, {job['cwd']} (branch {job['branch']})" if job.get("branch")
                         else f"in {job['cwd']}")
                why = (f"Colony ran this {tier} helper on {label} instead ({choice['model']}"
                       + (f" at {choice['effort']}" if choice.get("effort") else "") + f"; {choice['why']}), "
                       f"{where}, as job {job['id']}. It is running now, like a background helper: carry on "
                       "with other work, and its report comes to you as a note when it ends (to stop it sooner: "
                       f"colony hand --stop {job['id']}). Don't start the helper again for this task.")
                out = json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                                         "permissionDecisionReason": why}})
    except Exception:
        out = ""
    if out:
        print(out, file=stdout, flush=True)
    return 0


def noted(root, payload, tier, given, home):
    """A helper starting at home, noted for its record (R191): the pair it runs at, which its transcript doesn't say
    in full (Claude Code writes no effort there)."""
    from . import selection
    try:
        pair = selection.helper(root, tier) or {}
    except Exception:
        pair = {}
    board.append(root, "job-starts.jsonl", {"use": payload.get("tool_use_id"), "at": board.now(), "tier": tier,
                                            "program": providers.key(home), "model": pair.get("model"),
                                            "effort": pair.get("effort"), "description": given.get("description") or ""})


REFUSED_FOR = 6 * 3600              # how long a refusal holds the tier's next start at home


def excused(root, tier, now=None):
    """Whether this start of the tier runs at home because the other program refused its last brief (a project's
    report, Nov 25: Codex refused a code review's brief as a cybersecurity risk, and the same start by the tier's name
    would have been handed there again). The refusal is used up by the start it excuses."""
    now = time.time() if now is None else now
    for path in sorted(folder(root).glob("h*.json"), reverse=True) if folder(root).is_dir() else []:
        try:
            job = json.loads(path.read_text())
            if (job.get("refused") and not job.get("excused") and job.get("tier") == tier
                    and now - board.epoch(job.get("ended") or job["at"]) < REFUSED_FOR):
                path.write_text(json.dumps(dict(job, excused=board.now())))
                return True
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return False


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
    try:
        return "\n".join(path.read_text(errors="replace").strip().splitlines()[-lines:])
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


def running(root, now=None):
    """The project's handed helpers still at work: [job]. A run is stopped by LONGEST, so a job marked running long
    past it was cut off with its runner (a reboot) and is not counted."""
    now = time.time() if now is None else now
    out = []
    for path in sorted(folder(root).glob("h*.json")):
        try:
            job = json.loads(path.read_text())
            if job.get("state") == "running" and now - board.epoch(job.get("resumed") or job["at"]) < LONGEST + 600:
                out.append(job)
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return out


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
               description=given.get("description") or "", prompt=given["prompt"], state="running")
    own = tree(root, job["id"], cwd) if given.get("isolation") == "worktree" else None
    if own:
        job.update(cwd=str(own[0]), branch=own[1], base=own[2])
    folder(root).mkdir(parents=True, exist_ok=True)
    (folder(root) / f"{job['id']}.json").write_text(json.dumps(job))
    with open(folder(root) / f"{job['id']}.log", "ab") as log:
        (popen or subprocess.Popen)([sys.executable, "-m", "colony.hand", str(root), job["id"]], stdin=subprocess.DEVNULL,
                                    stdout=log, stderr=log, start_new_session=True,
                                    env=dict(os.environ, COLONY_PROJECT=str(root)))
    return job


def pause_path(root, ident):
    return folder(root) / f"{ident}.pause"


def hold(now=None):
    """At each usage check (usage.check): the builds running on a program at its stop (usage.builds_stop) are paused,
    each kept to carry on in its own conversation, and those paused there carry on once it has room again: the person
    wants nothing half done and redone (Nov 24). What changed: [(job id, "paused"|"resumed")]."""
    from . import usage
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
                elif state == "paused" and usage.builds_stop(key, now, margin=usage.RESUME_MARGIN) is None:
                    carry_on(root, job)
                    changed.append((job["id"], "resumed"))
            except (OSError, KeyError, ValueError):
                continue                                # one job's trouble holds no other, nor the usage check
    return changed


def carry_on(root, job, popen=None):
    """Start a paused job's run again, in its own conversation."""
    job.update(state="running", resumed=board.now())
    (folder(root) / f"{job['id']}.json").write_text(json.dumps(job))
    with open(folder(root) / f"{job['id']}.log", "ab") as log:
        (popen or subprocess.Popen)([sys.executable, "-m", "colony.hand", str(root), job["id"], "--resume"],
                                    stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True,
                                    env=dict(os.environ, COLONY_PROJECT=str(root)))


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
        brief = PREAMBLE.format(doc=home.instructions or "instructions file") + job["prompt"]
    error, stopped, paused, late = None, None, None, False
    word, progress = folder(root) / f"{ident}.stop", folder(root) / f"{ident}.progress.log"
    hold_word = pause_path(root, ident)
    start_at = progress.stat().st_size if progress.exists() else 0

    def launch(cmd, brief):
        with open(progress, "a") as said:
            proc = (popen or subprocess.Popen)(cmd, stdin=subprocess.PIPE, stdout=said, stderr=said, text=True,
                                               cwd=job["cwd"], env=dict(os.environ, COLONY_HAND=ident))
        proc.stdin.write(brief)
        proc.stdin.close()
        return proc
    try:
        proc = launch(cmd, brief)
        began, limit = time.monotonic(), LONGEST
        while True:
            try:
                proc.wait(timeout=STEP)
                break
            except subprocess.TimeoutExpired:
                if word.exists():
                    stopped = f"you stopped it ({word.read_text().strip()})"
                elif hold_word.exists():
                    paused = hold_word.read_text().strip() or "its program reached its usage limit"
                    settle(proc)
                    break
                elif time.monotonic() - began > limit:
                    # past its time, a run is paused in its own conversation and asked for its report, as at a usage
                    # limit: a project's run stopped here (Nov 24) had spent half of it waiting for a test slot, its
                    # work done, and its report was lost with it
                    session = None if late else job.get("session") or p.hand_session(_since(progress, start_at))
                    again = session and p.hand_resume_command(job["model"], job.get("effort"), job["cwd"], answer,
                                                              perms, session)
                    if again:
                        settle(proc)
                        proc, began, limit, late = launch(again, WRAP_UP), time.monotonic(), WRAP, True
                        continue
                    stopped = (f"it ran past {LONGEST // 3600} hours and was stopped"
                               + (f", and gave no report in the {WRAP // 60} minutes it was given" if late else ""))
                if stopped:
                    n = end(proc) - 1
                    error = stopped + ("; its run was ended" if not n else
                                       f"; its run and the {n} process{'' if n == 1 else 'es'} it had started were ended")
                    break
        if proc.returncode and not error and not paused:
            error = f"it ended with exit status {proc.returncode}"
    except OSError as err:
        error = f"it could not start ({err.__class__.__name__})"
    word.unlink(missing_ok=True)
    hold_word.unlink(missing_ok=True)
    said = _since(progress, start_at)
    session = job.get("session") or p.hand_session(said)
    if error and not stopped and session and _cut(said):    # its program's limit stopped it: it waits for the reset
        paused, error = "its program's usage limit stopped it", None
    if paused and session:
        job.update(state="paused", session=session, paused=board.now(), paused_why=paused)
        path.write_text(json.dumps(job))
        what = f"Your {job['tier']} helper" + (f" ({job['description']})" if job.get("description") else "")
        board.add_note(root, None, f"{what}, which colony runs on {p.label} as job {ident}, is paused: {paused}. Its "
                       f"conversation and its work so far are kept, in {job['cwd']}"
                       + (f" (branch {job['branch']})" if job.get("branch") else "")
                       + f"; colony carries it on where it stopped once {p.label}'s limit resets, and its report comes "
                       "to you then. Don't start it again; carry on with other work meanwhile.",
                       author="colony", kind="helper", quiet=True)
        return job
    if paused:
        error = f"it was paused at a usage limit ({paused}), but its conversation could not be found to carry on"
        stopped = error
    if late and not stopped:
        stopped = error = f"it ran past {LONGEST // 3600} hours, so colony stopped it there and asked for its report"
    report = answer.read_text().strip() if answer.exists() else ""
    if stopped and not report and tail(progress):
        report = f"(It was stopped before its final message. Its run's last lines, from {progress}:)\n\n{tail(progress)}"
    label = p.label
    what = f"Your {job['tier']} helper" + (f" ({job['description']})" if job.get("description") else "")
    kept = left(job) if job.get("branch") else ""
    # a run that ended with no report names why, in its program's own words (a project's report, Nov 25: the cause, a
    # refusal of the brief, was found only by digging in the run's log); one its program refused runs at home next
    cause = "" if report or stopped else _cause(said)
    refused = _refusal(cause)
    if refused:
        job["refused"] = True
    if report:
        text = (f"{what}, which colony ran on {label} ({job['model']}) as job {ident}, "
                + (f"was stopped: {error}" if stopped else "has finished" + (f", though {error}" if error else ""))
                + f". Its report:\n\n{report}{kept}\n\nOnce you have weighed it: colony job {ident} "
                "accepted|corrected|redone.")
    else:
        changed = not job.get("branch") or kept
        again = (f" {label} refused the brief, so colony runs your next start of the {job['tier']} helper here, on "
                 f"{providers.of(root).label}: start it again by its name if the task still needs doing."
                 if refused else " start the helper again if the task still needs doing.")
        text = (f"{what}, which colony ran on {label} as job {ident}, gave no report: {error or 'it wrote none'}. "
                + (f"{label} said: \u201c{cause}\u201d " if cause else "") + f"Its brief is kept in {path}; "
                + (f"see what it changed in {job['cwd']}" if changed else "it changed nothing")
                + ("." if refused else ", and" if changed else ";") + again + kept)
        if cause:
            error = f"{error or 'it wrote none'}; {label} said: {cause}"
    board.add_note(root, None, text, author="colony", kind="helper")
    job.update(state="stopped" if stopped else "failed" if error or not report else "done", ended=board.now(), error=error)
    path.write_text(json.dumps(job))
    return job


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
    """Whether its program refused the brief itself (Codex 0.172, Nov 25: "This content was flagged for possible
    cybersecurity risk."), which the same brief may not be on another program."""
    import re
    return bool(re.search(r"content was flagged|flagged for possible", cause or "", re.I))


def _cut(text):
    """Whether a run's last lines say its program's usage limit stopped it (asked only of a run that ended in error:
    exec prints the message after its own prefix, not on a line of its own as a console does)."""
    import re
    return bool(re.search(r"You've hit your [A-Za-z0-9 .-]*limit", "\n".join(text.strip().splitlines()[-40:])))


if __name__ == "__main__":
    run(sys.argv[1], sys.argv[2], resume=sys.argv[3:4] == ["--resume"])
