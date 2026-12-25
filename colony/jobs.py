"""Each helper job's cost and how it turned out (R191), so what rests on it (which model a kind of work starts on, when
to step up, cost per accepted result) is measured rather than estimated.

A job is one helper's run: one a project's agent started on Claude Code (by a tier's name, or a helper of the
project's own), one colony handed to the other program in its place (hand.py), or one a Codex agent spawned. All but
its outcome is read from the programs' own records, so nothing is asked of the agent as it starts one:
- its program, model, effort and tier, from its transcript and its program's records of it;
- the roadmap item it served: the first of the roadmap's R-numbers in its description, else the one its brief names
  most, unless the agent said another;
- its tokens, priced as tokens.py prices them (API prices), and its share of its program's week (pool.holds);
- its time, from the times its transcript's lines were written, in three parts: the model at work; commands
  running; and waiting (its program's own wait tools, a command that only sleeps or loops until something, a stretch
  of over ten minutes with nothing written outside any command). The calls made straight after a wait are its
  waiting's cost: each re-reads the whole conversation (a handed build of Nov 23 spent 3.1 of its 4 hours polling one
  command, 210 times, each reading about 200k tokens);
- each program's week when it began (usage.week_at, else the percent Codex writes into its own transcript).

Its outcome is the agent's word (colony job ID accepted|corrected|redone --by builder|review|live|person): a job left
unsaid is unknown, never taken as accepted.

An item's report shows its helpers' cost and the lead usage linked by nearby commits naming the item. Lead usage
without a commit naming an item is shown separately as project usage.
"""
import bisect
import collections
import fcntl
import json
import re
import os
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path

from . import board, providers

GAP = 600                               # seconds with nothing written, outside any command: a pause (a usage limit, a
                                        # run waiting to be carried on)
DAYS = 7                                # how far back `colony jobs` looks by default
FAR = 60 * 86400                        # how far back an item's jobs, or an id, are looked for
VERDICT_LOCK_WAIT = 1
VERDICT_TRANSCRIPT_LIMIT = 1024 * 1024
BUCKET = 600                            # the agent's own cost is kept by ten minutes, to split among items
PRICED = 4                              # the prices those are kept in: a transcript kept in others is read again
                                        # (2: R203's cache rates by model; 3, Dec 10: Codex counts a replay skipped)
OUTCOMES = ("accepted", "corrected", "redone")
FINDERS = ("builder", "review", "live", "person")
CODEX_WAITS = {"wait", "wait_agent", "sleep"}
CLAUDE_WAITS = {"Monitor"}
WAITING = re.compile(r"^\s*(?:timeout\s+\S+\s+)?(?:sleep\b|until\b|while\b[^\n]*\bsleep\b|flock\b|inotifywait\b)")
ITEM = re.compile(r"\bR(\d+)\b", re.I)


# ---------------------------------------------------------------- where its records are

def _mangled(p):
    return re.sub(r"[^A-Za-z0-9]", "-", str(p))


def _owner(path_or_cwd, roots, mangled=False):
    """The project a folder belongs to: the longest project folder it is or lies inside, or a worktree's repository's;
    with mangled, a Claude Code transcript folder's name, matched the same way."""
    best = None
    for r in roots:
        s = _mangled(r) if mangled else str(r)
        hit = path_or_cwd == s or path_or_cwd.startswith(s + ("-" if mangled else "/"))
        if hit and (best is None or len(str(r)) > len(str(best))):
            best = r
    if best is None and not mangled:
        from . import tokens
        repo = tokens._home_repo(path_or_cwd) if path_or_cwd else None
        if repo:
            return _owner(repo, roots)
    return best


def _roots():
    return [Path(p) for p in board.projects(board.registry())]


def _claude_base():
    return Path(providers.get("claude").config_home()) / "projects"


def _claude_folders(root, roots):
    """Claude Code's transcript folders for a project's sessions: its own folder's and its worktrees'."""
    base, root = _claude_base(), Path(root)
    if not base.is_dir():
        return []
    m = _mangled(root)
    return sorted(d for d in base.glob(m + "*") if d.is_dir() and _owner(d.name, roots, mangled=True) == root)


def _codex_homes():
    homes = [Path(providers.get("codex").config_home())]
    try:
        homes += sorted(board.codex_homes().glob("*"))
    except OSError:
        pass
    return [h for h in homes if (h / "state_5.sqlite").exists()]


def _threads(where, args=(), *, for_verdict=False):
    """Rows of every Codex home's thread store: (home, *columns)."""
    out = []
    for home in _codex_homes():
        try:
            db = sqlite3.connect(f"file:{home / 'state_5.sqlite'}?mode=ro", uri=True,
                                 timeout=0 if for_verdict else 1)
            try:
                out += [(home, *r) for r in db.execute(where, args).fetchall()]
            finally:
                db.close()
        except sqlite3.Error as err:
            if for_verdict and (getattr(err, "sqlite_errorcode", 0) & 255) in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                raise ValueError("The Codex job index is busy. Retry colony job.") from err
    return out


def _rollout(session):
    """A Codex conversation's transcript, by its id."""
    for home in _codex_homes():
        for f in (home / "sessions").glob(f"*/*/*/rollout-*-{session}.jsonl"):
            return f
    return None


# ---------------------------------------------------------------- reading a transcript

def _ts(stamp):
    from datetime import datetime
    try:
        return datetime.fromisoformat(str(stamp).replace("Z", "+00:00")).timestamp()
    except (TypeError, ValueError):
        return None


def split(times, commands, waits, gap=GAP):
    """A run's time in three parts, from when its lines were written: (model, commands, waiting) in seconds. Between
    two lines, a wait under way is waiting, a command under way is commands, a stretch longer than gap is waiting
    (a pause), and the rest is the model at work. commands and waits are (start, end) pairs."""
    times = sorted(set(t for t in times if t is not None))
    out = [0.0, 0.0, 0.0]
    commands, waits = _union(commands), _union(waits)
    for a, b in zip(times, times[1:]):
        mid = (a + b) / 2
        if _inside(waits, mid):
            out[2] += b - a
        elif _inside(commands, mid):
            out[1] += b - a
        elif b - a > gap:
            out[2] += b - a
        else:
            out[0] += b - a
    return tuple(out)


def _union(pairs):
    """Intervals merged where they meet: ([starts], [[start, end]]), sorted."""
    merged = []
    for s, e in sorted(pairs):
        if merged and s <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], e)
        else:
            merged.append([s, e])
    return [m[0] for m in merged], merged


def _inside(union, x):
    starts, merged = union
    i = bisect.bisect_right(starts, x) - 1
    return i >= 0 and merged[i][1] >= x


def _named(text):
    """The R-numbers a brief names, in order (kept in place of the brief)."""
    return [f"R{n}" for n in ITEM.findall(text or "")][:200]


def _blank():
    return {"tokens": {}, "waiting_tokens": {}, "brief": "", "at": None, "ended": None, "time": (0, 0, 0), "named": []}


def _count(rec, model, counts, waiting):
    for key in ("tokens",) + (("waiting_tokens",) if waiting else ()):
        v = rec[key].setdefault(model or "", [0, 0, 0, 0])
        for i, n in enumerate(counts):
            v[i] += int(n or 0)


