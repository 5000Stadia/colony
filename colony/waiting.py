"""The check before each shell command, for every agent of both programs.

A helper cleaning up a trial must not signal other projects' copies of the same program. Catch direct
name-based stops here. This is a check on familiar shell commands, not a sandbox for arbitrary scripts.

Waiting on a clock (R137). Each time an agent wakes to check, it re-sends its whole conversation. A fixed sleep of
15 s or more (`sleep 60; tail log`) guesses a time and comes back to look, so it is turned back with that program's
free way to wait. Under that it is a settling pause (a server's start, a file's flush): the cleaning reading, Dec 9,
found 52 of 85 refusals were 5 to 10 s, each costing the turn it was meant to save. A loop inside one command (`until curl …; do sleep 3; done`) waits on the condition itself in a
single step, and goes through, as do a short settling pause and anything already in the background.

A commit chained to a test run read through a pipe (R157). `run tests 2>&1 | tail -5 && git commit` commits on the
reader's exit status, not the tests', so it goes ahead over a failing run. Counted before it was built: 161 such
commands in 151,994, at least 11 of them over a failure.

The safe pause, mid-turn. Where colony has paused a project at a usage limit while its agent was at work, the
agent's next shell command is turned back once with the word to stop at a safe point (usage.tell): otherwise it hears
of the pause only on its next turn, and a long turn ran on past the limit on the person's credits (Nov 24). A helper
handed to another program is paused by its run instead (hand.py), and is not told.

Waiting on mail (R237). A command that checks the project's mail (`colony mail`) leaves a mark that the agent now waits
on it; its next shell command, or its turn's end, takes the mark away. While it stands, the watcher types new mail in
at once, mid-turn (monitor.py), where the program hands a line typed mid-turn to the agent (providers.MAIL_MIDTURN):
a reply then reaches a waiting agent without its checking again, and never breaks into work.

Any doubt lets the command through: this runs before every shell command, so it imports almost nothing.
"""
import os
import json
import re
import sys

LONGEST_PAUSE = 15                     # seconds: a settling pause under this goes through
UNITS = {"": 1, "s": 1, "m": 60, "h": 3600, "d": 86400}
# `sleep` where a command starts: the line's start, after ; & | ( ) { } or a backquote, $( or a shell keyword.
_START = r"(?:^|[;&|(){}`\n]|\$\(|\b(?:do|then|else|exec|nohup|time)\b)\s*"
SLEEP = re.compile(_START + r"sleep((?:\s+[0-9.]+[smhd]?|\s+inf(?:inity)?)+)\b", re.M)
LOOP_BODY = re.compile(r"\bdo\b(?:(?!\bdo\b)[\s\S])*?\bdone\b")      # innermost first, so nested loops unwind
HEREDOC = re.compile(r"<<-?\s*(['\"]?)(\w+)\1[^\n]*\n[\s\S]*?^\s*\2\s*$", re.M)
BACKGROUND = re.compile(r"(?<!&)&\s*(?:disown\s*)?$")
# A test runner; its arguments up to a pipe (not ||, not a >| redirect) into a reader; then, later in the same command,
# a git commit.
TESTS = (r"(?:\bpytest\b|\bunittest\b|\btests?/run\.py\b|\b(?:npm|yarn|pnpm|bun)\s+(?:run\s+)?test\b|\bcargo\s+test\b"
         r"|\bgo\s+test\b|\bvitest\b|\bjest\b)")
PIPED_TEST = re.compile(
    TESTS + r"(?P<run>(?:(?!\n|;|&&|\|\|).)*?)(?<![|>])\|(?!\|)&?\s*(?:tail|head|grep|egrep|rg|tee|sed|awk|wc)\b"
    r"[\s\S]*?(?:&&|\|\||;|\n|\bthen\b|\bdo\b)\s*(?:[^\n;&|]*\s)?git\s+(?:-C\s+\S+\s+)?commit\b")
