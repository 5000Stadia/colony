"""Chat: a console's conversation as the person and the agent had it, each turn's work folded under it. Read from the
transcript the session's hooks recorded, so it costs nothing and the console itself is untouched; what the person sends
goes into the console as Message does."""
import json
import hashlib
import time
import os
import re
import threading
from pathlib import Path
from .jsonl import read_line

TAIL = 40_000_000          # bytes from the transcript's end, first read: many turns, never a whole long session
BIG = 300_000              # a line this long is a picture or a long tool output, never shown: not read
KEEP = 30_000              # entries kept
_seen, _lock = {}, threading.Lock()


def _tail(path, keep, limit=TAIL):
    """The transcript's last entries, whole lines only, each as `keep` leaves it (what its program's readers read of
    it; None: not kept). Read once, then only what was added since (a page asks every few seconds); a transcript
    started again, or rewritten, is read afresh. Kept for every project for as long as the board runs, so kept lean,
    and read a line at a time: whole entries, 40 MB at a time, held over half a GB and took the board to 4 GB as every
    console reloaded at once (2026-10-28)."""
    try:
        size = os.path.getsize(path)
    except OSError:
        return []
    with _lock:
        c, rest = _seen.get(str(path)), b""
        try:
            with open(path, "rb") as fh:
                if c and c["keep"] is keep and size >= c["end"]:
                    fh.seek(c["end"] - c["mark_size"])
                    if hashlib.sha256(fh.read(c["mark_size"])).digest() != c["mark"]:
                        c = None                      # not the file it was: read it afresh
                else:
                    c = None
                if not c:
                    c = {"end": max(0, size - limit), "mark": hashlib.sha256(b"").digest(),
                         "mark_size": 0, "entries": [], "keep": keep}
                    fh.seek(c["end"])
                    if c["end"]:
                        c["discard"] = True           # the first is cut mid-line
                fh.seek(c["end"])
                while True:
                    line, complete = read_line(fh, BIG)
                    if line == b"":
                        break
                    discard = c.get("discard") or line is None
                    if not complete and not discard:
                        rest = line.strip()           # a small unfinished row can still be shown provisionally
                        break
                    c["end"] = end = fh.tell()
                    fh.seek(max(0, end - 64))
                    c["mark_size"] = min(64, end)
                    c["mark"] = hashlib.sha256(fh.read(c["mark_size"])).digest()
                    fh.seek(end)
                    c["discard"] = not complete
                    if discard:
                        if not complete:
                            break                     # resume discarding this giant row when more bytes arrive
                        continue
                    try:
                        e = keep(json.loads(line))
                    except (ValueError, AttributeError, TypeError):
                        continue
                    if e is not None:
                        c["entries"].append(e)
                        if len(c["entries"]) > 2 * KEEP:
                            del c["entries"][:-KEEP]
        except OSError:
            return []
        del c["entries"][:-KEEP]
        _seen[str(path)] = c
        try:
            e = keep(json.loads(rest)) if rest and len(rest) <= BIG else None
        except (ValueError, AttributeError, TypeError):
            e = None
        return list(c["entries"]) + ([e] if e is not None else [])


BACK = 400_000_000          # bytes from a transcript's end read at most to reach a turn further back than the chat's
_back, _BACK_KEPT = {}, 4    # what was read back, by (transcript, turn): a transcript only grows, so it stays true


