"""A helper's conversation kept to a useful size (R205): compacted at a clean moment, and not resumed once large.

The person's shape (Nov 28): a size arms it, a clean moment fires it, never mid-step, where the immediate framing
would fold into a general summary; automatic, not resting on the helper following an instruction.

- Colony's tier helpers are written with a compaction size (WINDOW, providers' write_helpers), so Claude Code starts
  asking to compact them near ARM rather than near its 1M limit. Its PreCompact hook is asked at every step from
  there on (checked live, Nov 28: exit 2 holds it, the helper carries on, and the next step asks again).
- moment() lets a compaction through only at a clean moment: just after a commit, a passing test run, a write to its
  notes file, or as a new round from the lead begins; past CEILING always, well clear of the program's own limit,
  where a compaction can't be held. Its summary is told what to keep word for word (summary_guide).
- resume_guard() turns back resuming a finished helper past RESUME_MAX: every step of its next round would carry its
  whole conversation; a fresh helper starts from its report, branch and findings instead. One still at work can
  always be messaged.

Every decision is logged (log()), so a week's reading can look at what followed a few of them. Any doubt lets the
compaction or the message through: these run inside the program's own loop.
"""
import json
import os
import re
import time
from pathlib import Path

WINDOW = 400_000            # the compaction size colony's tier helpers are written with: asks start near ARM (Nov 28:
                            # at 100k and 200k, the first ask came at 55k and 147k)
ARM = 350_000               # below this, a compaction waits
CEILING = 750_000           # past this, it always goes ahead
RESUME_MAX = 250_000        # a finished helper past this starts its next round fresh
AGAIN = 30 * 60             # unless its lead sends the same helper a message again this soon after one turned back: a
                            # round whose value is the helper's own memory (an interview, a debrief) can't start fresh
TAIL = 3_000_000            # bytes of a transcript read from its end: enough for its last steps

COMMIT = re.compile(r"\bgit\s+(?:-C\s+\S+\s+)?commit\b")
TESTS = re.compile(r"\bpytest\b|\bunittest\b|\btests?/run\.py\b|\bcheck\.py\b|\b(?:npm|yarn|pnpm|bun)\s+(?:run\s+)?test\b"
                   r"|\bcargo\s+test\b|\bgo\s+test\b|\bvitest\b|\bjest\b|suite")
PASSED = re.compile(r"\b\d+ passed\b|^OK\b|\bOK$|\bexit 0\b|\ball (?:tests )?pass(?:ed)?\b", re.I | re.M)
FAILED = re.compile(r"\b[1-9]\d* (?:failed|errors?)\b|\bFAILED\b|\bFAIL\b|Traceback|\bexit [1-9]\d*\b"
                    r"|failures=[1-9]|errors=[1-9]")
NOTES = re.compile(r"notes|findings|handoff|hand-off|progress", re.I)
UNCOMMITTED = re.compile(r"nothing to commit|^error:|^fatal:|hook failed", re.I | re.M)
QUIET = ("<system-reminder>", "<task-notification>", "[SYSTEM", "[Image")


def _entries(path, tail=TAIL):
    """The transcript's last lines, parsed: [{...}], oldest first."""
    with open(path, "rb") as f:
        f.seek(0, os.SEEK_END)
        end = f.tell()
        f.seek(max(0, end - tail))
        raw = f.read().decode("utf-8", "replace").split("\n")
    out = []
    for line in raw[1 if end > tail else 0:]:
        try:
            out.append(json.loads(line))
        except ValueError:
            pass
    return out


def _text(content):
    if isinstance(content, str):
        return content
    return " ".join(x.get("text", "") for x in content or [] if isinstance(x, dict) and x.get("type") == "text")


def size(entries):
    """The conversation's size at its latest step: what its last request sent."""
    for d in reversed(entries):
        u = (d.get("message") or {}).get("usage") if d.get("type") == "assistant" else None
        if u:
            n = (u.get("input_tokens") or 0) + (u.get("cache_read_input_tokens") or 0) + (u.get("cache_creation_input_tokens") or 0)
            if n:
                return n
    return 0


def _last(entries):
    """(the latest tool call if finished and still current, whether the lead spoke after the helper's last step)."""
    results, call, lead = {}, None, False
    for d in entries:
        content = (d.get("message") or {}).get("content")
        if d.get("type") == "user":
            if isinstance(content, list):
                for x in content:
                    if isinstance(x, dict) and x.get("type") == "tool_result":
                        body = x.get("content")
                        results[x.get("tool_use_id")] = (body if isinstance(body, str) else _text(body), bool(x.get("is_error")))
            text = _text(content).strip()
            if text and not text.startswith(QUIET) and not d.get("isCompactSummary"):
                lead = True
        elif d.get("type") == "assistant":
            lead = False
            # Dec 10: a commit still counted as "just committed" after the helper began framing a migration.
            if _text(content).strip():
                call = None
            for x in content or []:
                if isinstance(x, dict) and x.get("type") == "tool_use":
                    call = x
    if call and call.get("id") in results:
        body, error = results[call["id"]]
        return dict(name=call.get("name"), input=call.get("input") or {}, result=body or "", error=error), lead
    return None, lead