MAIL_CHECK = re.compile(_START + r"colony\s+mail\b")
WAITING = "waiting-on-mail"            # in the project's .board: the mark, holding when it was set
CLEANUP = ("Other projects can run the same program. Stop only children you started. Use the saved process "
           "handle or verify the PID, start time and run directory before signalling that process. "
           "If ownership is unclear, leave it running and tell the lead.")
UNREAD = ("This commit is chained to a test run read through a pipe. A pipe reports its reader's result, not the "
          "tests', so it would commit over a failing run. Run the tests alone and commit on their own exit status, or "
          "start the command with `set -o pipefail;`.")


def seconds(args):
    """What `sleep ARGS` waits, in seconds (GNU sleep adds its arguments)."""
    total = 0.0
    for arg in args.split():
        if arg.startswith("inf"):
            return float("inf")
        number, unit = re.fullmatch(r"([0-9.]+)([smhd]?)", arg).groups()
        total += float(number) * UNITS[unit]
    return total


def waits(command):
    """True when a shell command waits on a clock: a sleep of LONGEST_PAUSE or more outside any loop."""
    command = HEREDOC.sub("", command)       # a heredoc's body is a file's text, not commands
    if BACKGROUND.search(command.strip()):
        return False                         # already in the background: waiting there costs nothing
    while True:                              # a loop waits on its condition in this one step: its sleeps are fine
        unwound = LOOP_BODY.sub(" :", command)
        if unwound == command:
            break
        command = unwound
    command = re.sub(r"\bdo\b[\s\S]*", "", command)     # a loop whose end this can't see: its sleeps go through too
    for match in SLEEP.finditer(command):
        try:
            if seconds(match.group(1)) >= LONGEST_PAUSE:
                return True
        except (AttributeError, ValueError):
            continue
    return False


def commits_unread(command):
    """True when a shell command commits after a test run whose output went through a pipe: the commit would follow
    the reader's exit status. With pipefail set, or PIPESTATUS read, the tests' own status is in play; a run that
    only collects tests has no result to lose."""
    if "commit" not in command or "|" not in command:
        return False
    command = HEREDOC.sub("", command)
    if "pipefail" in command or "PIPESTATUS" in command:
        return False
    return any(not re.search(r"--co(?:llect-only)?\b", match.group("run")) for match in PIPED_TEST.finditer(command))


def command_of(payload, shells):
    """The shell command a hook payload would run, with its tool_input; (None, None) for any other tool."""
    if not isinstance(payload, dict) or payload.get("tool_name") not in shells:
        return None, None
    args = payload.get("tool_input")
    if isinstance(args, str):
        args = json.loads(args)
    if not isinstance(args, dict):
        return None, None
    command = args.get("command") if "command" in args else args.get("cmd")
    if isinstance(command, list):
        command = " ".join(str(part) for part in command)
    return (command, args) if isinstance(command, str) else (None, None)


def broad_stop(command):
    """Recognize name-based cleanup in simple commands without mistaking quoted examples for commands."""
    if "pkill" not in command and "killall" not in command:
        return False
    import shlex
    # Keep newlines as command boundaries. Quoted text remains one argument.
    lexer = shlex.shlex(HEREDOC.sub("", command).replace("\\\n", ""), posix=True, punctuation_chars=";&|()\n")
    lexer.whitespace = " \t\r"
    lexer.whitespace_split = True
    lexer.commenters = ""
    start, shell = True, False
    for word in lexer:
        if word and not word.strip(";&|()\n"):
            start, shell = True, False
        elif shell:
            if word.startswith("-") and "c" in word:
                if broad_stop(next(lexer, "")):
                    return True
                shell = False
            elif not word.startswith("-"):
                shell = False
        elif start:
            name = os.path.basename(word)
            if name in ("pkill", "killall"):
                if next(lexer, "") not in ("--version", "--help", "-V", "-0", "--signal=0"):
                    return True
            shell = name in ("sh", "bash", "dash", "zsh")
            start = (name in ("command", "exec", "sudo", "env", "nohup", "then", "else", "do", "if", "!", "{")
                     or bool(re.match(r"^[A-Za-z_]\w*=", word)))
    return False


