"""Tokens spent, from the programs' own records: every session's transcript (Claude Code's, Codex's, those of the Codex sessions colony runs remotely), read once and
then only as it grows, summed by the hour for each program and the folder the session ran in. Colony's Overview shows
the last 4 hours, 24 hours and week, by program and by project, and apart from the projects' own work what colony
itself spent: the one-off asks it makes (consultants, judges of measures, connection audits, model checks), and the
retired steward's sessions and scouts in the records from before R152.

Colony's notes and instructions inside a project's session are part of that session, so they count as the project's.
"""
import json
import os
import re
import threading
import time
from contextlib import contextmanager
from contextvars import ContextVar
from functools import lru_cache
from pathlib import Path

from . import board

KEEP = 8 * 24 * 3600                    # a week, and a day's margin
BUDGET = 20                             # seconds one look may spend reading; the rest waits for the next look
WINDOWS = (("4 h", 4 * 3600), ("24 h", 24 * 3600), ("7 d", 7 * 24 * 3600))
TMP = re.compile(r"^/tmp/colony-([a-z]+)-")
# what colony's own asks are, by the folder each runs in
ASKS = {"consult": "Consultants, judges and audits", "models": "Model checks", "token": "Model checks", "scout": "Steward's scouts",
        "research": "Research passes", "screen": "Research screens", "qbranch": "Guide upkeep (the research department, removed)"}
_lock = threading.Lock()
_worker_lock = threading.Lock()
_worker = None


def path():
    return board.home() / "usage" / "tokens.json"


def old_steward():
    """The retired steward's folder (R152): sessions that ran there before are still colony's own, not outside it."""
    return board.home() / "monitor"


def load():
    try:
        return json.loads(path().read_text())
    except (OSError, ValueError):
        return {"files": {}, "hours": {}}


def _reading():
    location = path()
    try:
        return _reading_at(location, board.file_stamp(location))
    except (OSError, ValueError):
        return {"hours": {}}


@lru_cache(maxsize=2)
def _reading_at(location, stamp):
    return json.loads(location.read_text())


def looked():
    return _reading().get("looked")


def scanned_through():
    """Start of the last complete pass. A reply written mid-scan may have missed that pass."""
    return _reading().get("scanned_through", 0)


def _save(state):
    path().parent.mkdir(parents=True, exist_ok=True)
    tmp = path().with_suffix(".tmp")
    tmp.write_text(json.dumps(state))
    tmp.replace(path())


def _reply(state, ts, prog, cwd, model, counts):
    """Keep one day of priced reply times for automatic turns, alongside the hourly totals."""
    try:
        from datetime import datetime
        at = datetime.fromisoformat(str(ts).replace("Z", "+00:00")).timestamp()
    except (ValueError, OverflowError, OSError):
        return
    hour = int(at) // 3600 * 3600
    _add(state, hour, prog, cwd, *counts)
    _add_model(state, hour, prog, model, *counts)
    if at >= time.time() - 86400 and model and (cost := price(prog, model, counts)) > 0:
        state.setdefault("recent", {}).setdefault(f"{prog}|{cwd}", []).append([at, cost])


def _add(state, hour, prog, cwd, fresh, read, write, out):
    if hour is None or hour < time.time() - KEEP:
        return
    k = f"{hour}|{prog}|{cwd}"
    v = state["hours"].setdefault(k, [0, 0, 0, 0])
    for i, n in enumerate((fresh, read, write, out)):
        v[i] += int(n or 0)


def _add_model(state, hour, prog, model, fresh, read, write, out):
    """The same tokens by model, for pricing a program's week (pool.py): {"hour|program|model": [fresh, read, write, out]}."""
    if hour is None or hour < time.time() - KEEP or not model:
        return
    v = state.setdefault("models", {}).setdefault(f"{hour}|{prog}|{model}", [0, 0, 0, 0])
    for i, n in enumerate((fresh, read, write, out)):
        v[i] += int(n or 0)


def dollars(prog, since, now=None, model=None):
    """What a program's sessions since a time would have cost at API prices (each model's from Artificial Analysis), all
    models or those whose id contains model: how much of its work a subscription's week holds. Priced as price()
    prices; a model with no price counts nothing."""
    return sum(hourly_dollars(prog, since, now, model).values(), 0.0)