def from_turn(provider_key, path, at, before=None):
    """A conversation's turns from turn `at` on, where the chat's own read (its last TAIL bytes and KEEP entries) stops
    short of it: the line keeps a reply for as long as it waits to be heard, and a busy project's transcript passes
    40 MB in hours (flowSmith's, 282 MB on Dec 10), so following a part said that morning went nowhere. Read back from
    the end, twice as far each time, to BACK; with `before`, only the turns that start before that time (where the
    chat's own read takes over). [] where `at` isn't found."""
    readers = {"claude": (_claude_keep, claude_events), "codex": (_codex_keep, codex_events)}
    if provider_key not in readers:
        return []
    keep, read = readers[provider_key]
    key = (str(path), at, before)
    if key in _back:
        return _back[key]
    try:
        size = os.path.getsize(path)
    except OSError:
        return []
    began = _began(path)
    if began and began > at:                              # it began after that turn: not in it, and nothing read
        return []
    span, found = TAIL * 2, []
    while True:
        start = max(0, size - span)
        got = turns(read(path, _window(path, keep, start, size)))
        i = next((i for i, t in enumerate(got) if t["at"] == at), None)
        if i is not None:
            found = [t for t in got[i:] if not before or (t["from"] and t["at"] < before)]
            break
        if not start or span >= BACK or (got and got[0]["at"] < at):
            break                                         # read past its time, or the whole file: it isn't here
        span *= 2
    with _lock:
        _back[key] = found
        while len(_back) > _BACK_KEPT:
            _back.pop(next(iter(_back)))
    return found


def _began(path):
    """The time of a transcript's first entry that has one ("" for none in its first lines)."""
    try:
        with open(path, "rb") as fh:
            for _ in range(20):
                line, complete = read_line(fh, BIG)
                if line == b"":
                    break
                try:
                    at = json.loads(line).get("timestamp") if line and complete else None
                except (ValueError, AttributeError):
                    at = None
                if isinstance(at, str) and at:
                    return at
    except OSError:
        pass
    return ""


def _window(path, keep, start, end):
    """A transcript's whole lines from byte `start` to `end`, each as `keep` leaves it; read once, nothing cached."""
    out = []
    try:
        with open(path, "rb") as fh:
            fh.seek(start)
            skip = start > 0                              # the first is cut mid-line
            while fh.tell() < end:
                line, complete = read_line(fh, BIG)
                if line == b"" or not complete and not skip and line is not None:
                    break
                if skip or line is None:
                    skip = not complete
                    continue
                try:
                    e = keep(json.loads(line))
                except (ValueError, AttributeError, TypeError):
                    continue
                if e is not None:
                    out.append(e)
    except OSError:
        return []
    return out


def forget(path):
    """A file no longer read (the line's copy of the lines a transcript gained, read once): what was kept of it goes."""
    with _lock:
        _seen.pop(str(path), None)


SHORT = 400                # a tool's argument, kept this long: a step's line, a task's name


def _claude_keep(e):
    """PROVIDER: what of a Claude Code transcript entry claude_events and background read: the person's and agent's
    words, each tool's name, id and short arguments, the start of its result (a helper "Async agent launched"),
    queued and attached messages, and the flags they check. Not its request records, file snapshots, pictures, tool
    output or hidden thinking (only "updates" thinking is shown); of its usage, only the total it carried."""
    kind = e.get("type")
    if kind not in ("user", "assistant", "queue-operation", "attachment") and not e.get("isCompactSummary"):
        return None
    out = {k: e[k] for k in ("type", "timestamp", "isMeta", "isSidechain", "isCompactSummary", "thinkingDisplay",
                             "operation", "content") if k in e}
    if kind == "attachment":
        a = e.get("attachment") or {}
        out["attachment"] = {k: a[k] for k in ("type", "prompt") if k in a}
    content = (e.get("message") or {}).get("content")
    if isinstance(content, list):
        kept = []
        for c in content:
            if not isinstance(c, dict):
                continue
            t = c.get("type")
            if t == "text":
                kept.append(c)
            elif t == "thinking":
                kept.append({"type": t, "thinking": c.get("thinking", "")} if e.get("thinkingDisplay") == "updates"
                            else {"type": t})
            elif t == "tool_use":
                inp = c.get("input") if isinstance(c.get("input"), dict) else {}
                kept.append({"type": t, "id": c.get("id"), "name": c.get("name"), "input": {
                    k: v[:SHORT] if isinstance(v, str) else v for k, v in inp.items() if isinstance(v, (str, bool, int, float))}})
            elif t == "tool_result":
                said = c.get("content")
                said = said if isinstance(said, str) else " ".join(x.get("text", "") for x in said or [] if isinstance(x, dict))
                kept.append({"type": t, "tool_use_id": c.get("tool_use_id"), "content": said[:64]})
        content = kept
    if "message" in e:
        out["message"] = {"content": content}
    if kind == "assistant" and isinstance(use := (e.get("message") or {}).get("usage"), dict):
        out["used"] = sum(use.get(k) or 0 for k in CONTEXT_PARTS)      # what the request carried: contexts() reads it
    return out