def read_claude(path, *, limit=None):
    """A Claude Code helper's transcript: its tokens by model (each reply counted once), its brief, its times."""
    rec, seen, times, calls, opened = _blank(), set(), [], {}, {}
    commands, waits, after_wait = [], [], False
    with open(path, errors="replace") as fh:
        lines = fh if limit is None else fh.read(limit).split("\n")[:-1]
        for raw in lines:
            try:
                d = json.loads(raw)
            except ValueError:
                continue
            t = _ts(d.get("timestamp"))
            if t is None:
                continue
            times.append(t)
            m = d.get("message") or {}
            content = m.get("content")
            if d.get("type") == "user":
                if isinstance(content, str) and not rec["brief"]:
                    rec["brief"] = content[:6000]
                for c in content if isinstance(content, list) else []:
                    if not isinstance(c, dict):
                        continue
                    if c.get("type") == "text" and not rec["brief"]:
                        rec["brief"] = (c.get("text") or "")[:6000]
                    if c.get("type") == "tool_result" and c.get("tool_use_id") in opened:
                        start, wait = opened.pop(c["tool_use_id"])
                        (waits if wait else commands).append((start, t))
                        after_wait = wait
            elif d.get("type") == "assistant":
                for c in content if isinstance(content, list) else []:
                    if isinstance(c, dict) and c.get("type") == "tool_use":
                        given = c.get("input") or {}
                        wait = c.get("name") in CLAUDE_WAITS or (c.get("name") == "Bash" and bool(
                            WAITING.match(str(given.get("command") or ""))))
                        opened[c.get("id")] = (t, wait)
                u, mid = m.get("usage"), m.get("id")
                if u and mid and mid not in seen and m.get("model") != "<synthetic>":
                    seen.add(mid)
                    calls[m.get("model")] = calls.get(m.get("model"), 0) + 1
                    _count(rec, m.get("model"), (u.get("input_tokens"), u.get("cache_read_input_tokens"),
                                                 u.get("cache_creation_input_tokens"), u.get("output_tokens")),
                           after_wait)
                    after_wait = False
    rec["at"], rec["ended"] = (min(times), max(times)) if times else (None, None)
    rec["time"] = split(times, commands, waits)
    rec["model"] = max(calls, key=calls.get) if calls else None
    rec["named"] = _named(rec.pop("brief"))
    return rec


def read_codex(path, *, limit=None):
    """A Codex transcript (rollout): its tokens by model, its brief, its times, the effort it ran at, its week as it
    began, and its own running total (to check the sum against)."""
    rec, times, opened, model, efforts, own = _blank(), [], {}, None, collections.Counter(), ""
    commands, waits, after_wait, calls, last_total = [], [], False, collections.Counter(), None
    rec["total"], rec["codex_week"] = None, None
    with open(path, errors="replace") as fh:
        lines = fh if limit is None else fh.read(limit).split("\n")[:-1]
        for raw in lines:
            try:
                d = json.loads(raw)
            except ValueError:
                continue
            t = _ts(d.get("timestamp"))
            if t is None:
                continue
            times.append(t)
            p, kind = d.get("payload") or {}, d.get("type")
            if kind == "turn_context":
                model = p.get("model") or model
                if p.get("effort"):
                    efforts[p["effort"]] += 1
            elif kind == "event_msg" and p.get("type") == "user_message" and not rec["brief"]:
                rec["brief"] = str(p.get("message") or "")[:6000]
            elif kind == "response_item" and p.get("type") == "message" and p.get("role") == "assistant" and len(own) < 6000:
                own += " ".join(c.get("text") or "" for c in p.get("content") or [] if isinstance(c, dict)) + "\n"
            elif kind == "response_item" and p.get("type") in ("function_call", "custom_tool_call", "local_shell_call"):
                args = str(p.get("arguments") or p.get("input") or "")
                wait = p.get("name") in CODEX_WAITS or bool(WAITING.match(_command(args)))
                opened[p.get("call_id")] = (t, wait)
            elif kind == "response_item" and p.get("type") in ("function_call_output", "custom_tool_call_output"):
                if p.get("call_id") in opened:
                    start, wait = opened.pop(p["call_id"])
                    (waits if wait else commands).append((start, t))
                    after_wait = wait
            elif kind == "event_msg" and p.get("type") == "token_count":
                info = p.get("info") or {}
                u, total = info.get("last_token_usage"), (info.get("total_token_usage") or {}).get("total_tokens")
                if total is not None and total == last_total:
                    continue                            # Codex repeats a run's last count at its end
                last_total = total
                limits = p.get("rate_limits") or {}
                for w in (limits.get("primary"), limits.get("secondary")):
                    if rec["codex_week"] is None and w and w.get("window_minutes") == 10080:
                        rec["codex_week"] = w.get("used_percent")
                if u:
                    cached = u.get("cached_input_tokens") or 0
                    _count(rec, model, ((u.get("input_tokens") or 0) - cached, cached,
                                        u.get("cache_write_input_tokens"), u.get("output_tokens")), after_wait)
                    calls[model] += 1
                    after_wait = False
                    rec["total"] = info.get("total_token_usage") or rec["total"]
    rec["at"], rec["ended"] = (min(times), max(times)) if times else (None, None)
    rec["time"] = split(times, commands, waits)
    rec["model"] = max(calls, key=calls.get) if calls else model
    rec["effort"] = efforts.most_common(1)[0][0] if efforts else None
    # a helper Codex spawned itself has its brief sealed on both sides (Nov 25): what it names is in its own words
    brief = rec.pop("brief")
    rec["named"] = _named(brief) if brief else _named(own[:6000])
    return rec


read_codex.version = 2          # what a sealed brief's helper names, from its own words


def _command(args):
    """The shell command in a Codex tool call's arguments, where it has one."""
    try:
        given = json.loads(args)
    except ValueError:
        return args
    if isinstance(given, dict):
        cmd = given.get("cmd") or given.get("command") or ""
        return " ".join(cmd) if isinstance(cmd, list) else str(cmd)
    return ""


# ---------------------------------------------------------------- the project's jobs

def _cache_path(root):
    return Path(root) / ".board" / "jobs-cache.json"


def _load_cache(root):
    try:
        return json.loads(_cache_path(root).read_text())
    except (OSError, ValueError):
        return {}


def _save_cache(root, cache):
    try:
        board.save_json(_cache_path(root), cache)
    except OSError:
        pass


def _read(cache, path, reader, *, for_verdict=False):
    """A transcript's reading, kept while the file is the same size."""
    try:
        size = path.stat().st_size
    except OSError:
        return None
    kept, v = cache.get(str(path)), getattr(reader, "version", 1)      # a reader that reads more is read afresh
    if kept and kept.get("size") == size and kept.get("v", 1) == v:
        return kept["rec"]
    if for_verdict:
        return reader(path, limit=VERDICT_TRANSCRIPT_LIMIT) if size > VERDICT_TRANSCRIPT_LIMIT else reader(path)
    rec = reader(path)
    cache[str(path)] = {"size": size, "rec": rec, **({"v": v} if v != 1 else {})}
    return rec


def _starts(root):
    """What colony noted as a Claude Code helper started (hand.hook): {tool use id: {tier, model, effort}}."""
    out = {}
    try:
        for raw in (Path(root) / ".board" / "job-starts.jsonl").read_text().splitlines():
            try:
                x = json.loads(raw)
                if x.get("handed"):
                    continue                  # paired reviews also keep their handed start here for routing
                out[x.get("use") or f"{x['at']}|{x.get('description')}"] = x
            except (ValueError, KeyError, TypeError):
                continue
    except OSError:
        pass
    return out


