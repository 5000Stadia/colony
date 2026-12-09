"""The daily maintenance check (R210): run by colony's own code once a night, no model and no tokens. Its elements are
a list (ELEMENTS); others join it as they come up. The first is the scratch sweep; then the program facts colony
rests on (providers.FACTS, R238), the texts it hands at a start or a prompt against what each program shows, and
each open milestone's count of open items (reckoning.py, R244).

The sweep: each project's consoles start with a temp folder of their own (TMPDIR, console.ensure), so what their tools
put in temp is known as the project's and This computer counts it to it. An entry there, or in the scratch a program
keeps for the project outside it (Provider.scratch), is due when nothing in it has changed for DAYS days and no running
program works or holds a file inside it. Removing it is the person's call (the `scratch_clear` setting, off unless
they turn it on): until then the sweep only counts what it would free.

The person's rule: a project idle since the last check that finished no item since is skipped with no work at all.
A file sweep costs no tokens, so one still holding something due at the last check is swept anyway until nothing is.

Spared however long untouched, from what the projects said they keep in temp (Nov 29): the scratch of a project's
current conversation (one project reuses its drafts there), an entry an open item's notes name (one project's
evidence, another's staging), and one holding a git worktree with work not committed (a project's live builds,
colony's own helpers' worktrees in a session's scratchpad). The agent is told once of the last two, while removal is off too: what
must last belongs in the project.
"""
import hashlib
import json
import os
import shutil
import stat
import threading
import time
from pathlib import Path

from . import board

DAYS = 3                 # an entry untouched this long is due, unless the person's setting says another number
HOUR = (4, 0)            # the night's check is due from this time, on this machine's clock (after the backup's 3:30)
LOOK = 600               # how often the watcher asks whether the night's check is due
TEMP = Path("/tmp") / f"colony-{os.getuid()}"   # /tmp itself, not $TMPDIR, which is a console's own inside one
_running = threading.Event()


def temp_dir(root, make=False):
    """A project's own temp folder: stable, one per project (its folder's name, short, and a hash of its path), on
    /tmp's filesystem. make: created first, this user's alone (0700); None where it can't be had safely (a folder of
    that name that is a link, or another user's)."""
    root = Path(root)
    path = TEMP / f"{root.name[:24]}-{hashlib.sha1(str(root.resolve()).encode()).hexdigest()[:8]}"
    if not make:
        return path
    for d in (TEMP, path):
        try:
            d.mkdir(mode=0o700, exist_ok=True)
            st = os.lstat(d)
            if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid():
                return None                               # /tmp is everyone's: a planted link or folder is refused
            if stat.S_IMODE(st.st_mode) != 0o700:
                os.chmod(d, 0o700)
        except OSError:
            return None
    return path


def _ours(d):
    """A real folder of this user's, not a link: the console made it so; one found otherwise is not read."""
    try:
        st = os.lstat(d)
    except OSError:
        return False
    return stat.S_ISDIR(st.st_mode) and st.st_uid == os.getuid()


def _path():
    return board.home() / "maintenance.json"


def state():
    """{at, due, freed, projects: {root: {at, due, freed, done}}}: the last check and what each project had then."""
    try:
        got = json.loads(_path().read_text())
    except (OSError, ValueError):
        return {}
    return got if isinstance(got, dict) else {}


def _keep(s):
    from .codex_transfer import atomic_json
    board.home().mkdir(parents=True, exist_ok=True)
    atomic_json(_path(), s)


def allowed():
    """The days after which the person lets the sweep remove an untouched entry; 0 while removal is off (the gate)."""
    try:
        return max(0, int(board.registry()["settings"].get("scratch_clear") or 0))
    except (TypeError, ValueError):
        return 0


def due(now=None):
    """Whether the night's check is still to run: none since the last HOUR passed (a machine off then runs it when it
    is next on; a restart doesn't run it again)."""
    now = time.time() if now is None else now
    t = time.localtime(now)
    night = time.mktime((t.tm_year, t.tm_mon, t.tm_mday, HOUR[0], HOUR[1], 0, 0, 0, -1))
    if now < night:
        night -= 86400
    return (state().get("at") or 0) < night


def running():
    return _running.is_set()


def daily():
    """The watcher's thread: the check, and nothing it raises reaches the watcher."""
    if _running.is_set():
        return
    _running.set()
    try:
        check()
    except Exception:
        pass
    finally:
        _running.clear()