# what a Claude request's usage counts toward its context, as colony's context reading and the status line add it
CONTEXT_PARTS = ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens", "output_tokens")


CODEX_READ = {"message", "custom_tool_call", "function_call", "custom_tool_call_output", "function_call_output",
              "agent_message", "item_completed", "token_count"}


def _codex_results(out):
    """Read native result envelopes once; retain session outcomes, never command stdout."""
    blocks = [b.get("text", "") for b in out if isinstance(b, dict)] if isinstance(out, list) else [str(out or "")]
    for block in blocks:
        try:
            result = json.loads(block)
        except (ValueError, TypeError):
            continue
        for item in result if isinstance(result, list) else [result]:
            if isinstance(item, dict) and "status" in item and "value" in item:
                item = item["value"]                 # Promise.allSettled preserves result order
            if isinstance(item, dict) and ("chunk_id" in item or "wall_time_seconds" in item):
                yield {k: item[k] for k in ("session_id", "exit_code") if k in item}


def _codex_call(p):
    """The displayed step and ordered shell-call metadata, extracted before discarding large arguments."""
    raw = p.get("input") or p.get("arguments") or ""
    cmd = re.search(r'cmd:\s*"((?:[^"\\]|\\.)*)"', raw) or re.search(r'"cmd"\s*:\s*"((?:[^"\\]|\\.)*)"', raw)
    step = None if cmd and NEEDS_YOU.match(cmd[1]) else _step(
        p.get("name", "tool"), cmd[1].replace("\\n", " ") if cmd else raw)
    said = "exec_command " + raw if p.get("name") == "exec_command" else raw
    tools = ([("exec_command", raw)] if said.startswith("exec_command {") else
             re.findall(r"\b(exec_command|write_stdin)\s*\(\s*(\{[^}]*\})?", said))
    commands = []
    for tool, args in tools:
        match = re.search(r'''["']?\bcmd["']?\s*:\s*("(?:[^"\\]|\\.)*")''', args or "")
        try:
            what = json.loads(match[1]).strip()[:SHORT] if match else ""
        except ValueError:
            what = ""
        commands.append((tool, what))
    cell = re.search(r'"cell_id"\s*:\s*"?(\w+)', raw) if p.get("name") == "wait" else None
    return dict(type=p["type"], call_id=p.get("call_id"), step=step, tools=commands,
                polled=re.findall(r'''write_stdin\s*\(\s*\{[^}]*?["']?session_id["']?\s*:\s*(\d+)''', said),
                cell_id=cell[1] if cell else None)