def _claude_meta(path):
    try:
        meta = json.loads(path.with_suffix(".meta.json").read_text())
    except (OSError, ValueError):
        return {}
    return meta if isinstance(meta, dict) else {}


def claude_brief_items(path):
    """The items a Claude Code helper's brief names (its transcript's first words), for one whose title names none."""
    with open(path, errors="replace") as fh:
        for raw in fh:
            try:
                d = json.loads(raw)
            except ValueError:
                continue
            if d.get("type") == "user":
                content = (d.get("message") or {}).get("content")
                text = content if isinstance(content, str) else " ".join(
                    c.get("text") or "" for c in content or [] if isinstance(c, dict))
                return _named(text[:6000])
    return []


def _agent_effort(root, name):
    """The effort a helper of the project's own is defined at (its .claude/agents file), where it says."""
    try:
        m = re.search(r"(?m)^effort:\s*(\S+)", (Path(root) / ".claude" / "agents" / f"{name}.md").read_text())
        return m[1] if m else None
    except OSError:
        return None


def _claude_jobs(root, roots, since, cache, matches=None):
    from . import hand
    named, starts, out = hand.tiers(providers.get("claude")), _starts(root), []
    for folder in _claude_folders(root, roots):
        for f in folder.glob("*/subagents/agent-*.jsonl"):
            ident = f.stem[len("agent-"):]
            if matches and not matches(ident):
                continue
            try:
                if f.stat().st_mtime < since:
                    continue
            except OSError:
                continue
            meta = _claude_meta(f)
            rec = _read(cache, f, read_claude, for_verdict=matches is not None)
            if not rec or not rec["at"]:
                continue
            name = meta.get("agentType") or "helper"
            start = starts.get(meta.get("toolUseId")) or next(
                (x for x in starts.values() if x.get("description") == meta.get("description")
                 and abs((board.epoch(x.get("at")) or 0) - rec["at"]) < 120), {})
            out.append(dict(rec, id=ident, kind="claude", program="claude", name=name,
                            tier=named.get(name) or start.get("tier"), description=meta.get("description") or "",
                            effort=start.get("effort") or _agent_effort(root, name),
                            model=rec.get("model") or meta.get("model"), path=str(f),
                            running=not meta.get("finished", True)))
    return out


def _handed_records(root, pattern="h*.json"):
    from . import hand
    for path in sorted(hand.folder(root).glob(pattern)):
        try:
            job = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        if isinstance(job, dict):
            yield path, job


def _handed_jobs(root, since, cache, matches=None, pattern="h*.json"):
    out = []
    for path, job in _handed_records(root):
        at = board.epoch(job.get("at"))
        if not at or at < since or (matches and not matches(job["id"])):
            continue
        on_claude = job.get("program") == "claude"
        rollout = None
        if not matches:
            rollout = _handed_transcript(root, job) if on_claude else _handed_rollout(root, job, cache)
        rec = _read(cache, rollout, read_claude if on_claude else read_codex) if rollout else None
        rec = rec or dict(_blank(), at=at, ended=board.epoch(job.get("ended")) if job.get("ended") else None)
        out.append(dict(rec, id=job["id"], kind="handed", program=job.get("program") or "codex",
                        name=job.get("tier") or "helper", tier=job.get("tier"), description=job.get("description") or "",
                        effort=job.get("effort") or rec.get("effort"), model=job.get("model") or rec.get("model"),
                        path=str(rollout or path), running=job.get("state") in ("running", "paused"),
                        state=job.get("state"), named=_named(job.get("prompt")) or rec.get("named") or []))
    return out


def _handed_session(root, job):
    """The conversation a handed job ran as: kept with the job once paused, else read from what its run printed."""
    from . import hand
    if job.get("session"):
        return job["session"]
    try:
        return providers.get(job.get("program") or "codex").hand_session(
            (hand.folder(root) / f"{job['id']}.progress.log").read_text(errors="replace")[:20000])
    except OSError:
        return None


def _handed_transcript(root, job):
    """A job handed to Claude Code (R202): its session's transcript, in the folder it ran in."""
    session = _handed_session(root, job)
    path = _claude_base() / _mangled(job.get("cwd") or "") / f"{session}.jsonl" if session else None
    return path if path and path.exists() else None


def _handed_claude(root):
    """The transcripts of the project's jobs handed to Claude Code, which are no part of its own agent's."""
    out = set()
    for _, job in _handed_records(root):
        if job.get("program") == "claude":
            found = _handed_transcript(root, job)
            if found:
                out.add(found)
    return out


def _handed_rollout(root, job, cache):
    """A handed job's Codex transcript: by the session its run printed, else the conversation its program began in
    the job's folder as it started, with colony's preamble. Kept once found."""
    from . import hand
    found = cache.setdefault("rollouts", {})
    if found.get(job["id"]):
        p = Path(found[job["id"]])
        if p.exists():
            return p
    session = _handed_session(root, job)
    path = _rollout(session) if session else None
    if not path:
        at = board.epoch(job.get("at")) or 0
        rows = _threads("SELECT rollout_path, created_at FROM threads WHERE source = 'exec' AND cwd = ? AND "
                        "created_at BETWEEN ? AND ? AND first_user_message LIKE 'You are a helper%'",
                        (job.get("cwd") or "", int(at) - 5, int(at) + 300))
        rows = sorted(rows, key=lambda r: abs(r[2] - at))
        path = Path(rows[0][1]) if rows and Path(rows[0][1]).exists() else None
    if path:
        found[job["id"]] = str(path)
    return path


def _codex_helper_threads(since=0, *, for_verdict=False):
    return _threads("SELECT id, rollout_path, cwd, agent_role, agent_nickname, agent_path, model, reasoning_effort, "
                    "source, created_at FROM threads WHERE source LIKE '%\"thread_spawn\"%' AND created_at >= ?", (int(since),),
                    for_verdict=for_verdict)


def _codex_jobs(root, roots, since, cache, matches=None):
    from . import hand
    named, out = hand.tiers(providers.get("codex")), []
    for _, ident, rollout, cwd, role, nick, agent, model, effort, source, created in _codex_helper_threads(
            since, for_verdict=matches is not None):
        task = (agent or "").rsplit("/", 1)[-1]
        if matches and not matches(ident, task):
            continue
        if _owner(cwd or "", roots) != Path(root) or not rollout or not Path(rollout).exists():
            continue
        rec = _read(cache, Path(rollout), read_codex, for_verdict=matches is not None)
        if not rec:
            continue
        if matches and not rec["at"]:
            rec = dict(rec, at=created)
        try:
            parent = json.loads(source)["subagent"]["thread_spawn"]["parent_thread_id"]
        except (ValueError, KeyError, TypeError):
            parent = None
        what = task.replace("_", " ")
        out.append(dict(rec, id=ident, kind="codex", program="codex", name=role or "helper", tier=named.get(role),
                        task=task or None, description=what or nick or "", effort=effort or rec.get("effort"),
                        model=model or rec.get("model"), path=rollout, running=False, parent_thread=parent))
    return out


def _thread_of(job):
    """The Codex conversation a job ran as, where it ran on Codex: its transcript's id."""
    m = re.search(r"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\.jsonl$", job.get("path") or "")
    return m[1] if m else None