def hourly_dollars(prog, since, now=None, model=None):
    """The same ledger spend, grouped by hour so a rate window can slide over a fixed sample."""
    return _hourly_dollars(load().get("models", {}), prog, since, now or time.time(), model)


def _hourly_dollars(models, prog, since, now, model=None):
    totals = {}
    for k, v in models.items():
        hour, p, m = k.split("|", 2)
        hour = int(hour)
        if p != prog or hour + 3600 <= since or hour > now or (model and model not in m):
            continue
        totals[hour] = totals.get(hour, 0.0) + price(prog, m, v)
    return totals


_PRICES = {}                    # each program's price for a model, its cache rates with it, looked up once a minute


def price(prog, model, counts, *, missing=0.0):
    """What tokens of a model ([new input, cache read, cache write, output]) cost at API prices, as a week is priced:
    its cache reads and writes at its program's rates for it (providers.cache_rates; Claude's every write at the
    one-hour rate, the kind its consoles write, as the ledger keeps one write count). A model with no price costs
    nothing by default, or the supplied missing value."""
    from . import bench, providers
    kept = _PRICES.get((prog, model))
    if not kept or time.time() - kept[2] > 60:
        each = bench.token_price(model) if model else None
        rates = (providers.PROVIDERS.get(prog) or providers.Provider()).cache_rates(model) if each else None
        kept = _PRICES[prog, model] = (each, rates, time.time())
    if not kept[0]:
        return missing
    (pin, pout), (r, w) = kept[:2]
    fresh, read, write, out = [int(n or 0) for n in counts]
    return (fresh * pin + read * pin * r + write * pin * w + out * pout) / 1e6


# Keep the triggering project separate from the working folder (which may be shared,
# temporary or empty). Concurrent calls and subsequent global checks must stay independent.
_trigger = ContextVar("overhead_project", default=None)


@contextmanager
def for_project(root):
    """Attribute this Colony call to one project. The outer request (e.g. the mail sender) wins."""
    previous = _trigger.set(_trigger.get() or (board.ident(root, make=False) if root else None))
    try:
        yield
    finally:
        _trigger.reset(previous)


def consult_prefix():
    """A persisted consult carries its attribution to the later transcript scan."""
    pid = _trigger.get()
    return f"colony-consult-p{pid}-" if pid else "colony-consult-"


def _where(cwd):
    """A session's folder as kept: colony's one-off asks by their kind (each runs in a fresh temporary folder)."""
    if match := re.match(r"colony-consult-p([a-f0-9]{12})-", os.path.basename(cwd or "")):
        return f"colony:consult:{match[1]}"
    m = TMP.match(cwd or "")
    return f"colony:{m[1]}" if m else cwd or ""


def _home_repo(cwd):
    """The repository a git worktree belongs to: a helper building in a copy of its project elsewhere (/tmp/…) works
    for that project. None for any other folder."""
    p = Path(cwd)
    for folder in (p, *list(p.parents)[:3]):
        git = folder / ".git"
        if git.is_dir():
            return None
        if git.is_file():
            try:
                m = re.match(r"gitdir:\s*(.+?)/\.git/worktrees/[^/\n]+\s*$", git.read_text())
            except OSError:
                return None
            return m[1] if m else None
    return None


def _project_env(proc):
    """COLONY_PROJECT of a process or the nearest of its parents: what a project's console starts carries it."""
    for _ in range(8):
        try:
            for kv in (proc / "environ").read_bytes().split(b"\0"):
                if kv.startswith(b"COLONY_PROJECT="):
                    return kv[15:].decode(errors="replace") or None
            ppid = (proc / "stat").read_text().rsplit(")", 1)[1].split()[1]
        except (OSError, IndexError):
            return None
        if ppid in ("0", "1"):
            return None
        proc = Path("/proc") / ppid
    return None