def _codex_keep(e):
    """PROVIDER: what of a Codex rollout entry codex_events and codex_background read: a compaction, the messages,
    tool calls and their results, helpers' reports and finished commands (without their output), and each request's
    total tokens and window. Not its reasoning or the rest."""
    p = e.get("payload") if isinstance(e.get("payload"), dict) else {}
    if e.get("type") == "compacted":
        return {"type": "compacted", "timestamp": e.get("timestamp", "")}
    if p.get("type") not in CODEX_READ:
        return None
    if p["type"] in ("custom_tool_call", "function_call"):
        p = _codex_call(p)
    elif p["type"] in ("custom_tool_call_output", "function_call_output"):
        output = p.get("output")
        first = output if isinstance(output, str) else next(
            (b.get("text", "") for b in output or [] if isinstance(b, dict)), "")
        cell = re.match(r"Script running with cell ID (\w+)", first)
        p = dict(type=p["type"], call_id=p.get("call_id"), results=list(_codex_results(output)),
                 cell_id=cell[1] if cell else None)
    elif p["type"] == "message":
        p = {"type": p["type"], "role": p.get("role"), "content": [
            {"type": c["type"], "text": c.get("text", "")} for c in p.get("content") or []
            if isinstance(c, dict) and c.get("type") in ("input_text", "output_text")]}
    elif p["type"] == "agent_message":
        text = "\n".join(c.get("text", "") for c in p.get("content") or [] if isinstance(c, dict))
        sender = re.search(r"Sender: (\S+)", text)
        p = dict(type=p["type"], reported="FINAL_ANSWER" in text, sender=sender[1] if sender else "")
    elif p["type"] == "token_count":
        info = p.get("info") if isinstance(p.get("info"), dict) else {}
        used = (info.get("last_token_usage") or {}).get("total_tokens")
        if not isinstance(used, int):
            return None                                  # a usage-limit reading only: no request in it
        p = dict(type="token_count", used=used, window=info.get("model_context_window"))
    elif p["type"] == "item_completed":
        item = p.get("item") or {}
        p = {"type": p["type"], "started_at_ms": p.get("started_at_ms"), "item": {
            k: item[k] for k in ("type", "process_id", "duration", "status", "exit_code") if k in item}}
        p["item"]["command"] = [(item.get("command") or [""])[-1][:SHORT]]
    return {"type": e.get("type"), "timestamp": e.get("timestamp", ""), "payload": p}


# PROVIDER: Claude Code takes a long message typed into it as a paste, and keeps it wrapped in its transcript.
PASTED = re.compile(r'<pasted_content id="[^"]*">\n?(.*?)\n?</pasted_content(?: id="[^"]*")?>', re.S)


def _typed(text):
    """What was typed or sent, unwrapped from the program's paste marker: the person's words, not a notice of its own
    (notices start "<", and so did a long message, which the chat then never showed and left queued)."""
    return PASTED.sub(lambda m: m.group(1), text) if isinstance(text, str) else text


# a compaction command typed into the console, colony's own focus with it: the compaction's note marks it in Chat
COMPACT = re.compile(r"^\s*/compact(?:\s|$)")


def _said(text):
    """A message into the console that Chat shows: not the program's notices (they start "<"), not a compaction command."""
    return isinstance(text, str) and bool(text.strip()) and not text.lstrip().startswith("<") and not COMPACT.match(text)


def _who(text):
    """Who a message into the console came from: colony's own notices start [colony]."""
    return "colony" if text.lstrip().startswith("[colony]") else "you"


def _step(name, arg):
    arg = (arg or "").strip().splitlines()[0][:120] if (arg or "").strip() else ""
    return f"{name}({arg})" if arg else name