def jobs(root, since=None, now=None):
    """A project's helper jobs begun since a time (default: the last week), oldest first, each with what it cost, its
    time, the weeks as it began, the item it served and its outcome. It saves the project's jobs cache as it reads: a
    study that must stay read-only patches _save_cache out."""
    now = time.time() if now is None else now
    since = now - DAYS * 86400 if since is None else since
    root, roots, cache = Path(root), _roots(), _load_cache(root)
    if root not in roots:
        roots.append(root)
    found = _claude_jobs(root, roots, since, cache) + _handed_jobs(root, since, cache) + _codex_jobs(root, roots, since, cache)
    alive = {str(p) for p in [Path(j["path"]) for j in found]}
    # only a gone transcript's reading is dropped: a section of colony's own (the roadmap's marks, the commits' names)
    # dropped here was read again from all of the plan's commits on every look, 70s of 100 for one item (a dev report,
    # Dec 12)
    cache = {k: v for k, v in cache.items() if k in alive or not os.path.isabs(k) or Path(k).exists()}
    _save_cache(root, cache)
    said, known = outcomes(root), set(board.items(board.roadmap(root)))
    times = board.item_times(root) or {}
    marks = _marks(root, cache)
    _save_cache(root, cache)
    by_thread = {t: j for j in found if (t := _thread_of(j))}
    from . import usage
    out, held, log = [], {}, usage.weeks_log()
    for j in sorted(found, key=lambda j: j.get("at") or 0):
        if not j.get("at") or j["at"] < since:
            continue
        word, parent = said.get(j["id"]) or {}, by_thread.get(j.pop("parent_thread", None) or "")
        j["parent"] = parent["id"] if parent else None
        doing = _doing_at(*marks, j["at"])
        given = item_of(j.get("description"), [], known)
        # From the brief, never an item finished before it began: a brief about other projects' records names their
        # R-numbers, and this project's finished item by the same number did none of the work (Dec 6).
        shut = {i for i, r in times.items() if r.get("state") == "done" and (r.get("at") or 0) <= j["at"]}
        guessed = item_of("", j.get("named"), known - shut) or (next(iter(doing)) if len(doing) == 1 else None)
        recorded = word.get("item")
        j["item"] = None if recorded == NONE else recorded or given or (parent or {}).get("item") or guessed
        j["item_sure"] = (word.get("item_sure", True) if recorded else
                          bool(given or (parent or {}).get("item_sure")))
        j["outcome"] = word
        j["dollars"], j["waiting_dollars"] = price(j["program"], j["tokens"]), price(j["program"], j["waiting_tokens"])
        j["share"] = _share(j["program"], j["dollars"], now, held)
        j["weeks"] = weeks_at(j["at"], j, log)
        out.append(j)
    return out


def item_of(description, named, known):
    """The roadmap item a job served, by what it was given: the first of the roadmap's R-numbers in its description,
    else the one its brief names most (named: those it names, in order; the first named, on a tie); None where it
    names none."""
    # Task names like r211_review separate the item and the task with underscores.
    for m in ITEM.finditer((description or "").replace("_", " ")):
        if f"R{m[1]}" in known:
            return f"R{m[1]}"
    named = [r for r in named or [] if r in known]
    if not named:
        return None
    counts = collections.Counter(named)
    return max(named, key=lambda r: (counts[r], -named.index(r)))


def price(program, tokens):
    """What tokens by model ({model: [fresh, read, write, out]}) cost at API prices, as tokens.py prices a week."""
    from . import tokens as ledger
    return sum(ledger.price(program, model, counts) for model, counts in (tokens or {}).items())


def _share(program, dollars, now, held=None):
    """A job's share of its program's week, as a fraction (None without an estimate of what a week holds). held: what
    each program's week holds, kept across one look's jobs (read once a job, it was a fifth of a slow look)."""
    held = {} if held is None else held
    try:
        from . import pool
        if program not in held:
            held[program] = pool.holds(program, now)
        return dollars / held[program] if held[program] else None
    except Exception:
        return None


def weeks_at(at, job=None, log=False):
    """Each program's week, in percent used, as a job began: {program: percent or None}. log: the weeks' record, read
    once for a look's many jobs (usage.weeks_log)."""
    from . import usage
    out = {}
    for key in providers.PROVIDERS:
        used, _ = usage.week_at(key, at, log)
        if used is None and key == "codex" and job and job.get("codex_week") is not None:
            used = job["codex_week"]
        out[key] = used
    return out


# ---------------------------------------------------------------- outcomes, the agent's word

def _outcomes_path(root):
    return Path(root) / ".board" / "job-outcomes.jsonl"


NONE = "none"       # said of a job that served no roadmap item (side research): charged to none, never guessed


def outcomes(root):
    """The agent's word on each job, the latest kept: {job id: {outcome, by, item, why, at}}."""
    out = {}
    try:
        for raw in _outcomes_path(root).read_text().splitlines():
            try:
                x = json.loads(raw)
                out[x["job"]] = x
            except (ValueError, KeyError):
                continue
    except OSError:
        pass
    return out


def find(root, ident, now=None):
    """The job an id names (its whole id, or the start of it that only one job has), looked for over FAR; a helper
    Codex spawned itself, by its task name too (the newest of that name), the one id its start gives its agent."""
    now = time.time() if now is None else now
    since = now - FAR
    if re.fullmatch(r"h[0-9a-f]+", ident):
        exact = _handed_jobs(root, since, {}, lambda jid: jid == ident, pattern=f"{ident}.json")
        if exact:
            return exact[0]

    def matches(jid, task=None):
        return jid == ident or (task and task == ident.rsplit("/", 1)[-1]) or (
            len(ident) >= 4 and jid.startswith(ident))

    root, roots, cache = Path(root), _roots(), _load_cache(root)
    if root not in roots:
        roots.append(root)
    candidates = (_claude_jobs(root, roots, since, cache, matches)
                  + _handed_jobs(root, since, cache, matches)
                  + _codex_jobs(root, roots, since, cache, matches))
    every = sorted((j for j in candidates if j.get("at") and j["at"] >= since), key=lambda j: j["at"])
    found = [j for j in every if j["id"] == ident]
    if found:
        return found[0]
    found = [j for j in every if j.get("task") and j["task"] == ident.rsplit("/", 1)[-1]]
    if found:
        return max(found, key=lambda j: j.get("at") or 0)
    found = [j for j in every if len(ident) >= 4 and j["id"].startswith(ident)]
    if len(found) == 1:
        return found[0]
    raise KeyError(f"{len(found)} jobs" if found else "no job")


def _verdict_item(root, job, known, road):
    given = item_of(job.get("description"), [], known)
    if given:
        return given, True
    if job.get("parent_thread"):
        said = outcomes(root)
        parent = job["parent_thread"]
        word = said.get(parent) or next(
            (said.get(jid, {}) for jid, path in _load_cache(root).get("rollouts", {}).items()
             if _thread_of({"path": path}) == parent), {})
        if word.get("item"):
            return (None, True) if word["item"] == NONE else (word["item"], word.get("item_sure", True))

    # Use the board's dated records as they stand. A verdict never rebuilds or writes item timers.
    try:
        times = json.loads((board.home() / "items.json").read_text()).get(str(root), {})
    except (OSError, ValueError):
        times = {}
    shut = {i for i, r in times.items() if r.get("state") == "done" and (r.get("at") or 0) <= job["at"]}
    guessed = item_of("", job.get("named"), known - shut)
    if guessed:
        return guessed, False

    # Only one version matters when there is no description, brief, or explicit item to go by.
    latest = board.git(root, "log", "-1", "--format=%ct", "--", "ROADMAP.md", DETAILS).strip()
    if not latest or job["at"] > int(latest):
        doing = _working(road)
    else:
        commit = board.git(root, "log", "-1", f"--before=@{int(job['at'])}", "--format=%H", "--",
                           "ROADMAP.md", DETAILS).strip()
        doing = _working_then(root, commit) if commit else set()
    return (next(iter(doing)) if len(doing) == 1 else None), False