def check(now=None):
    """Each element of the check, in turn."""
    for element in ELEMENTS:
        element(now)


# --- the scratch sweep
def _within(path, folder):
    path, folder = str(path), str(folder).rstrip("/")
    return path == folder or path.startswith(folder + "/")


def _done(root):
    """How many of its roadmap's items are finished."""
    try:
        return sum(1 for i in board.items(board.roadmap(root)).values() if i["state"] == "done")
    except Exception:
        return 0


def _idle_since(root, at):
    """It took no turn since `at`, as near as colony can tell with no model (hibernate.last_turn)."""
    from . import console, hibernate
    try:
        return hibernate.last_turn(root, console.session_name(root)) <= at
    except Exception:
        return False


def _held(folders):
    """Every path a running program works in, runs from or holds open, within these folders: /proc's cwd, exe and fd
    links, those it can't read passed over."""
    out, folders = set(), [os.path.realpath(f) for f in folders]
    try:
        pids = [d.path for d in os.scandir("/proc") if d.name.isdigit()]
    except OSError:
        return out
    for pid in pids:
        links = [f"{pid}/cwd", f"{pid}/exe"]
        try:
            links += [f.path for f in os.scandir(f"{pid}/fd")]
        except OSError:
            pass
        for link in links:
            try:
                p = os.readlink(link).removesuffix(" (deleted)")
            except OSError:
                continue
            if p.startswith("/") and any(_within(p, f) for f in folders):
                out.add(p)
    return out


def _untouched(path, cutoff):
    """Nothing in it changed since cutoff (its newest mtime or ctime: an archive unpacked today keeps old mtimes),
    walked without following a link, and stopping at the first that did. One it can't read is not judged untouched."""
    try:
        st = os.lstat(path)
    except OSError:
        return False
    if max(st.st_mtime, st.st_ctime) >= cutoff:
        return False
    if not stat.S_ISDIR(st.st_mode):
        return True
    stack = [path]
    while stack:
        try:
            it = os.scandir(stack.pop())
        except OSError:
            return False
        with it:
            for x in it:
                try:
                    s = x.stat(follow_symlinks=False)
                except OSError:
                    continue
                if max(s.st_mtime, s.st_ctime) >= cutoff:
                    return False
                if stat.S_ISDIR(s.st_mode):
                    stack.append(x.path)
    return True


def _folders(roots):
    """{root: [folders whose entries the sweep looks at]}: its temp folder, then what each program keeps for it."""
    from . import providers
    out = {r: [temp_dir(r)] if _ours(TEMP) and _ours(temp_dir(r)) else [] for r in roots}
    for prov in providers.PROVIDERS.values():
        try:
            for r, fs in prov.scratch(roots).items():
                out.setdefault(r, []).extend(fs)
        except Exception:
            pass
    return {r: [os.path.realpath(f) for f in fs if os.path.isdir(f)] for r, fs in out.items()}


def _entries(folders):
    """Each top-level entry of each folder, less one that holds another of the folders (swept a level down there:
    Claude Code's own temp folder inside a project's is always fresh while it runs)."""
    out = []
    for f in folders:
        try:
            names = sorted(os.listdir(f))
        except OSError:
            continue
        for n in names:
            p = os.path.join(f, n)
            if not any(g != f and _within(g, p) for g in folders):
                out.append((f, p))
    return out


# --- what is spared, though untouched: from what the projects said they keep in temp (R210, Nov 29)
def _live(root):
    """The names of its programs' scratch entries that are its current conversation's (Provider.live_scratch)."""
    from . import providers
    out = set()
    for prov in providers.PROVIDERS.values():
        try:
            out |= set(prov.live_scratch(root))
        except Exception:
            pass
    return out


def _notes(root):
    """{item: text} of the notes an open item keeps: its files in roadmap/ (R#.md, and others named for it, as
    R6-proxies-brief.md) while it is not done, and the running notes."""
    import re
    from . import lead, worknotes
    out, items = {}, {}
    try:
        items = board.items(board.roadmap(root))
        for f in sorted((lead.plan_path(root).parent / lead.DETAILS).glob("R*.md")):
            iid = (re.match(r"R\d+(?!\d)", f.name) or [None])[0]
            if iid in items and items[iid]["state"] != "done":
                try:
                    out[iid] = (out.get(iid, "") + "\n" + f.read_text(errors="replace")).strip()
                except OSError:
                    pass
    except Exception:
        pass
    try:
        for f in sorted(worknotes.folder(root).glob("*.md")):
            if (items.get(f.stem) or {}).get("state") == "done":
                continue                              # a done item's running notes keep nothing in temp
            try:
                out[f.stem] = (out.get(f.stem, "") + "\n" + f.read_text(errors="replace")).strip()
            except OSError:
                pass
    except OSError:
        pass
    return out