def _holders():
    """{transcript: the project whose console started its writer}, from the running processes holding one open."""
    out = {}
    for proc in Path("/proc").glob("[0-9]*"):
        try:
            open_ = [os.readlink(fd) for fd in (proc / "fd").iterdir()]
        except OSError:
            continue
        open_ = [x for x in open_ if x.endswith(".jsonl")]
        if open_ and (project := _project_env(proc)):
            out.update(dict.fromkeys(open_, project))
    return out


class _Places:
    """Where each transcript's tokens are kept: its folder, unless that folder is no project's and colony's (a
    temporary folder): then a git worktree's repository, else the project whose console started the session, read from
    the running process. Looked up once per transcript and folder."""

    def __init__(self, roots, steward):
        self.roots, self.steward, self.held = roots, steward, None
        self.sessions = None

    def outside(self, cwd):
        return owner(cwd, self.roots, self.steward)[0] == "outside"

    def __call__(self, st, f):
        cwd = st.get("cwd") or ""
        if st.get("where_of") != cwd or "where" not in st:
            where = _where(cwd)
            if where and self.outside(where):
                where = self._handed(f) or _home_repo(cwd) or self._started_by(f) or where
            st["where_of"], st["where"] = cwd, where
        return st["where"]

    def _handed(self, f):
        """Temporary helper folders can outlive their writer. Match the recorded session, never a folder prefix."""
        from . import hand, providers
        if self.sessions is None:
            self.sessions = {}
            since = time.time() - KEEP
            for root in self.roots:
                for log in hand.folder(root).glob("h*.progress.log"):
                    try:
                        if log.stat().st_mtime < since:
                            continue
                        with log.open(errors="replace") as src:
                            header = src.read(20000)
                    except OSError:
                        continue
                    for provider in providers.PROVIDERS.values():
                        if session := provider.hand_session(header):
                            self.sessions[session] = str(root)
                            break
        return self.sessions.get(f.stem[-36:])

    def _started_by(self, f):
        if self.held is None:
            self.held = _holders()
        return self.held.get(str(f))


def _claude(state, f, st, place=lambda st, f: _where(st.get("cwd")), stop=None):
    with open(f, "rb") as fh:
        fh.seek(st["at"])
        for raw in fh:
            if not raw.endswith(b"\n") or (stop is not None and st["at"] >= stop):
                break                                   # a line still being written: read it whole next time
            st["at"] += len(raw)
            if b'"usage"' not in raw or b'"assistant"' not in raw:
                if not st.get("cwd") and b'"cwd"' in raw:
                    try:
                        st["cwd"] = json.loads(raw).get("cwd") or ""
                    except ValueError:
                        pass
                continue
            try:
                d = json.loads(raw)
            except ValueError:
                continue
            m = d.get("message") or {}
            u, mid = m.get("usage"), m.get("id")
            st["cwd"] = d.get("cwd") or st.get("cwd") or ""
            # one reply is written as a line per part, each carrying the reply's whole usage: counted once
            if not u or not mid or mid in st.setdefault("seen", []) or m.get("model") == "<synthetic>":
                continue
            st["seen"] = (st["seen"] + [mid])[-20:]
            counts = (u.get("input_tokens"), u.get("cache_read_input_tokens"), u.get("cache_creation_input_tokens"),
                      u.get("output_tokens"))
            _reply(state, d.get("timestamp"), "claude", place(st, f), m.get("model"), counts)


def _codex(state, f, st, place=lambda st, f: _where(st.get("cwd")), stop=None):
    with open(f, "rb") as fh:
        fh.seek(st["at"])
        for raw in fh:
            if not raw.endswith(b"\n") or (stop is not None and st["at"] >= stop):
                break
            st["at"] += len(raw)
            if b'"session_meta"' in raw and not st.get("cwd"):
                try:
                    st["cwd"] = (json.loads(raw).get("payload") or {}).get("cwd") or ""
                except ValueError:
                    pass
                continue
            if b'"turn_context"' in raw:
                try:
                    st["model"] = (json.loads(raw).get("payload") or {}).get("model") or st.get("model")
                except ValueError:
                    pass
                continue
            if b'"token_count"' not in raw:
                continue
            try:
                d = json.loads(raw)
            except ValueError:
                continue
            info = (d.get("payload") or {}).get("info") or {}
            u, total = info.get("last_token_usage"), (info.get("total_token_usage") or {}).get("total_tokens")
            if total is not None and total == st.get("total"):
                continue                                # Codex repeats a run's last count at its end: counted once
            st["total"] = total
            if u:
                cached = u.get("cached_input_tokens") or 0
                counts = ((u.get("input_tokens") or 0) - cached, cached, u.get("cache_write_input_tokens"), u.get("output_tokens"))
                _reply(state, d.get("timestamp"), "codex", place(st, f), st.get("model"), counts)