def decide(entries):
    """(go ahead, why, size): whether a compaction asked for now falls at a clean moment."""
    n = size(entries)
    if n < ARM:
        return False, f"under {ARM // 1000}k", n
    if n >= CEILING:
        return True, f"past {CEILING // 1000}k", n
    call, lead = _last(entries)
    if lead:
        return True, "a new round from the lead begins", n
    if not call:
        return False, "mid-step", n
    name, inp, body = call["name"], call["input"], call["result"]
    command = inp.get("command") or ""
    if name == "Bash" and COMMIT.search(command) and not call["error"] and not UNCOMMITTED.search(body):
        return True, "just committed", n
    if name == "Bash" and TESTS.search(command) and not call["error"] and PASSED.search(body[-2000:]) \
            and not FAILED.search(body[-2000:]):
        return True, "a test run just passed", n
    written = inp.get("file_path") or ""
    if name in ("Write", "Edit") and (NOTES.search(Path(written).name) or "/worknotes/" in written) and not call["error"]:
        return True, "just wrote its notes", n
    return False, "mid-step (last: " + (name or "?") + ")", n


def summary_guide(path):
    return ("This is a helper's conversation, compacted at a clean moment in its task; it carries on after this. In "
            "the summary keep word for word: the task and hard rules of its brief (or the brief's path), and the "
            "lead's latest messages and decisions. Keep exactly: the branch, the worktree paths and the last commit; "
            "files changed and not yet committed; jobs still running and their log paths; the commands that check "
            "the work and their last results, including tests shown to fail on the base as well; open hypotheses, "
            "and what was ruled out and on what evidence; findings still owed in its report; what it learned about "
            "the environment. Name its notes file if it keeps one, and this transcript, " + str(path) +
            ", where anything else can be looked up.")


HOLD = ("Colony holds this compaction for a clean moment ({why}, {k}k tokens): it goes ahead just after a commit, a "
        "passing test run or a write to your notes file. Carry on.")


def helper_transcript(payload):
    """A helper's own transcript, from its PreCompact or other hook's payload (the parent's transcript and its id)."""
    parent, agent = payload.get("transcript_path"), payload.get("agent_id")
    if not parent or not agent:
        return None
    p = Path(parent)
    return p.parent / p.stem / "subagents" / f"agent-{agent}.jsonl"


def log(rec, home=None):
    try:
        if home is None:
            from . import board
            home = board.home()
        with open(Path(home) / "compactions.jsonl", "a") as f:
            f.write(json.dumps(dict(rec, at=round(time.time(), 1))) + "\n")
    except OSError:
        pass


def moment_hook(payload, home=None):
    """A helper's PreCompact: (exit code, stdout, stderr). 2 holds it; 0 lets it through, with the summary's guide."""
    try:
        path = helper_transcript(payload)
        if not path or not path.exists():
            return 0, "", ""
        go, why, n = decide(_entries(path))
        log(dict(kind="compaction", agent=payload.get("agent_id"), type=payload.get("agent_type"),
                 cwd=payload.get("cwd"), tokens=n, go=go, why=why, trigger=payload.get("trigger")), home)
        if go:
            return 0, summary_guide(path), ""
        return 2, "", HOLD.format(why=why, k=n // 1000)
    except Exception:
        return 0, "", ""


def resume_guard(payload, home=None):
    """For a message to a helper: the reason to turn it back (it has handed in and is past RESUME_MAX), else None."""
    if (payload.get("tool_name") or "") != "SendMessage":
        return None
    to = str((payload.get("tool_input") or {}).get("to") or "").strip()
    parent = payload.get("transcript_path")
    if not to or not parent:
        return None
    folder = Path(parent).parent / Path(parent).stem / "subagents"
    path = folder / f"agent-{to}.jsonl"
    if not path.exists():
        named = [m for m in folder.glob("agent-*.meta.json") if _meta(m).get("name") == to]
        if len(named) != 1:
            return None
        path = named[0].with_name(named[0].name.replace(".meta.json", ".jsonl"))
    meta = _meta(path.with_name(path.name.replace(".jsonl", ".meta.json")))
    if not meta.get("finished") or not path.exists():
        return None
    n = size(_entries(path))
    if n <= RESUME_MAX:
        return None
    kind = meta.get("agentType") or "helper"
    if _turned_back(to, home):
        log(dict(kind="resume", agent=to, type=kind, cwd=payload.get("cwd"), tokens=n, go=True, why="sent again"), home)
        return None
    log(dict(kind="resume", agent=to, type=kind, cwd=payload.get("cwd"), tokens=n, go=False, why="finished and large"), home)
    return (f"This helper ({kind}) handed in at {n // 1000}k tokens. Resumed, it carries all of that into every step "
            f"of the next round. Start the next round fresh instead: a {kind} helper given its report, its branch "
            "and worktree, the new findings or request, and its notes file if it kept one. Only where the round "
            "needs what this helper alone remembers (questions about its own session, a debrief), send it again: "
            f"it goes through, at that cost. (Colony turns back resuming a finished helper past {RESUME_MAX // 1000}k "
            "once; one still at work can always be messaged.)")


def _turned_back(agent, home=None, now=None):
    """Whether a message to this helper was turned back within AGAIN: the log's last few hundred lines."""
    now = time.time() if now is None else now
    try:
        if home is None:
            from . import board
            home = board.home()
        with open(Path(home) / "compactions.jsonl", "rb") as f:
            f.seek(0, os.SEEK_END)
            f.seek(max(0, f.tell() - 200_000))
            lines = f.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return False
    for line in reversed(lines):
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if r.get("kind") == "resume" and r.get("agent") == agent:
            return r.get("go") is False and now - (r.get("at") or 0) < AGAIN
    return False


def _meta(path):
    try:
        return json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return {}


def resume_hook(console, stdin, stdout):
    """PreToolUse on SendMessage: denies resuming a large finished helper; any doubt lets it through."""
    out = ""
    try:
        why = resume_guard(json.loads(stdin.read() or "null") or {})
        if why:
            out = json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                                     "permissionDecisionReason": why}})
    except Exception:
        out = ""
    if out:
        print(out, file=stdout, flush=True)
    return 0