@contextmanager
def _verdict_file(root):
    """Read the previous word and append its replacement under the same lock."""
    path = _outcomes_path(root)
    path.parent.mkdir(exist_ok=True)
    with path.open("a") as fh:
        until = time.monotonic() + VERDICT_LOCK_WAIT
        while True:
            try:
                fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                left = until - time.monotonic()
                if left <= 0:
                    raise ValueError("The job outcomes file is busy. Retry colony job.") from None
                time.sleep(min(0.05, left))
        yield fh


def say(root, ident, outcome, by=None, item=None, why="", note=None, now=None):
    """The agent's word on how a job turned out; or only the item it served (an old job whose outcome it can't
    recall), or only a note on what it showed of its model (R194): a word without an outcome keeps the one said
    before, and one without a note keeps the note. Returns what to tell it."""
    note = " ".join((note or "").split())[:300] or None
    if outcome is None and not item and not note:
        raise ValueError("say how it turned out (" + "|".join(OUTCOMES) + "), the item it served (--item R#), what it "
                         "showed of its model (--note), or more than one")
    if outcome is not None and outcome not in OUTCOMES:
        raise ValueError(f"an outcome is one of {', '.join(OUTCOMES)}")
    if by and by not in FINDERS:
        raise ValueError(f"--by is one of {', '.join(FINDERS)}")
    if outcome == "corrected" and not by:
        raise ValueError("a corrected job says who found what needed correcting: --by " + "|".join(FINDERS))
    if item and item.lower() == NONE:
        item = NONE
    elif item and not re.fullmatch(r"R\d+", item):
        raise ValueError(f"{item} is not an item's id (R#), nor none")
    try:
        job = find(root, ident, now)
    except KeyError as err:
        raise KeyError(f"{ident} names {err.args[0]} begun in the last {FAR // 86400} days (colony jobs lists them)")
    road = board.roadmap(root)
    known, later = set(board.items(road)), ""
    if item and item != NONE and item not in known:      # an item whose line is still on a branch not merged yet: kept, with a word
        later = (f" {item} isn't on the roadmap here yet (its line still on a branch?): kept for it; if it's a slip, "
                 "say the job again with the right item.")
    guessed, sure = None, False
    if not item and not outcomes(root).get(job["id"], {}).get("item"):
        guessed, sure = _verdict_item(root, job, known, road)
    with _verdict_file(root) as fh:
        before = outcomes(root).get(job["id"], {})
        if outcome is None:
            outcome, by, why = before.get("outcome"), before.get("by"), why or before.get("why") or ""
        kept = before.get("item")
        word = {"job": job["id"], "outcome": outcome, "by": by, "item": item or kept or guessed,
                "item_sure": bool(item or (before.get("item_sure", True) if kept else sure)),
                "why": why.strip(), "at": board.now(), "began": job.get("at")}   # began: the replay bench (R300)
        if note or before.get("note"):                # the model it ran on, kept with the note so the agent names none
            word.update(note=note or before["note"], noted_at=time.time() if note else before.get("noted_at"),
                        **{k: job.get(k) or before.get(k) for k in ("model", "effort", "program", "tier")})
        fh.write(json.dumps(word, ensure_ascii=False) + "\n")
        fh.flush()
    return (f"Kept: job {job['id']} ({job.get('description') or job.get('name')}) {outcome or 'outcome unsaid'}"
            + (f", found by {by}" if by else "")
            + ((", for no roadmap item" if word["item"] == NONE else f", for {word['item']}") if word["item"] else "")
            + (f"; the note on {job.get('model') or 'its model'} is kept with it" if note else "") + "." + later)


# ---------------------------------------------------------------- the project's own agent's share of an item

def _lead_files(root, roots):
    """The transcripts of the project's own agent: Claude Code's sessions in its folder, and Codex's conversations
    there (not the ones it spawned or colony handed it)."""
    out = []
    m, handed = _mangled(root), None
    for folder in _claude_folders(root, roots):
        if folder.name == m:
            handed = _handed_claude(root) if handed is None else handed
            out += [(f, "claude") for f in folder.glob("*.jsonl") if f not in handed]
    here = str(board.workdir(root).resolve())
    for _, rollout in _threads("SELECT rollout_path FROM threads WHERE cwd = ? AND source NOT LIKE '%thread_spawn%' "
                               "AND source != 'exec'", (here,)):
        if rollout and Path(rollout).exists():
            out.append((Path(rollout), "codex"))
    return out