def claude_events(path, entries=None):
    """PROVIDER: Claude Code's transcript: the person's messages, the agent's prose, one step per tool it ran (its end
    as the chat reads it, or the entries given)."""
    out, queued = [], []
    for e in (_tail(path, _claude_keep) if entries is None else entries):
        if e.get("isMeta") or e.get("isSidechain"):
            continue
        at, content = e.get("timestamp", ""), (e.get("message") or {}).get("content")
        # sent mid-turn: queued at once, then taken up within the turn (or as the next one, a user entry then)
        if e.get("type") == "queue-operation":
            sent = _typed(e.get("content"))
            if e.get("operation") == "enqueue" and isinstance(sent, str) and not sent.lstrip().startswith("<"):
                queued.append(sent)
            elif e.get("operation") == "remove" and sent in queued:
                queued.remove(sent)
            elif e.get("operation") == "dequeue" and queued:
                queued.pop(0)                             # the oldest, taken up as the next turn
            elif e.get("operation") == "popAll":
                queued.clear()                            # taken back into the box (to edit, or reorder)
            continue
        if e.get("type") == "attachment":
            a = e.get("attachment") or {}
            sent = _typed(a.get("prompt"))
            if a.get("type") == "queued_command" and _said(sent):
                out.append((_who(sent), sent.strip(), at))
            continue
        if e.get("isCompactSummary"):
            out.append(("compact", "", at))
            continue
        if e.get("type") == "user":
            text = content if isinstance(content, str) else "\n".join(
                c.get("text", "") for c in content or [] if isinstance(c, dict) and c.get("type") == "text")
            text = _typed(text).strip()
            if _said(text) and not text.startswith("Caveat:"):
                out.append((_who(text), text, at))
        elif e.get("type") == "assistant" and isinstance(content, list):
            for c in content:
                if not isinstance(c, dict):
                    continue
                if c.get("type") == "text" and c.get("text", "").strip():
                    out.append(("say", c["text"].strip(), at))
                # PROVIDER: Claude Code shows the person updates on its work in the console (thinkingDisplay "updates"),
                # kept as thinking: a response may hold only these, so they are what was said to the person
                elif c.get("type") == "thinking" and e.get("thinkingDisplay") == "updates" and (c.get("thinking") or "").strip():
                    out.append(("say", c["thinking"].strip(), at))
                elif c.get("type") == "tool_use" and not NEEDS_YOU.match(str((c.get("input") or {}).get("command") or "")):
                    inp = c.get("input") or {}
                    arg = inp.get("description") or inp.get("command") or inp.get("file_path") or inp.get("pattern") \
                        or inp.get("prompt") or next((v for v in inp.values() if isinstance(v, str)), "")
                    out.append(("step", _step(c.get("name", "tool"), arg), at))
    return out + [("queued", q.strip(), "") for q in queued if _said(q)]   # a compaction command, held to keep the order


# `colony needs-you "the question"`: the agent telling the board its turn asks the person; plumbing, never shown as
# work (the question is the turn's last words, shown as its own)
NEEDS_YOU = re.compile(r"^\s*(?:\S*/)?colony\s+needs-you(?:\s.*)?$", re.S)


def codex_events(path, entries=None):
    """PROVIDER: a Codex rollout: the person's messages, the agent's prose, one step per tool call, its helpers' reports
    (its end as the chat reads it, or the entries given)."""
    out = []
    for e in (_tail(path, _codex_keep) if entries is None else entries):
        p = e.get("payload") if isinstance(e.get("payload"), dict) else {}
        at, kind = e.get("timestamp", ""), p.get("type")
        if e.get("type") == "compacted":
            out.append(("compact", "", at))
        if e.get("type") != "response_item":
            continue
        if kind == "message" and p.get("role") in ("user", "assistant"):
            text = "\n".join(c.get("text", "") for c in p.get("content") or []
                             if isinstance(c, dict) and c.get("type") in ("input_text", "output_text"))
            text = _typed(text).strip()
            if not text:
                continue
            if p["role"] == "assistant":
                out.append(("say", text, at))
            elif _said(text) and not text.startswith("# AGENTS.md"):
                out.append((_who(text), text, at))
        elif kind in ("custom_tool_call", "function_call"):
            if p["step"] is not None:
                out.append(("step", p["step"], at))
        elif kind == "agent_message" and p["reported"]:
            out.append(("step", f"helper {p['sender']} reported", at))
    return out


def claude_contexts(path):
    """PROVIDER: what each of the agent's own requests carried in context, from Claude Code's transcript: [(at,
    tokens, window)], oldest first; it writes no window (None)."""
    return [(e.get("timestamp", ""), e["used"], None) for e in _tail(path, _claude_keep)
            if "used" in e and e["used"] and not e.get("isSidechain") and not e.get("isMeta")]