def verdict(payload, shells, background_field=None):
    """The command a hook payload would run, judged: "wait", "cleanup" or "unread" to turn it back, "" to allow.
    shells: the tool names that run a shell command; background_field: the tool_input field that says it already
    runs in the background (where waiting is free; a commit over an unread test is not)."""
    command, args = command_of(payload, shells)
    if command is None:
        return ""
    handed = os.environ.get("COLONY_HAND")
    if handed or payload.get("agent_id") or payload.get("subagent") or "/subagents/" in (payload.get("transcript_path") or ""):
        if broad_stop(command):
            return "cleanup"
        if handed:
            return ""  # a standalone helper uses its own waiting and pause protocol
    if commits_unread(command):
        return "unread"
    return "wait" if not (background_field and args.get(background_field) is True) and waits(command) else ""


def project_of(payload):
    """The project whose console this agent runs in: COLONY_PROJECT, else the nearest folder with a .board."""
    from pathlib import Path
    mine = os.environ.get("COLONY_PROJECT")
    here = Path(payload.get("cwd") or ".")
    return Path(mine) if mine and (Path(mine) / ".board").is_dir() else next(
        (d for d in (here, *here.parents) if (d / ".board").is_dir()), None)


def mark(payload, shells):
    """Set the waiting-on-mail mark when the command checks the project's mail; take it away on any other shell
    command. A helper handed to another program is not the lead and leaves it alone."""
    if os.environ.get("COLONY_HAND") or not isinstance(payload, dict):
        return
    command, _ = command_of(payload, shells)
    if command is None:
        return
    root = project_of(payload)
    if root is None:
        return
    stamp = root / ".board" / WAITING
    if MAIL_CHECK.search(HEREDOC.sub("", command)):
        import time
        stamp.write_text(f"{time.time():.0f}\n")
    elif stamp.exists():
        stamp.unlink(missing_ok=True)


def pause_word(payload):
    """The safe pause's word for this agent, once: the text colony left in its project (usage.tell), the first time
    a shell command meets it; else None."""
    if os.environ.get("COLONY_HAND") or not isinstance(payload, dict):
        return None
    root = project_of(payload)
    if root is None or not (root / ".board" / "winding.json").is_file():
        return None
    word = json.loads((root / ".board" / "winding.json").read_text())
    told = root / ".board" / "winding.told"
    if told.is_file() and told.read_text().strip() == word.get("id"):
        return None
    told.write_text(str(word.get("id")))
    return word.get("text") or None


def hook(console, stdin=None, stdout=None):
    """The PreToolUse hook: reads the program's payload, prints its deny when the command waits by sleeping or
    commits after a piped test run, or once, when colony has paused the project at a usage limit. A handed helper's
    command takes in what its agent told it meanwhile (hand.hear). Any error lets the command through."""
    stdin, stdout = stdin or sys.stdin, stdout or sys.stdout
    out = ""
    try:
        from .providers import get
        provider = get(console, strict=True)
        payload = json.loads(stdin.read() or "null")
        why = verdict(payload, provider.SHELL_TOOLS, provider.SHELL_BACKGROUND)
        try:
            mark(payload, provider.SHELL_TOOLS)
        except (OSError, ValueError):
            pass
        try:
            pause = pause_word(payload) if isinstance(payload, dict) and payload.get("tool_name") in provider.SHELL_TOOLS else None
        except (OSError, ValueError):
            pause = None
        if pause:
            out = json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                                     "permissionDecisionReason": pause}})
        elif why:
            out = json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                                     "permissionDecisionReason": CLEANUP if why == "cleanup" else UNREAD if why == "unread"
                                                     else provider.WAIT_FREE}})
        else:
            out = "{}" if provider.HOOK_NEEDS_JSON else ""
            if os.environ.get("COLONY_HAND") and isinstance(payload, dict):
                from . import hand
                line = hand.hear(payload)
                if line:
                    out = json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "additionalContext": line}})
    except Exception:
        out = "{}" if console == "codex" else ""     # PROVIDER: Codex's hooks answer in JSON, as its others do
    if out:
        print(out, file=stdout, flush=True)
    return 0