def sources(keep=KEEP):
    """Every transcript written to in the kept week (or `keep` seconds): Claude Code's (subagents' too) and Codex's rollouts."""
    since = time.time() - keep
    found = []
    from . import providers as pv
    bases = [(Path(pv.get("claude").config_home()) / "projects", "claude"), (Path(pv.get("codex").config_home()) / "sessions", "codex")]
    bases += [(d / "sessions", "codex") for d in board.codex_homes().glob("*")]   # the remote sessions colony keeps
    for base, prog in bases:
        if base.exists():
            for f in base.rglob("*.jsonl"):
                try:
                    if (m := f.stat().st_mtime) >= since:
                        found.append((m, f, prog))
                except OSError:
                    pass
    return [(f, prog) for _, f, prog in sorted(found, key=lambda x: x[0], reverse=True)]    # the newest first


def kick():
    """The watcher keeps usage current with at most one background reader."""
    global _worker
    with _worker_lock:
        if _worker is None or not _worker.is_alive():
            _worker = threading.Thread(target=update, name="colony-tokens", daemon=True)
            _worker.start()


def update(budget=BUDGET):
    """Read what the transcripts gained since the last look, within the budget; drop hours older than the week."""
    if not _lock.acquire(blocking=False):
        return False
    held = None
    try:
        held = _file_lock()
        if held is None:                                 # another process is writing the record
            return False
        state, started = load(), time.time()
        end = started + budget
        files, done = state["files"], True
        place = _Places([Path(p) for p in board.projects(board.registry())], old_steward())
        if state.get("v", 0) < 2:                       # hours kept before worktrees were followed: theirs now
            hours = {}
            for k, v in state["hours"].items():
                hour, prog, cwd = k.split("|", 2)
                if place.outside(cwd) and (repo := _home_repo(cwd)):
                    k = f"{hour}|{prog}|{repo}"
                    v = [a + b for a, b in zip(hours.get(k, [0, 0, 0, 0]), v)]
                hours[k] = v
            state["hours"], state["v"] = hours, 2
        if state.get("v", 0) < 3:                       # tokens by model began (R169): what was read is read again
            models = {}                                 # for them alone, up to where it was read, in this one look
            for f, prog in sources():
                st = files.get(str(f))
                if st and st.get("at"):
                    scratch = {"hours": {}, "models": {}}
                    try:
                        (_claude if prog == "claude" else _codex)(scratch, f, {"at": 0}, place, stop=st["at"])
                    except OSError:
                        continue
                    for k, v in scratch["models"].items():
                        models[k] = [a + b for a, b in zip(models.get(k, [0, 0, 0, 0]), v)]
            state.update(models=models, v=3)
        for f, prog in sources():
            if time.time() > end:
                done = False
                break
            st = files.setdefault(str(f), {"at": 0})
            try:
                size = f.stat().st_size
                if size < st["at"]:
                    st.update(at=0, seen=[])                # rewritten from the start
                if size > st["at"]:
                    (_claude if prog == "claude" else _codex)(state, f, st, place)
            except OSError:
                continue
        old = time.time() - KEEP
        state["hours"] = {k: v for k, v in state["hours"].items() if int(k.split("|", 1)[0]) >= old}
        state["models"] = {k: v for k, v in state.get("models", {}).items() if int(k.split("|", 1)[0]) >= old}
        since = time.time() - 86400
        state["recent"] = {k: kept for k, rows in state.get("recent", {}).items()
                           if (kept := [r for r in rows if r[0] >= since])}
        state["files"] = {k: v for k, v in files.items() if os.path.exists(k)}
        state["looked"] = time.time()
        if done:
            state["scanned_through"] = started
        _save(state)
        return done
    finally:
        if held is not None:
            held.close()
        _lock.release()