def _cited(path, notes):
    """The item whose notes name this entry, or a path inside it, as written: the first, or None."""
    import re
    said = re.compile(re.escape(path) + r"(?![\w.-])")
    return next((iid for iid, text in notes.items() if said.search(text)), None)


def _worktrees(path):
    """The git worktrees inside an entry (a folder holding a .git file), not looked into further once found."""
    out, stack = [], [path]
    while stack:
        d = stack.pop()
        git = os.path.join(d, ".git")
        try:
            if stat.S_ISREG(os.lstat(git).st_mode):
                out.append(d)
                continue
        except OSError:
            pass
        try:
            with os.scandir(d) as it:
                stack += [x.path for x in it if x.is_dir(follow_symlinks=False)]
        except OSError:
            pass
    return out


def _dirty(tree):
    """Whether a worktree holds work not committed, untracked files too; one git can't answer for is taken as so."""
    import subprocess
    try:
        said = subprocess.run(["git", "--no-optional-locks", "-C", tree, "status", "--porcelain"],
                              capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return True
    return said.returncode != 0 or bool(said.stdout.strip())


def _repository(tree):
    """The git folder of the repository a worktree belongs to, from the gitdir its .git file names."""
    try:
        line = Path(tree, ".git").read_text().strip()
    except OSError:
        return None
    if not line.startswith("gitdir:"):
        return None
    gitdir = Path(tree, line[7:].strip()).resolve()
    return str(gitdir.parent.parent) if gitdir.parent.name == "worktrees" else None


def _prune(trees):
    """git's list of worktrees put right in each repository whose worktree was removed."""
    import subprocess
    for repo in {r for r in trees if r}:
        try:
            subprocess.run(["git", "--git-dir", repo, "worktree", "prune"], capture_output=True, timeout=10)
        except (OSError, subprocess.TimeoutExpired):
            pass


def _tell(root, fresh, days):
    """Paths spared and not yet told, [(path, why)], named to the project's agent in one quiet mail from colony (a
    note where messaging between projects is off). The paths told, to be kept so each is said once."""
    from . import mail
    if not fresh:
        return []
    lines = "\n".join(f"- {p}: {why}" for p, why in fresh)
    text = (f"The daily maintenance check found these in temp, where it clears what nothing has touched for {days} "
            f"days (once the person allows it):\n{lines}\nIt spares them while that holds, and says so once. What must "
            "last belongs in the project, e.g. .board/work/ (colony keeps .board/ out of git); nothing to answer.")
    try:
        mail.send(mail.address(root), text, quiet=True, by="colony")
    except Exception:
        try:
            board.add_note(root, None, text, author="colony", quiet=True, kind="maintenance")
        except Exception:
            return []
    return [p for p, _ in fresh]


def _clear(folder, path, folders):
    """Remove one due entry, only while the person allows it, and only a direct entry of one of the folders, a link
    removed as itself. Whether it is gone."""
    if not allowed():
        return False
    parent, name = os.path.split(path)
    if name in ("", ".", "..") or parent != folder or folder not in folders or os.path.realpath(parent) != folder:
        return False
    target = os.path.join(folder, name)
    try:
        if os.path.islink(target) or not os.path.isdir(target):
            os.unlink(target)
        else:
            shutil.rmtree(target)
    except OSError:
        pass
    return not os.path.lexists(target)


def sweep(now=None):
    """The scratch sweep over every project on the board; what it found kept in maintenance.json."""
    from . import resources
    now = time.time() if now is None else now
    days = allowed()
    cutoff = now - (days or DAYS) * 86400
    was = state()
    kept = dict(was.get("projects") or {})
    told = dict(was.get("told") or {})                # {root: [paths named to its agent]}: each said once
    roots = [r for r in board.projects() if r.exists()]
    # the night's check is marked begun first: one that fails part way is not run again every few minutes
    _keep(dict(was, at=now))
    folders = _folders(roots)
    held = _held([f for fs in folders.values() for f in fs])
    for r in roots:
        last, done = kept.get(str(r)), _done(r)
        if last and not (last.get("due") or {}).get("count") and done == last.get("done") \
                and _idle_since(r, last.get("at") or 0):
            continue                                  # the person's rule: idle, nothing finished, nothing left due
        fs = folders.get(r) or []
        found = [(f, p) for f, p in _entries(fs)
                 if _untouched(p, cutoff) and not any(_within(h, p) for h in held)]
        live, notes, said = _live(r), _notes(r), set(told.get(str(r)) or ())
        spared, due, trees, tell = {}, [], {}, []
        for f, p in found:
            why = kind = None
            if os.path.basename(p) in live and f != os.path.realpath(temp_dir(r)):
                kind = "live"                         # the conversation its console runs or would resume
            elif iid := _cited(p, notes):
                kind, why = "cited", f"named in {iid}'s notes, an item still open"
            else:
                wt = _worktrees(p)
                dirty = next((t for t in wt if _dirty(t)), None)
                if dirty:
                    kind, why = "dirty", f"holds a git worktree with work not committed ({dirty})"
                trees[p] = [_repository(t) for t in wt]
            if kind:
                spared.setdefault(kind, []).append(p)
                if why and p not in said:
                    tell.append((p, why))
            else:
                due.append((f, p))
        said = {p for p in said if os.path.lexists(p)} | set(_tell(r, tell, days or DAYS))
        told[str(r)] = sorted(said)
        sizes = resources._sizes([p for _, p in found]) if found else {}
        freed = [p for f, p in due if days and _clear(f, p, fs)]
        _prune([repo for p in freed for repo in trees.get(p, ())])
        left = [p for _, p in due if p not in freed]
        kept[str(r)] = {"at": now, "done": done,
                        "due": {"bytes": sum(sizes.get(p, 0) for p in left), "count": len(left)},
                        "freed": {"bytes": sum(sizes.get(p, 0) for p in freed), "count": len(freed)},
                        "spared": {k: {"bytes": sum(sizes.get(p, 0) for p in ps), "paths": ps} for k, ps in spared.items()}}
    kept = {k: v for k, v in kept.items() if k in {str(r) for r in roots}}
    told = {k: v for k, v in told.items() if k in kept and v}
    total = lambda what, rows: {u: sum((row.get(what) or {}).get(u, 0) for row in rows) for u in ("bytes", "count")}
    # what is due is each project's as of its last sweep; what was freed, tonight's alone
    out = dict(at=now, removal=days, projects=kept, told=told, due=total("due", kept.values()),
               freed=total("freed", [v for v in kept.values() if v.get("at") == now]))
    _keep(out)
    return out


# --- the program facts colony rests on (R238): providers.FACTS, read each night, and the texts that rest on them
def _facts_path():
    return board.home() / "facts.json"


def facts_state():
    """{facts: {key: {value, saw, at, version} and, while its probe errs, unknown and tried}, past: [texts said past]}"""
    try:
        got = json.loads(_facts_path().read_text())
    except (OSError, ValueError):
        return {}
    return got if isinstance(got, dict) else {}


def _keep_facts(s):
    from .codex_transfer import atomic_json
    board.home().mkdir(parents=True, exist_ok=True)
    atomic_json(_facts_path(), s)


def _tell_colony(text, kind):
    """One note to colony's own agent, where colony's own folder is a project on the board; whether it was left."""
    from .providers import SOURCE
    try:
        own = next((r for r in board.projects(adopt=False) if Path(r).resolve() == SOURCE.resolve()), None)
        if own is None:
            return False
        board.add_note(own, None, text, author="colony", quiet=True, kind=kind)
    except Exception:
        return False
    return True


def facts(now=None):
    """Each fact's probe, once a night (no model: the programs run against a stand-in for their API, or their files and
    schema are read). A reading other than the last on record (none yet: other than what colony was built on, the
    fact's expect) is one note to colony's own agent, naming the fact, both readings and what rests on it; then it is
    on record, so it is said once. A probe that errs, or a program not here, is unknown: kept apart, never a change."""
    from . import providers
    now = time.time() if now is None else now
    s = facts_state()
    seen, versions = s.setdefault("facts", {}), {}
    for f in providers.FACTS:
        if not f.probe:
            continue
        p, was = providers.get(f.program), seen.get(f.key) or {}
        try:
            if not providers.installed(p):
                raise LookupError(f"{p.label} is not installed here")
            if f.program not in versions:
                versions[f.program] = p.version() or ""
            value, saw = getattr(p, f.probe)()
        except Exception as err:
            seen[f.key] = dict(was, unknown=f"{type(err).__name__}: {err}"[:400], tried=now)
            continue
        before = was["value"] if "value" in was else f.expect
        if value != before and not _tell_colony(_changed(f, p, versions[f.program], was, before, saw), "fact") \
                and "value" in was:
            continue                                  # no one to tell: the change waits on record for when there is
        seen[f.key] = {"value": value, "saw": saw, "at": now, "version": versions[f.program]}
    _keep_facts(s)
    return s


def _changed(f, p, version, was, before, saw):
    """The note of a changed fact: the fact, what its probe saw before and now, and what rests on it."""
    then = (was.get("saw") or json.dumps(before)) + (f" ({was['version']})" if was.get("version") else
                                                     " (as colony was built on it)")
    return (f"A program fact colony rests on has changed ({p.label}, {version or 'version unknown'}; {f.key} in "
            f"providers.FACTS): {f.says}\nIt read: {then}. It reads now: {saw}.\nWhat rests on it: {f.rests}.\n"
            f"Found in: {f.source}.\nCheck what rests on it against the program as it is now and fix what no longer "
            "holds; then bring the fact's words and expect in providers.FACTS to what it is now.")


def _session_start(root):
    """What colony hands a project's agent at each session start before anything delivered (cli.cmd_notes' standing
    parts: its helper tiers, its role, the person's rules, its nest), whole, as before cli._fit shortens it."""
    from . import bench, lead, nest, rules
    return "\n\n".join(filter(None, [bench.plan_text(root), lead.role_text(root), rules.session_text(root),
                                     nest.session_text(root)]))


def start_texts(now=None):
    """Each text colony hands at a start or a prompt, by its hooks, measured against what its program hands the agent
    whole (Provider.hook_shown, a fact in providers.FACTS): the most any of them hands (context.OUTPUT_BUDGET, within
    which cli._fit keeps a start's and a prompt's notes and context.py a restoration), and each project's session start
    as built, before _fit shortens it. One note to colony's own agent names those newly past; each is said once while it
    stays past. Lines typed into a console are not hooks' text, and are shown whole."""
    from . import context, providers
    sizes = {}                                            # {name: (bytes, the program, what it is)}
    for key, p in providers.PROVIDERS.items():
        if p.hook_shown and providers.installed(p):
            sizes[f"budget:{key}"] = (context.OUTPUT_BUDGET, p, "context.OUTPUT_BUDGET, the most any colony hook hands "
                                      "(a session start, a prompt's notes, a restoration)")
    for r in board.projects(adopt=False):
        try:
            p = providers.of(r)
            if p.hook_shown:
                sizes[f"start:{r}"] = (len(_session_start(r).encode()), p, f"{Path(r).name}'s session start (its "
                                       "tiers, role, rules and nest, before cli._fit shortens it)")
        except Exception:
            continue
    s = facts_state()
    past = {k for k, (n, p, _) in sizes.items() if n > p.hook_shown}
    new = sorted(past - set(s.get("past") or ()))
    if new and not _tell_colony(
            "The daily start-text check: past what the program hands its agent whole of a hook's text "
            "(Provider.hook_shown):\n" + "\n".join(
                f"- {sizes[k][2]}: {sizes[k][0]:,} bytes, past {sizes[k][1].label}'s {sizes[k][1].hook_shown:,}"
                for k in new) + "\nPast it, a program hands its agent a preview or a cut text. Colony's hooks keep "
            "within context.OUTPUT_BUDGET: a session start past it is shortened by cli._fit, and what still runs over, "
            "delivered notes and mail among it, is left to a pointer to .board/handed-in.md.", "start-text"):
        past -= set(new)                                  # no one to tell: said when there is
    s.update(past=sorted(past), texts={k: n for k, (n, _, _) in sizes.items()}, texts_at=now or time.time())
    _keep_facts(s)
    return s


def reckon(now=None):
    """Each open milestone's count, and a lead told when its open items grew two weeks running (reckoning.py, R244)."""
    from . import reckoning
    try:
        reckoning.check(now)
    except Exception:
        pass


ELEMENTS = [sweep, facts, start_texts, reckon]   # the check's elements, in order: others join as they come up