def codex_contexts(path):
    """PROVIDER: the same from a Codex rollout's token counts, each with the model's window."""
    return [(e.get("timestamp", ""), p["used"], p.get("window")) for e in _tail(path, _codex_keep)
            if (p := e.get("payload") or {}).get("type") == "token_count" and p["used"]]


def contexts(provider_key, path):
    """What each request carried in context, as its own program recorded it (Provider.contexts): arithmetic on the
    transcript, nothing spent; none from a program colony doesn't know."""
    from . import providers
    if not path or not Path(path).exists() or provider_key not in providers.PROVIDERS:
        return []
    return providers.PROVIDERS[provider_key].contexts(path)


def turn_contexts(turns, marks):
    """Each turn's context as it ended: the last request it made, by the times of the turns around it ({index:
    (tokens, window)}). A turn not yet given a time (queued) ends where the next timed one starts."""
    starts = [t["at"] if t["at"] and not t["at"].startswith("q") else None for t in turns]
    out, m = {}, 0
    for i, start in enumerate(starts):
        end = next((s for s in starts[i + 1:] if s), None)
        last = None
        while m < len(marks) and (end is None or marks[m][0] < end):
            if start is None or marks[m][0] >= start:
                last = marks[m]
            m += 1
        if last:
            out[i] = last[1:]
    return out


def events(provider_key, path):
    """A conversation as its own program records it (Provider.events); none from a program colony doesn't know."""
    from . import providers
    if not path or not Path(path).exists() or provider_key not in providers.PROVIDERS:
        return []
    return providers.PROVIDERS[provider_key].events(path)


# A refresh can be interrupted. Its answer may follow another prompt, or the reader
# may start after the request. Only the agent's own envelope identifies it then.
CARRY_START = re.compile(r'^\s*<colony-carry id="[0-9a-f]{16}"')


def turns(evs):
    """The conversation as turns: what started each (the person's message, colony's, or a compaction), then what the
    agent did, in order: its prose, and its steps between."""
    out = []
    for kind, text, at in evs:
        if kind in ("you", "colony", "compact", "queued"):
            out.append({"from": kind, "text": text, "at": at or f"q{len(out)}", "items": []})
        else:
            if not out:
                out.append({"from": None, "text": "", "at": at, "items": []})
            if kind == "say" and CARRY_START.match(text):
                kind = "carry"  # Keep the part's place so later replies retain their keys.
            out[-1]["items"].append((kind, text))
            out[-1].setdefault("times", []).append(at or out[-1].get("last") or out[-1]["at"])   # each piece's own time
            if at:
                out[-1]["last"] = at                    # when the agent last wrote in it: the reply's own time
    return out


def worked(steps):
    """A run of steps in a line, as the app says it: Ran 6 commands, edited 2 files."""
    kinds = {"command": 0, "read": 0, "edit": 0, "search": 0, "other": 0}
    for s in steps:
        name = s.split("(")[0].lower()
        kinds["command" if name in ("bash", "exec", "exec_command", "shell") else "read" if name == "read"
              else "edit" if name in ("edit", "write", "multiedit", "notebookedit", "apply_patch") else
              "search" if name in ("grep", "glob", "websearch", "webfetch", "toolsearch") else "other"] += 1
    words = {"command": ("ran", "command"), "read": ("read", "file"), "edit": ("edited", "file"),
             "search": ("searched", "time"), "other": ("used", "tool")}
    parts = [f"{words[k][0]} {n} {words[k][1]}{'s' if n != 1 else ''}" for k, n in kinds.items() if n]
    line = ", ".join(parts)
    return line[:1].upper() + line[1:]