def _file_lock():
    """The record's lock across processes (the board's reader, and the asks colony makes from its command line, which
    note what they spent), taken without waiting: None when another holds it."""
    import fcntl
    board.home().mkdir(parents=True, exist_ok=True)
    fh = open(board.home() / "tokens.lock", "a")
    try:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return fh
    except OSError:
        fh.close()
        return None


def note(prog, usage, kind="scout"):
    """An ask that keeps no transcript notes what it spent."""
    if not usage:
        return
    place = f"colony:{kind}" + (f":{pid}" if (pid := _trigger.get()) else "")
    with _lock, board.board_lock("tokens"):           # the board's reader, in another process, writes it too
        state = load()
        hour = int(time.time()) // 3600 * 3600
        if prog == "claude":
            _add(state, hour, prog, place, usage.get("input_tokens"), usage.get("cache_read_input_tokens"),
                 usage.get("cache_creation_input_tokens"), usage.get("output_tokens"))
        else:                                         # Codex counts cached input inside input_tokens, as _codex reads it
            cached = usage.get("cached_input_tokens") or 0
            _add(state, hour, prog, place, (usage.get("input_tokens") or 0) - cached, cached, 0,
                 usage.get("output_tokens"))
        _save(state)


def _mangled(p):
    return re.sub(r"[^A-Za-z0-9]", "-", str(p))


_OWNERS = {}                 # a folder's owner, kept while the projects are the same


def owner(cwd, roots, steward):
    """Whose a session was: a project (its own folder, a worktree inside it, or a scratch folder its agent's helper ran
    in), colony itself (its one-off asks, the retired steward's old sessions), or outside colony."""
    key = (cwd, tuple(str(r) for r in roots), str(steward), str(board.home()))
    if key not in _OWNERS:
        if len(_OWNERS) > 5000:
            _OWNERS.clear()
        kind, value = _owner(cwd, roots, steward)
        _OWNERS[key] = (kind, Path(value).name if kind == "project" else value)
    return _OWNERS[key]


def _owner(cwd, roots, steward):
    if cwd.startswith("colony:"):
        return ("colony", ASKS.get(cwd.split(":", 2)[1], "Other asks"))
    if cwd == str(steward) or cwd.startswith(str(steward) + "/"):
        return ("colony", "Steward")
    twin = re.match(re.escape(str(board.agents_home())) + r"/([^/]+?)(?:-codex)?(?:/|$)", cwd)
    if twin:                                            # a project's agent from the other program, kept in colony's folder
        mine = [r for r in roots if Path(r).name == twin[1]]
        return ("project", mine[0]) if mine else ("colony", "Other asks")
    best = None
    for r in roots:
        s = str(r)
        if (cwd == s or cwd.startswith(s + "/") or f"/{_mangled(s)}/" in cwd) and (not best or len(s) > len(str(best))):
            best = r
    return ("project", best) if best else ("outside", "Outside colony")


# How a program's limits weigh its tokens, as its prices do: (new input, cache read, cache write, output). Per program,
# as the hours by folder keep no model: each at its workhorse's rates (Opus 5.6 and GPT-6.3 Astra, Dec 25), a read a
# twentieth of new input and output five times it on both; a Claude write (one-hour) twice it.
WEIGHTS = {"claude": (1, 0.05, 2, 5), "codex": (1, 0.05, 1, 5)}
# a limit window's length, by the name its program reports it under
SPANS = {"5-hour": 5 * 3600, "weekly": 7 * 24 * 3600}


def recent_spend(roots, now):
    """Priced lead and helper replies by project and program, without rounding a turn to the hour."""
    out, steward = {}, old_steward()
    for key, rows in _reading().get("recent", {}).items():
        prog, cwd = key.split("|", 1)
        kind, root = _owner(cwd, roots, steward)
        if kind == "project":
            out.setdefault(str(root), {}).setdefault(prog, []).extend((t, c) for t, c in rows if t <= now)
    return out