def _lead_costs(root, roots, cache, since, split=False, *, exact=False):
    """The project's own agent's cost by ten minutes: {bucket start: dollars}, read on from where the last look stopped;
    split, by program too: {(bucket start, program): dollars}. With exact, keep call times for the rolling window."""
    from . import tokens as ledger
    kept, total = cache.setdefault("lead", {}), collections.Counter()
    for f, prog in _lead_files(root, roots):
        try:
            if f.stat().st_mtime < since:
                if exact:
                    kept.pop(str(f), None)
                continue
            size = f.stat().st_size
        except OSError:
            continue
        st = kept.get(str(f))
        if st is None or size < st["at"] or st.get("priced") != PRICED:
            # Dec 10: on replay, the previous running total made a one-call Codex transcript look like a duplicate.
            st = kept[str(f)] = {"at": 0, "buckets": {}, "seen": [], "model": None, "priced": PRICED}
        if size > st["at"]:
            with open(f, "rb") as fh:
                fh.seek(st["at"])
                for raw in fh:
                    if not raw.endswith(b"\n"):
                        break
                    st["at"] += len(raw)
                    if prog == "codex" and b'"turn_context"' in raw:
                        try:
                            st["model"] = (json.loads(raw).get("payload") or {}).get("model") or st["model"]
                        except ValueError:
                            pass
                        continue
                    if b'"usage"' not in raw and b'"token_count"' not in raw:
                        continue
                    try:
                        d = json.loads(raw)
                    except ValueError:
                        continue
                    t = _ts(d.get("timestamp"))
                    if t is None:
                        continue
                    if prog == "claude":
                        m = d.get("message") or {}
                        u, mid = m.get("usage"), m.get("id")
                        if d.get("type") != "assistant" or not u or not mid or mid in st["seen"] or m.get("model") == "<synthetic>":
                            continue
                        st["seen"] = (st["seen"] + [mid])[-20:]
                        cost = ledger.price("claude", m.get("model"), (u.get("input_tokens"), u.get("cache_read_input_tokens"),
                                                                        u.get("cache_creation_input_tokens"), u.get("output_tokens")))
                    else:
                        u = (((d.get("payload") or {}).get("info") or {}).get("last_token_usage")) or None
                        if not u:
                            continue
                        running = ((((d.get("payload") or {}).get("info") or {}).get("total_token_usage")) or {}).get("total_tokens")
                        if running is not None and running == st.get("total"):
                            continue                    # Codex repeats a run's last count at its end
                        st["total"] = running
                        cached = u.get("cached_input_tokens") or 0
                        cost = ledger.price("codex", st["model"], ((u.get("input_tokens") or 0) - cached, cached,
                                                                    u.get("cache_write_input_tokens"), u.get("output_tokens")))
                    b = str(t if exact else int(t) // BUCKET * BUCKET)
                    if not exact or t >= since:
                        st["buckets"][b] = st["buckets"].get(b, 0) + cost
        for b, v in st["buckets"].items():
            start = float(b) if exact else int(b)
            if start >= since:
                total[(start, prog) if split else start] += v
        if exact:
            st["buckets"] = {b: v for b, v in st["buckets"].items() if float(b) >= since}
    return total


_recent_lead_costs = {}


def recent_lead_spend(root, roots, program, since, now):
    """Lead calls in the window, at API prices. None means there were no calls on that program."""
    cache = _recent_lead_costs.setdefault((board.home(), root), {})
    if len(_recent_lead_costs) > 128:
        del _recent_lead_costs[next(iter(_recent_lead_costs))]
    try:
        costs = _lead_costs(root, roots, cache, since, split=True, exact=True)
    except OSError:
        return None  # A transcript can disappear during a restore or provider cleanup.
    recent = [cost for (at, key), cost in costs.items() if key == program and at <= now]
    return sum(recent) if recent else None


def _working(road):
    """The items a plan has in progress: at [~] and not on hold (one on hold is no one's work now)."""
    return {i for i, it in board.items(road).items() if it.get("state") == "doing" and not it.get("held")}


DETAILS = "roadmap"                                  # each item's details file beside the plan (lead.DETAILS)


def _working_then(root, h):
    """The items a committed version of the plan had in progress, judged by its own words: its lines and, for each
    item at [~], its details file as committed then (a hold written only there held it: three such, Nov 3 to 26,
    took weeks of the lead's turns on other work into their share, Dec 1)."""
    road = board.roadmap(None, board.git(root, "show", f"{h}:ROADMAP.md"))
    its = board.items(road)
    doing = {iid for iid, it in its.items() if it["state"] == "doing"}
    if not doing:
        return doing
    import subprocess
    ask = "".join(f"{h}:{DETAILS}/{i}.md\n" for i in sorted(doing)).encode()
    got = subprocess.run(["git", "-C", str(root), "cat-file", "--batch"], input=ask, capture_output=True).stdout
    at = 0
    for iid in sorted(doing):
        end = got.find(b"\n", at)
        if end < 0:
            break
        head, at = got[at:end].split(), end + 1
        body = ""
        if len(head) == 3 and head[1] == b"blob":
            body, at = got[at:at + int(head[2])].decode(errors="replace"), at + int(head[2]) + 1
        it = its[iid]
        if board.item_held(it["text"] + "\n" + (it.get("desc") or ""), body):
            doing.discard(iid)
    return doing


def _marks(root, cache):
    """Which items were in progress, by the roadmap's committed versions: [(time, [item ids])], oldest first, read
    only for commits not read before; then the roadmap as it is now. An item on hold has no share: held since Nov 3,
    one took a sixth of a month of the lead's turns on other work, and the items really built took cents (Nov 30).
    Each version is judged by its own words, its details files as committed then included: today's would hold the
    days a now-held item was built. A commit to a details file alone is a version too (a hold written there)."""
    for old in ("roadmap", "marks", "versions"):     # older readings counted scoped holds as whole-item holds
        cache.pop(old, None)
    kept = cache.setdefault("item_versions", {"commits": []})
    have = {h for h, _, _ in kept["commits"]}
    log = board.git(root, "log", "--reverse", "--format=%H %ct", "--", "ROADMAP.md", DETAILS).split()
    commits = list(zip(log[::2], log[1::2]))
    if any(h not in have for h, _ in commits):
        by = {h: (t, ids) for h, t, ids in kept["commits"]}
        for h, t in commits:
            if h not in by:
                by[h] = (int(t), sorted(_working_then(root, h)))
        kept["commits"] = [[h, *by[h]] for h, _ in commits]
    marks = [(t, set(ids)) for _, t, ids in kept["commits"]]
    return marks, _working(board.roadmap(root))


def _doing_at(marks, now_doing, t):
    last = None
    for at, ids in marks:
        if at > t:
            break
        last = ids
    if not marks or t > marks[-1][0]:                # after the last commit, or a roadmap git doesn't keep: as it is now
        return now_doing
    return last or set()


LINK = 3600         # the agent's cost before a commit that names items, from this long before it, is those items'
_OWN_ITEMS = re.compile(r"((?:R\d+\b[\s,:/&+-]*(?:and\s+)?)+)")
_OWN_ITEMS_AFTER = re.compile(r"\((R\d+[^)]*)\)\s*$")


def named_in(subject):
    """The items a commit's subject names as its own: a list leading it ("R18:", "R18, R39:") or closing it in brackets
    ("... (R238)"). One named mid-subject is often another project's ("Books' R280 done"), so it counts for nothing."""
    m = _OWN_ITEMS.match(subject) or _OWN_ITEMS_AFTER.search(subject)
    return set(re.findall(r"R\d+", m.group(1))) if m else set()


def _commits(root, cache):
    """The project's first-parent commits (the agent's own, and its merges of helpers' work): [(time, the items it
    names)], in timestamp order, read again only when its head moves. Empty where the project has no repository
    of its own (one inside another's would read that one's commits, and its items' numbers)."""
    import os
    top = board.git(root, "rev-parse", "--show-toplevel").strip()
    if not top or os.path.realpath(top) != os.path.realpath(root):
        return []
    head = board.git(root, "rev-parse", "HEAD").strip()
    kept = cache.get("commits_named") or {}
    if kept.get("head") != head:
        rows = []
        for line in board.git(root, "log", "--first-parent", "--reverse", "-n", "20000", "--format=%ct %s").splitlines():
            t, _, subject = line.partition(" ")
            if t.isdigit():
                rows.append([int(t), sorted(named_in(subject))])
        kept = cache["commits_named"] = {"head": head, "rows": rows}
    # Dec 10: a descendant dated earlier than its parent made the time lookup skip the parent's qualifying commit.
    # Sort cached rows too, keeping first-parent order for equal timestamps.
    return [(t, set(ids)) for t, ids in sorted(kept["rows"], key=lambda row: row[0])]


def _named_at(commits, known, b):
    """The items named by the first commit made in or after the ten minutes from b, where it comes within LINK of
    their end; none where it names none of the plan's items."""
    k = bisect.bisect_left(commits, b, key=lambda c: c[0])
    if k < len(commits) and commits[k][0] <= b + BUCKET + LINK:
        return commits[k][1] & known
    return set()


def lead_share(root, iid, since, now=None, cache=None, split=False):
    """Estimate the lead usage linked to an item by nearby commits naming it (named_in).
    Return (dollars, unallocated project dollars) for the window. With split, the first value is by program."""
    now = time.time() if now is None else now
    roots = _roots()
    own = cache is None
    cache = _load_cache(root) if own else cache
    costs = _lead_costs(Path(root), roots, cache, since // BUCKET * BUCKET, split=split)
    commits = _commits(root, cache)
    known = set(board.items(board.roadmap(root))) if commits else set()
    if own:
        _save_cache(root, cache)
    total, unallocated = collections.Counter() if split else 0.0, 0.0
    for k, v in costs.items():
        b = k[0] if split else k
        if b > now:
            continue
        named = _named_at(commits, known, b)
        # A roadmap mark can last through unrelated work. Only a nearby commit gives a link to an item.
        if not named:
            unallocated += v
        elif iid in named:
            if split:
                total[k[1]] += v / len(named)
            else:
                total += v / len(named)
    return (dict(total) if split else total), unallocated


def item_use(root, iids, now=None, *, include_lead=True):
    """Item use (R196): {iid: {"lead": {program: dollars}, "helpers": {program: dollars}, "weeks":
    {program: percent of a week}}}. The lead estimate uses nearby commits naming the item when included."""
    from . import pool
    now = time.time() if now is None else now
    times = board.item_times(root) or {}
    starts = {i: (times.get(i) or {}).get("first") or (times.get(i) or {}).get("created") or now - FAR for i in iids}
    if not starts:
        return {}
    every = jobs(root, since=min(starts.values()) - 86400, now=now)
    cache, holds, out = _load_cache(root) if include_lead else None, {}, {}
    for iid in iids:
        helpers = collections.Counter()
        for j in every:
            if j.get("item") == iid and j.get("program"):
                helpers[j["program"]] += j["dollars"]
        rec = times.get(iid) or {}
        end = (rec.get("at") or now) if rec.get("state") in ("verify", "done") else now
        lead = lead_share(root, iid, starts[iid], min(end, now), cache, split=True)[0] if include_lead else {}
        weeks = {}
        for k in set(helpers) | set(lead):
            if k not in holds:
                holds[k] = pool.holds(k, now)
            if holds[k]:
                weeks[k] = round(100 * (helpers[k] + lead.get(k, 0)) / holds[k], 3)
        out[iid] = {"lead": {k: round(v, 4) for k, v in lead.items()}, "helpers": {k: round(v, 4) for k, v in helpers.items()},
                    "weeks": weeks}
    if include_lead:
        _save_cache(root, cache)
    return out


USE_BACK = 14 * 86400       # the finished items whose use is first kept: those of the last two weeks, then each as it finishes
SETTLED = 6 * 3600          # an item's use is read again this long after its finish: a helper's item said late counts
_using = threading.Lock()
_used_at = [0.0]


def use_path(root):
    return Path(root) / ".board" / "item-use.json"


def item_uses(root):
    """What each finished item used, as kept: {iid: {lead, helpers, weeks, finished, read, settled}}. Read as it
    finishes, the record is provisional (settled false): the turn that finished it is still being written, so its last
    ten minutes count short until the read SETTLED after (one project's two figures for an item, Dec 14: $4.09 kept at
    its finish, $5.08 counted later)."""
    try:
        return json.loads(use_path(root).read_text())
    except (OSError, ValueError):
        return {}


def keep_use(root, now=None):
    """Keep what each finished item used (R196): read once as it finishes, and again SETTLED after."""
    now = time.time() if now is None else now
    times, kept = board.item_times(root) or {}, item_uses(root)
    due = [i for i, r in times.items() if r.get("state") in ("verify", "done") and r.get("at") and r["at"] >= now - USE_BACK
           and (i not in kept or kept[i].get("finished") != r["at"]
                or kept[i].get("read", 0) - r["at"] < SETTLED <= now - r["at"])]
    if not due:
        return {}
    got = item_use(root, due, now)
    kept = item_uses(root)
    for i in due:
        kept[i] = dict(got[i], finished=times[i]["at"], read=now, settled=now - times[i]["at"] >= SETTLED)
    board.save_json(use_path(root), kept)
    return got


def keep_use_soon(now=None):
    """keep_use for every project, in the background, ten minutes apart at most: reading the transcripts takes seconds."""
    now = time.time() if now is None else now
    if now - _used_at[0] < 600 or not _using.acquire(blocking=False):
        return
    _used_at[0] = now

    def run():
        try:
            for p in board.projects():
                try:
                    if p.exists():
                        keep_use(p)
                except Exception:
                    continue
        finally:
            _using.release()
    threading.Thread(target=run, daemon=True, name="item-use").start()


def use_line(rec):
    """What a finished item used, as the roadmap shows it: "Used 2.1% of Claude's week (its agent 0.4%, helpers 1.7%)
    · 0.3% of Codex's"; '' with nothing on record."""
    parts = []
    for k, pct in sorted((rec or {}).get("weeks", {}).items(), key=lambda x: -x[1]):
        lead, help_ = (rec.get("lead") or {}).get(k, 0), (rec.get("helpers") or {}).get(k, 0)
        if pct < 0.05:
            continue
        own = pct * lead / (lead + help_) if lead + help_ else 0
        split = (f" (its agent {own:.1f}%, helpers {pct - own:.1f}%)" if own >= .05 and pct - own >= .05
                 else " (its agent)" if own >= .05 else " (helpers)")
        parts.append(f"{pct:.1f}% of {providers.get(k).label}'s week{split}")
    return ("Used " + " · ".join(parts)) if parts else ""


# ---------------------------------------------------------------- in words

def _dur(secs):
    return board.span(secs) if secs >= 60 else f"{int(secs)}s"


def _pct(x):
    return "?" if x is None else f"{x:.0f}%"


def line(j):
    """One job in a line, for the agent."""
    model, work, cmds, wait = j.get("model") or "?", *j["time"]
    weeks = ", ".join(f"{providers.get(k).label} {_pct(v)}" for k, v in j["weeks"].items() if v is not None) or "not recorded"
    said = j["outcome"]
    outcome = (said["outcome"] + (f" (by {said['by']})" if said.get("by") else "")) if said.get("outcome") else "unsaid"
    share = f", {j['share'] * 100:.{1 if j['share'] >= .001 else 2}f}% of its week" if j.get("share") else ""
    waited = f" (waiting's calls ${j['waiting_dollars']:.2f})" if j.get("waiting_dollars", 0) >= 0.01 else ""
    item = (j.get("item") or "-") + ("" if j.get("item_sure") or not j.get("item") else "?")
    return (f"{j['id']}  {time.strftime('%b %d %H:%M', time.localtime(j['at']))}  {item:5s}  "
            f"{j.get('tier') or j.get('name')} · {model}{' ' + j['effort'] if j.get('effort') else ''} on "
            f"{providers.get(j['program']).label}  ${j['dollars']:.2f}{share}{waited}  "
            f"{_dur(work + cmds + wait)}: {_dur(work)} model, {_dur(cmds)} commands, {_dur(wait)} waiting  "
            f"weeks then: {weeks}  {'running  ' if j.get('running') else ''}{outcome}"
            + (f"  “{j.get('description')}”" if j.get("description") else "")
            + (f"  (a helper of {j['parent']})" if j.get("parent") else ""))


def report(root, iid=None, days=DAYS, now=None):
    """`colony jobs`: recent or per-item helper costs and outcomes, with lead usage shown apart for an item."""
    now = time.time() if now is None else now
    if iid:
        its = board.items(board.roadmap(root))
        if iid not in its:
            return f"{iid} is not on the roadmap."
        found = [j for j in jobs(root, since=now - FAR, now=now) if j.get("item") == iid]
    else:
        found = jobs(root, since=now - days * 86400, now=now)
    head = (f"{iid} {its[iid].get('text') or ''}".strip() if iid
            else f"Helper jobs begun in the last {days} days")
    if not found:
        out = [head, "No helper jobs" + (" served it by their briefs or the agent's word." if iid else ".")]
    else:
        total = sum(j["dollars"] for j in found)
        tally = collections.Counter(j["outcome"].get("outcome") or "unsaid" for j in found)
        out = [head, f"{len(found)} job{'s' if len(found) != 1 else ''}, ${total:.2f} in helper work at API prices: "
               + ", ".join(f"{n} {k}" for k, n in tally.most_common())]
        out += ["  " + line(j) for j in found]
    if iid:
        rec = (board.item_times(root) or {}).get(iid) or {}
        first_job = min((j["at"] for j in found), default=now)
        since = min(first_job, rec.get("first") or (first_job if found else rec.get("created")) or now)
        end = (rec.get("at") or now) if rec.get("state") in ("verify", "done") else now
        if since < end:
            dollars, unallocated = lead_share(root, iid, since, min(end, now))
            if dollars >= 0.01:
                out.append(f"Estimated lead usage linked to {iid} by nearby commits: ${dollars:.2f} at API prices")
            if unallocated >= 0.01:
                out.append(f"Unallocated project lead usage over the same period: ${unallocated:.2f} at API prices")
        kept = item_uses(root).get(iid)
        if kept and not kept.get("settled", kept.get("read", 0) - kept.get("finished", 0) >= SETTLED):
            out.append(f"Counted now. The figure kept in .board/item-use.json was read at {board.local_day(time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(kept['read'])), clock=True)}, as "
                       f"{iid} finished, and is provisional until it is read again {SETTLED // 3600}h after.")
    unsaid = [j["id"] for j in found if not j["outcome"].get("outcome") and not j.get("running")]
    if unsaid:
        out.append(f"Unsaid: {len(unsaid)}. Once you've weighed one: colony job ID accepted|corrected|redone "
                   "[--by builder|review|live|person]")
    return "\n".join(out)


# ---------------------------------------------------------------- R192's trial: demanding work started strong

# Two ranges, not domains (gate g0d40d43b): what makes a mistake costly is how exactly right the work must be and how
# much it holds; money is one case of the first, a study's measured data another.
RANGES = {"precision": "how exactly right its result must be: amounts of money, figures that must match, permissions, "
                       "measured data, where a small error is costly or hard to see",
          "complexity": "how many parts and nuances it holds: rules with many cases, parts that interact, work "
                        "running at once, the join with another project"}
FIX = re.compile(r"\bfix|\bredo|\bagain\b|\brepair|\bcorrect", re.I)


def _trial_path():
    return board.home() / "risk-trial.json"


def trial():
    """The trial as it stands: {"projects": {root: when it joined}}; empty while none runs."""
    try:
        return json.loads(_trial_path().read_text())
    except (OSError, ValueError):
        return {}


def set_trial(roots, on=True, now=None):
    """Projects joining the trial (on) or leaving it. Only colony's own agent sets it, on the person's answer (R192)."""
    t = trial() or {"projects": {}}
    for root in roots:
        if on:
            t["projects"].setdefault(str(root), now or time.time())
        else:
            t["projects"].pop(str(root), None)
    board.save_json(_trial_path(), t)
    return t


def trial_guidance(root):
    """What a project in the trial is told at each session start, beside its helper tiers; '' for any other."""
    t = trial()
    if str(root) not in (t.get("projects") or {}):
        return ""
    return ("This project is in a trial colony is measuring: demanding work started on the strong helper. Judge each "
            f"item you plan on two ranges: precision, {RANGES['precision']}; and complexity, {RANGES['complexity']}. "
            "Tag an item at the high end of either with which, `(risk: precision)`, `(risk: complexity)` or "
            "`(risk: precision, complexity)`: the high end of this project's own work, a fifth or so of its items, "
            "not most of them; where most would qualify, raise the bar to the ones where a slip would cost most. Build a tagged item on the step-up helper from the start, with the "
            "cases it must pass written first, and have a separate helper review it. On any item, step up at the first review that finds a serious defect, "
            "after two tries at the same failure with nothing new learned, or at the first sign of a lost record "
            "or a repeated action. Say each job's outcome, so the trial can be read.")


def _rework(j):
    return bool(FIX.search(j.get("description") or "")) or (j.get("outcome") or {}).get("outcome") == "redone"


def _range(risk):
    """Which of the two ranges an item's tag names: 'precision and complexity', one of them, or 'other' for a tag
    that names neither (`(risk)` alone)."""
    return " and ".join(r for r in RANGES if r in (risk or "").lower()) or "other"


def _measure(ids, every):
    mine = [j for j in every if j.get("item") in ids]
    cost = sum(j["dollars"] for j in mine)
    fixes = sum(j["dollars"] for j in mine if _rework(j))
    strong = sum(j["dollars"] for j in mine if j.get("tier") == "step-up")
    late = sum(1 for j in mine if (j.get("outcome") or {}).get("by") in ("live", "person"))
    said = sum(1 for j in mine if (j.get("outcome") or {}).get("outcome"))
    return (f"{len(ids)} items, ${cost / len(ids):.2f} of helpers each; fixes {fixes / cost * 100 if cost else 0:.0f}%, "
            f"step-up {strong / cost * 100 if cost else 0:.0f}%; {late} corrections found late; outcomes said for "
            f"{said} of {len(mine)} jobs")


def trial_reading(now=None):
    """`colony jobs --trial`: for each project in the trial, the finished items (built, to try or done) taken up since
    it joined, and those finished in the two weeks before that were taken up before it, tagged and not (a project
    joining tags its last two weeks' finished items too, so like is weighed against like), the tagged ones also by
    the range that put them there: helper cost per item, the share that went on fixes, step-up's share, and
    corrections found late (in a live walk or by the person)."""
    now = time.time() if now is None else now
    t = trial()
    if not t.get("projects"):
        return "No trial is running."
    out = ["The risk-tag trial: items at the high end of precision or complexity, started on step-up."]
    for root, joined in t["projects"].items():
        root = Path(root)
        if not root.exists():
            continue
        its, times = board.items(board.roadmap(root)), board.item_times(root) or {}
        every = jobs(root, since=joined - 21 * 86400, now=now)
        groups = {"tagged, in the trial": [], "tagged, the two weeks before": [], "untagged, in the trial": [],
                  "untagged, the two weeks before": []}
        first_job = {}
        for j in every:
            if j.get("item"):
                first_job[j["item"]] = min(first_job.get(j["item"], j["at"]), j["at"])
        for iid, rec in times.items():
            # finished: built, whether or not the person's try has passed it; an item counts in the trial only if it
            # was taken up in it (its first mark or its first job, whichever came first), so one begun before and
            # finished since, not started strong, is weighed with the weeks before
            if rec.get("state") not in ("verify", "done") or not rec.get("at") or iid not in its:
                continue
            begun = min(t for t in (rec.get("first"), first_job.get(iid), rec["at"]) if t)
            if begun >= joined:
                when = "in the trial"
            elif rec["at"] >= joined - 14 * 86400:
                when = "the two weeks before"
            else:
                continue
            groups[f"{'tagged' if its[iid].get('risk') else 'untagged'}, {when}"].append(iid)
        out.append(f"{root.name}, in the trial since {time.strftime('%b %d', time.localtime(joined))}:")
        for name, ids in groups.items():
            if not ids:
                out.append(f"  {name}: no items finished")
                continue
            out.append(f"  {name}: {_measure(ids, every)}")
            if name.startswith("tagged"):
                by = {}
                for iid in ids:
                    by.setdefault(_range(its[iid].get("risk")), []).append(iid)
                for kind in ("precision and complexity", "precision", "complexity", "other"):
                    if by.get(kind):
                        out.append(f"    {kind}: {_measure(by[kind], every)}")
    return "\n".join(out)