def helpers(snap):
    """The helpers a console has at work, off the rows its program lists under the box (Claude Code: "◯ colony-rote
    Check the menu   2m 5s · ↓ 41k tokens", gone once it ends), or as its program says them otherwise (Codex, from
    its thread store): [{name, what, stats}]. PROVIDER: Claude Code's rows."""
    if "helpers" in snap:
        return snap["helpers"]
    out = []
    for a in (snap.get("activity") or {}).get("agents") or []:
        if a["name"] != "main":
            parts = re.split(r"\s{2,}", a["detail"].strip())
            stats = parts.pop() if parts and re.match(r"\d+[hms]\b", parts[-1]) else ""
            out.append({"name": a["name"], "what": " ".join(parts), "stats": stats})
    return out


def running(lines, helping=()):
    """What runs in the background while the agent waits, off its console's footer (Claude Code: "· 1 shell",
    "2 background tasks", "1 local agent"; Codex: "2 background terminals running") and its helpers: a few words, or "".
    PROVIDER: Claude Code's and Codex's footer wording."""
    found = [f"{len(helping)} helper{'s' if len(helping) > 1 else ''}"] if helping else []
    # one count for each kind, the largest seen: the footer's total covers its helpers' rows ("waiting on 5 shells"),
    # each of which was added again ("10 shells, 5 shells, 4 shells", Dec 10)
    most = {}
    for line in lines:
        for n, what in re.findall(r"\b(\d+) (shells?|background tasks?|background terminals?|local agents?|running tasks?)\b", line):
            kind = what[:-1] if what.endswith("s") else what
            most[kind] = max(most.get(kind, 0), int(n))
    found += [f"{n} {kind}{'s' if n != 1 else ''}" for kind, n in most.items()]
    return ", ".join(found) + " running" if found else ""


def background(path):
    """What the agent started in the background, and how each ended: [{id, kind, what, at, state, ended, exit}], oldest
    first. state is running until its notice comes (completed, failed, killed). PROVIDER: Claude Code's transcript:
    a tool run with run_in_background, and the <task-notification> that names its tool-use-id when it stops."""
    started, notices = {}, {}
    for e in _tail(path, _claude_keep) if path and Path(path).exists() else []:
        at = e.get("timestamp", "")
        content = (e.get("message") or {}).get("content")
        if e.get("type") in ("assistant", "user") and isinstance(content, list):
            for c in content:
                if isinstance(c, dict) and c.get("type") == "tool_use":
                    inp = c.get("input") or {}
                    started[c.get("id")] = {"id": c.get("id"), "kind": {"Bash": "Shell", "Agent": "Helper"}.get(c.get("name"), c.get("name", "Task")),
                                            "what": (inp.get("description") or inp.get("command") or inp.get("prompt") or "").strip(),
                                            "at": at, "bg": bool(inp.get("run_in_background"))}
                elif isinstance(c, dict) and c.get("type") == "tool_result" and c.get("tool_use_id") in started:
                    said = c.get("content")
                    said = said if isinstance(said, str) else " ".join(x.get("text", "") for x in said or [] if isinstance(x, dict))
                    if said.startswith("Async agent launched"):          # a helper is in the background by default
                        started[c["tool_use_id"]]["bg"] = True
        texts = [e.get("content")] if e.get("type") == "queue-operation" else \
            [(e.get("attachment") or {}).get("prompt")] if e.get("type") == "attachment" else \
            [content] if isinstance(content, str) else []
        for text in texts:
            if isinstance(text, str) and "<task-notification>" in text:
                use = re.search(r"<tool-use-id>([^<]+)</tool-use-id>", text)
                state = re.search(r"<status>([^<]+)</status>", text)
                code = re.search(r"exit code (\d+)", text)
                if use and use.group(1) not in notices:
                    notices[use.group(1)] = {"state": state.group(1) if state else "completed", "ended": at,
                                             "exit": int(code.group(1)) if code else None}
    out = []
    for uid, s in started.items():
        if s["bg"] or uid in notices:
            n = notices.get(uid) or {"state": "running", "ended": "", "exit": None}
            out.append(dict(s, **n))
    return out