def project_dollars(roots, since, now):
    """Estimate each project's dollars by program over the window, using both views of the ledger."""
    ledger = load()
    models = ledger.get("models", {})
    totals, weights, owners = {}, {}, {}
    steward = old_steward()
    for key, counts in ledger.get("hours", {}).items():
        hour, prog, cwd = key.split("|", 2)
        hour = int(hour)
        if hour + 3600 <= since or hour > now:
            continue
        weight = sum(a * b for a, b in zip(WEIGHTS.get(prog, (1, 0.1, 1, 5)), counts))
        totals[prog] = totals.get(prog, 0) + weight
        if cwd not in owners:
            owners[cwd] = _owner(cwd, roots, steward)
        kind, root = owners[cwd]
        if kind == "project" and weight > 0:
            project = weights.setdefault(str(root), {})
            project[prog] = project.get(prog, 0) + weight
    # Model prices give each program's dollars; folder buckets keep weighted tokens without model IDs.
    prices = {prog: sum(_hourly_dollars(models, prog, since, now).values()) / total
              for prog, total in totals.items() if total > 0}
    return {root: {prog: n * prices[prog] for prog, n in row.items() if prices.get(prog)}
            for root, row in weights.items()}


def _attribution(roots):
    """Only a known project gets a shaded share. Old, shared and orphaned usage stays under Colony."""
    projects = {pid: r.name for r in roots if (pid := board.ident(r, make=False))}

    def linked(cwd):
        if cwd.startswith("colony:") and (name := projects.get(cwd[7:].partition(":")[2])):
            return ("overhead", name)
    return linked


def spent(prog, since, now=None):
    """What each owner (project, linked overhead, shared Colony, outside) spent of a program since a time, weighed as its limits weigh
    tokens: {owner: weight}. A window's start falls within an hour: the hour it falls in counts whole."""
    roots = [Path(p) for p in board.projects(board.registry())]
    linked = _attribution(roots)
    w, out, steward, mine = WEIGHTS.get(prog, (1, 0.1, 1, 5)), {}, old_steward(), {}
    for k, v in _reading()["hours"].items():
        hour, p, cwd = k.split("|", 2)
        if p == prog and int(hour) + 3600 > since:
            who = mine.get(cwd) or mine.setdefault(cwd, owner(cwd, roots, steward))   # each folder asked once
            if who[0] == "colony":
                who = linked(cwd) or ("colony", "Colony itself")
            out[who] = out.get(who, 0) + sum(a * b for a, b in zip(w, v))
    return out


def windows(now=None, prog=None, *, by_project=False):
    """{program: {window: total}, ("project", name): {...}, ("colony", what): {...}, ...} and the share that is cache
    reads; for one program, prog. In the project view, re-key linked Colony work to ("overhead", name)
    instead of its kind so each token still occurs just once among the owners."""
    now = now or time.time()
    roots = [Path(p) for p in board.projects(board.registry(), adopt=False)]
    linked = _attribution(roots) if by_project else None
    steward, mine = old_steward(), {}
    rows, reads, totals = {}, {w: 0 for w, _ in WINDOWS}, {w: 0 for w, _ in WINDOWS}
    for k, v in _reading()["hours"].items():
        hour, prog_, cwd = k.split("|", 2)
        if prog and prog_ != prog:
            continue
        prog_key, age, n = prog_, now - int(hour), sum(v)
        who = mine.get(cwd) or mine.setdefault(cwd, owner(cwd, roots, steward))      # each folder asked once
        if linked and who[0] == "colony":
            who = linked(cwd) or who
        for w, span in WINDOWS:
            if age <= span:
                for key in (("program", prog_key), who):
                    rows.setdefault(key, {x: 0 for x, _ in WINDOWS})[w] += n
                totals[w] += n
                reads[w] += v[1]
    return rows, totals, reads


def short(n):
    return (f"{n / 1e9:.1f}B" if n >= 1e9 else f"{n / 1e6:.1f}M" if n >= 1e6 else f"{n / 1e3:.0f}k" if n >= 1e3 else str(n))