def codex_background(path):
    """What a Codex agent left running in the background, and how each ended, in background()'s form. PROVIDER: Codex's
    rollout, as colony-codex captured it on 0.165. Its end is what counts: the structured item_completed
    CommandExecution, with the command, its outcome and how long it ran, read whether or not its start was seen (a turn
    interrupted before the cell printed anything). A start shows one still running: a tool result (from a code cell, a
    later wait on that cell, or a direct exec_command call) giving a session id and no exit code, the session id being
    the end's process_id. A command that ended without its start being seen is shown when it ran LONG or more: Codex
    gives no sign of which of its commands were left to run, and one that long was work worth seeing."""
    calls, cells, started, ended = {}, {}, {}, {}
    reported = set()

    for e in _tail(path, _codex_keep) if path and Path(path).exists() else []:
        at, pl = e.get("timestamp", ""), e.get("payload") or {}
        kind = pl.get("type")
        if kind in ("custom_tool_call", "function_call"):
            call = cells.get(pl["cell_id"], (at, pl)) if pl["cell_id"] else (at, pl)
            calls[pl.get("call_id")] = call
        elif kind in ("custom_tool_call_output", "function_call_output") and pl.get("call_id") in calls:
            when, call = calls[pl["call_id"]]
            if pl["cell_id"]:
                cells[pl["cell_id"]] = (when, call)
            # the tools it called, in order, against the results it returned, in order: a session from an exec_command
            # is one it started, named by that call's own cmd; where the two don't pair up one for one, sessions it
            # didn't poll are still started, unnamed (colony-codex's review: a guess would name one by another's command)
            tools, res, polled = call["tools"], pl["results"], set(call["polled"])
            # A wrapper can return a native session without spelling out exec_command. Keep its
            # eventual result even for a short run, without guessing which command started it.
            reported.update(str(r["session_id"]) for r in res if r.get("session_id") is not None)
            live = lambda r: r.get("session_id") is not None and r.get("exit_code") is None and str(r["session_id"]) not in started
            if tools and len(tools) == len(res):
                pairs = [(a, r) for (t, a), r in zip(tools, res) if t == "exec_command" and live(r)]
            else:
                execs = [a for t, a in tools if t == "exec_command"]
                fresh = [r for r in res if live(r) and str(r["session_id"]) not in polled][:len(execs)]
                pairs = [(execs[0] if len(execs) == len(fresh) == 1 else "", r) for r in fresh]
            for what, r in pairs:
                sid = str(r["session_id"])
                started[sid] = {"id": "codex-" + sid, "kind": "Shell", "what": what, "at": when, "bg": True}
        elif kind == "item_completed" and (pl.get("item") or {}).get("type") == "CommandExecution":
            item = pl["item"]
            sid = str(item.get("process_id") or "")
            took = (item.get("duration") or {}).get("secs", 0)
            cmd = item.get("command") or []
            began = pl.get("started_at_ms")
            ended.setdefault(sid, {"state": "completed" if item.get("status") == "completed" else "failed", "ended": at,
                                   "exit": item.get("exit_code"), "what": (cmd[-1] if cmd else "").strip(), "took": took,
                                   "began": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(began / 1000)) if began else at})
    out = []
    for sid in dict.fromkeys([*started, *ended]):
        s, n = started.get(sid), ended.get(sid)
        if s is None and sid not in reported and n["took"] < LONG:
            continue                                       # ended at once, its start unseen: not left running
        row = dict(s or {"id": "codex-" + sid, "kind": "Shell", "what": "", "at": n["began"], "bg": True})
        if n:
            row.update(state=n["state"], ended=n["ended"], exit=n["exit"], what=n["what"] or row["what"])
        else:
            row.update(state="running", ended="", exit=None)
        out.append(row)
    return sorted(out, key=lambda r: r["at"])


LONG = 30                     # seconds: a command that ran this long, its start unseen, is shown as one left running
