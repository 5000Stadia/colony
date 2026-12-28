"""The daily maintenance check (R210): run by colony's own code once a night, no model and no tokens. Its elements are
a list (ELEMENTS); others join it as they come up. The first is the scratch sweep; then the program facts colony
rests on (providers.FACTS, R238), the texts it hands at a start or a prompt against what each program shows, and
each open milestone's count of open items (reckoning.py, R244).

The sweep covers each project's temp folder (TMPDIR, console.ensure), provider scratch (Provider.scratch), and
direct entries in /tmp owned by this user. An entry is due when nothing in it has changed for DAYS days and no
running program works or holds a file inside it. Removing it is the person's call (the `scratch_clear` setting,
off unless they turn it on): until then the sweep only counts what it would free.

A project's own scratch waits while it is idle, with no item finished and nothing due at the last check. The shared
sweep still checks its references. Paths a Showcase, Library or running user service uses are protected, as are
project folders and active scratch leases.

Spared however long untouched, from what the projects said they keep in temp (Nov 29): the scratch of a project's
current conversation (one project reuses its drafts there), an entry an open item's notes name (one project's
evidence, another's staging), and one holding a git worktree with work not committed or commits on no branch (a
project's live builds, colony's own helpers' worktrees in a session's scratchpad). One whose files were read since it
last changed is still in use, though nothing is written there (one project's check scripts, Dec 27), and waits too.
The agent is told once of an entry named in notes or with unsaved work, while removal is off too: what must last
belongs in the project.

A project's work copies (linked git worktrees) with unsaved changes, untouched for a week, are put to it in one quiet
mail a week (R380): delete, or keep with a lease. One it hasn't answered for in two weeks has its changes kept in the
project's repository under refs/colony/kept/, whole, and then the copy goes. One that can't be kept so stays.
"""
import hashlib
import json
import os
import re
import shutil
import stat
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from . import board

DAYS = 1                 # an entry untouched this long is due, unless the person's setting says another number
HOUR = (4, 0)            # the night's check is due from this time, on this machine's clock (after the backup's 3:30)
LOOK = 600               # how often the watcher asks whether the night's check is due
TEMP = Path("/tmp") / f"colony-{os.getuid()}"   # /tmp itself, not $TMPDIR, which is a console's own inside one
# Where each project's temp folder is made since R380: colony's own space, which no restart and no system rule empties.
# Short on purpose: a socket's whole path has a limit of 108 characters, and browsers make theirs in here. None: TEMP,
# where the folders were before; those are still swept until nothing is left in them.
SAFE = Path.home() / ".colony"
WORK = SAFE
TEMP_RESERVED = re.compile(r"^(?:\.|systemd-private-|snap-private-tmp(?:$|-)|"
                           r"(?:tmux|ssh|codex-bwrap|pulse|dbus|runtime)(?:$|[-.]))")
OLD = 7 * 86400          # a work copy with unsaved changes is put to its project once untouched this long,
ASK_EVERY = 7 * 86400    # in one mail this often at most,
ASK_MOST = 40            # naming this many at most, the largest first
ANSWER = 14 * 86400      # and unanswered this long, its changes are kept in the project and the copy goes
KEEP_MOST = 50_000_000   # changed files past this many bytes are no thing to put in a repository: the copy stays
_running = threading.Event()


def temp_dir(root, make=False):
    """A project's own temp folder: stable, one per project (its folder's name, short, and a hash of its path). make:
    created first, this user's alone (0700); None where it can't be had safely (a folder of that name that is a link,
    or another user's)."""
    path = _named(WORK or TEMP, root)
    if not make:
        return path
    for d in (path.parent, path):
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


def _named(where, root):
    root = Path(root)
    return where / f"{root.name[:24]}-{hashlib.sha1(str(root.resolve()).encode()).hexdigest()[:8]}"


def temp_dirs(root):
    """Its temp folder, and the one it had inside /tmp before R380 while anything is left there: each only where it is
    a real folder of this user's, in one that is."""
    return [d for d in dict.fromkeys((temp_dir(root), _named(TEMP, root))) if _ours(d.parent) and _ours(d)]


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
    """Last sweep totals, project scratch by root, and direct temp scratch in shared (by root) and unclaimed."""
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
    """Paths held by /proc's cwd, exe and fd links, plus their ancestors for direct entry lookups."""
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
            if p.startswith("/") and any(board.path_within(p, f) for f in folders):
                while p != "/" and p not in out:
                    out.add(p)
                    p = os.path.dirname(p)
    return out


@dataclass
class _Entry:
    blocked: str = ""
    size: int = 0
    trees: list = field(default_factory=list)
    changed: float = 0.0
    read: float = 0.0                 # the last read of a file outside any worktree
    sessions: set = field(default_factory=set)


def _blocked(st, uid, device):
    if st.st_uid != uid:
        return "foreign"
    if stat.S_ISSOCK(st.st_mode):
        return "socket"
    if st.st_dev != device:
        return "mount"
    return ""


def _inspect(path, st, cutoff, uid, device, live=(), mounts=()):
    """Check age (including ctime), size, worktrees and reads in one walk without following links. Stop on a fresh
    file. A worktree's own files say nothing by being read: the nightly backup and git read them all."""
    entry, stack = _Entry(read=st.st_atime if stat.S_ISREG(st.st_mode) else 0.0), [(path, st, False)]
    try:
        while stack:
            p, s, tree = stack.pop()
            blocked = "mount" if p in mounts else _blocked(s, uid, device)
            if blocked:
                return _Entry(blocked)
            if max(s.st_mtime, s.st_ctime) >= cutoff:
                return _Entry("recent")
            entry.size += s.st_blocks * 512
            entry.changed = max(entry.changed, s.st_mtime, s.st_ctime)
            if os.path.basename(p) in live:
                entry.sessions.add(os.path.basename(p))
            if not stat.S_ISDIR(s.st_mode):
                continue
            below, read = [], 0.0
            with os.scandir(p) as children:
                for child in children:
                    s = child.stat(follow_symlinks=False)
                    if max(s.st_mtime, s.st_ctime) >= cutoff:
                        return _Entry("recent")
                    if child.name == ".git" and (stat.S_ISREG(s.st_mode) or stat.S_ISDIR(s.st_mode)):
                        entry.trees.append(p)
                        tree = True
                    if stat.S_ISDIR(s.st_mode):
                        below.append((child.path, s))
                    elif child.path in mounts:
                        return _Entry("mount")
                    elif blocked := _blocked(s, uid, device):
                        return _Entry(blocked)
                    else:
                        entry.size += s.st_blocks * 512
                        entry.changed = max(entry.changed, s.st_mtime, s.st_ctime)
                        if stat.S_ISREG(s.st_mode):
                            read = max(read, s.st_atime)
                        if child.name in live:
                            entry.sessions.add(child.name)
            stack += [(*b, tree) for b in below]
            if not tree:
                entry.read = max(entry.read, read)
    except OSError:
        return _Entry("unreadable")
    return entry


def _in_use(entry, cutoff):
    """Whether its files were read since the cutoff, well after its last change (a run reading what it just wrote is
    no later use). Linux may note a file's reads only once a day (relatime), hence the day more."""
    return entry.read >= cutoff - 86400 and entry.read > entry.changed + 3600


def _folders(roots):
    """{root: [folders whose entries the sweep looks at]}: its temp folder, then what each program keeps for it."""
    from . import providers
    out = {r: temp_dirs(r) for r in roots}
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
            if not any(g != f and board.path_within(g, p) for g in folders):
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
    said = re.compile(re.escape(path) + r"(?![\w.-])")
    return next((iid for iid, text in notes.items() if said.search(text)), None)


def _temp_citations(folder, names, notes):
    """Index direct temp names cited across projects, using the same path boundary as _cited."""
    prefix = re.compile(re.escape(folder + "/"))
    boundary = re.compile(r"[^\w.-]|$")
    longest = max(map(len, names), default=0)
    out = {}
    for root, items in notes.items():
        for iid, text in items.items():
            for match in prefix.finditer(text):
                start = match.end()
                for end in boundary.finditer(text, start, start + longest + 1):
                    name = text[start:end.start()]
                    if name in names:
                        out.setdefault(name, {}).setdefault(root, iid)
                    if end.group() == "/":
                        break
    return out


class _Protection:
    """Look up path references above or inside an entry without scanning every reference for every entry."""

    def __init__(self):
        self.paths, self.parents = {}, {}

    def add(self, path, kind, root=None, why=""):
        detail = kind, root, why
        for p in {os.path.abspath(path), os.path.realpath(path)}:
            self.paths.setdefault(p, set()).add(detail)
            while p != "/":
                p = os.path.dirname(p)
                self.parents.setdefault(p, set()).add(detail)

    def matches(self, path):
        out = self.parents.get(path, set()) | self.paths.get(path, set())
        while path != "/":
            path = os.path.dirname(path)
            # A service can work from / or /tmp without referring to every entry below it.
            out.update(ref for ref in self.paths.get(path, ()) if ref[0] in ("project", "lease"))
        return out


def _protections(roots, services, leases):
    from . import scratch
    protected = _Protection()
    projects = {root: {os.path.realpath(root), os.path.realpath(board.workdir(root))} for root in roots}
    for root in roots:
        for path in projects[root]:
            protected.add(path, "project", root)
        for path, kind in scratch.links(root):
            label = "what was shown" if kind == "showcase" else "the Library"
            protected.add(path, kind, root, f"linked from {label}. Keep the linked files in the project folder")
    for unit, paths in (services or {}).items():
        owners = {root for root, fs in projects.items()
                  if any(board.path_within(os.path.realpath(p), f) for p in paths for f in fs)}
        for path in paths:
            for owner in owners or {None}:
                protected.add(path, "service", owner,
                              f"used by the running user service {unit}. Keep demo files in the project folder")
    by_path = {os.path.realpath(r): r for r in roots}
    for lease in leases:
        protected.add(lease["path"], "lease", by_path.get(lease["project"]))
    return protected


def _protected_kind(matches):
    kinds = {kind for kind, _, _ in matches}
    return next((kind for kind in ("project", "showcase", "library", "service", "lease") if kind in kinds), "")


def _protection_notices(matches, path, notices, fallback):
    for kind, owner, why in sorted(matches, key=lambda m: (m[0], str(m[1]), m[2])):
        if kind in ("showcase", "library", "service") and (owner or fallback) in notices:
            notices[owner or fallback].append((path, why))


def _dirty(tree):
    """What a worktree holds that would go with it, in words, or "": work not committed (untracked files too), or
    commits no branch or tag has. One git can't answer for is taken as so."""
    import subprocess

    def git(*args):
        try:
            said = subprocess.run(["git", "--no-optional-locks", "-c", "core.fsmonitor=false", "-C", tree, *args],
                                  capture_output=True, timeout=10)
        except (OSError, subprocess.TimeoutExpired):
            return True
        return said.returncode != 0 or bool(said.stdout.strip())
    if git("status", "--porcelain", "--untracked-files=all"):
        return "work not committed"
    if _repository(tree) and git("rev-list", "-n", "1", "HEAD", "--not", "--branches", "--tags", "--remotes"):
        return "commits on no branch"
    return ""


def _unsaved(trees):
    """The first of these worktrees holding something that would be lost, and what: (tree, words), or None."""
    return next(((tree, why) for tree in trees if (why := _dirty(tree))), None)


def _old_copy(entry, now):
    """A work copy its project is asked about: untouched for a while, every worktree in it linked to a repository."""
    return now - entry.changed >= OLD and bool(entry.trees) and all(_repository(t) for t in entry.trees)


def _keep_changes(tree, name, now):
    """What a worktree holds that its repository doesn't, kept there: a commit on its HEAD with every changed and new
    file (what was staged apart, as a second parent), under refs/colony/kept/. The ref, "" where nothing is unsaved, or
    None where it can't be kept whole. The worktree is only read."""
    import subprocess
    import tempfile
    if not _dirty(tree):
        return ""
    with tempfile.TemporaryDirectory() as aside:
        index = os.path.join(aside, "index")
        env = {**{k: v for k, v in os.environ.items() if not k.startswith("GIT_")}, "GIT_INDEX_FILE": index,
               **{f"GIT_{who}_{what}": v for who in ("AUTHOR", "COMMITTER")
                  for what, v in (("NAME", "Colony"), ("EMAIL", "colony@localhost"))}}

        def git(*args, own=False):
            got = subprocess.run(["git", "--no-optional-locks", "-c", "core.fsmonitor=false", "-c", "core.hooksPath=/dev/null",
                                  "-C", tree, *args], capture_output=True, timeout=120, check=True,
                                 env={k: v for k, v in env.items() if k != "GIT_INDEX_FILE"} if own else env)
            return os.fsdecode(got.stdout)
        try:
            head = git("rev-parse", "--verify", "HEAD^{commit}", own=True).strip()
            shutil.copyfile(os.path.join(tree, git("rev-parse", "--git-path", "index", own=True).strip()), index)
            changed = {*git("diff", "--name-only", "-z", "HEAD").split("\0"),
                       *git("ls-files", "--others", "--exclude-standard", "-z").split("\0")} - {""}
            if sum(os.lstat(p).st_size for c in changed if os.path.lexists(p := os.path.join(tree, c))) > KEEP_MOST:
                return None
            parents, staged = ["-p", head], git("write-tree").strip()
            git("add", "-A")
            whole = git("write-tree").strip()
            if git("diff-files", "--name-only") or git("ls-files", "--others", "--exclude-standard"):
                return None                                   # something in it did not go in
            say = f"Unsaved work in {tree}, kept by Colony before the copy was cleared"
            if staged not in (whole, git("rev-parse", "HEAD^{tree}").strip()):
                parents += ["-p", git("commit-tree", staged, "-p", head, "-m", f"{say}: what was staged").strip()]
            commit = head if whole == git("rev-parse", "HEAD^{tree}").strip() and len(parents) == 2 else \
                git("commit-tree", whole, *parents, "-m", say).strip()
            ref = f"refs/colony/kept/{time.strftime('%Y-%m-%d', time.localtime(now))}/" + \
                re.sub(r"[^A-Za-z0-9_-]+", "-", name).strip("-")
            git("update-ref", ref, commit, "")                # never over one already there
            return ref
        except (OSError, subprocess.SubprocessError):
            return None


def _repository(tree):
    """The git folder of the repository a worktree belongs to, from the gitdir its .git file names."""
    try:
        with Path(tree, ".git").open() as marker:
            line = marker.readline(8192).strip()
    except (OSError, UnicodeError):
        return None
    if not line.startswith("gitdir:"):
        return None
    try:
        gitdir = Path(tree, line[7:].strip()).resolve()
    except (OSError, RuntimeError, ValueError):
        return None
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
    age = "24 hours" if days == 1 else f"{days} days"
    text = (f"Colony kept these temporary files and folders after {age} without changes. "
            f"Each stays protected while the reason listed applies.\n{lines}\n"
            "Keep lasting work in the project, for example in .board/work/ which stays out of Git. "
            "No reply needed.")
    try:
        mail.send(mail.address(root), text, quiet=True, by="colony")
    except Exception:
        try:
            board.add_note(root, None, text, author="colony", quiet=True, kind="maintenance")
        except Exception:
            return []
    return [p for p, _ in fresh]


def _clear(folder, path, days, was, now):
    """Remove one due entry, only while the person allows it, and only a direct entry of one of the folders, a link
    removed as itself. Return which sweep total it belongs in."""
    from . import scratch
    parent, name = os.path.split(path)
    if name in ("", ".", "..") or parent != folder or os.path.realpath(parent) != folder:
        return "due"
    with board.board_lock(scratch.LEASES):
        if not days or allowed() != days:
            return "due"
        if any(board.path_within(row["path"], path) or board.path_within(path, row["path"])
               for row in scratch.leases(max(now, time.time()))):
            return "lease"
        try:
            st = os.lstat(path)
            if (st.st_dev, st.st_ino, st.st_ctime_ns) != (was.st_dev, was.st_ino, was.st_ctime_ns):
                return "due"
            if stat.S_ISDIR(st.st_mode):
                shutil.rmtree(path)
            else:
                os.unlink(path)
        except OSError:
            pass
        return "due" if os.path.lexists(path) else "freed"


def _mounts():
    """Mount points in this process's view, including bind mounts on the same device."""
    try:
        return {re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), line.split()[4])
                for line in Path("/proc/self/mountinfo").read_text(errors="surrogateescape").splitlines()}
    except OSError:
        return set()


def _ask(root, copies, was, now):
    """The week's one mail to a project about its old work copies with unsaved changes: copies {path: (size, last
    change, what is unsaved)}, was: the record of the last. The new record: when it was last asked, and since when about each path."""
    from . import mail
    since = {p: t for p, t in (was.get("since") or {}).items() if p in copies}
    fresh = sorted((p for p in copies if p not in since), key=lambda p: -copies[p][0])[:max(0, ASK_MOST - len(since))]
    out = dict(at=was.get("at") or 0, since=since)
    if not fresh or now - out["at"] < ASK_EVERY - 3600:
        return out
    day = lambda t: time.strftime("%b %d", time.localtime(t)).replace(" 0", " ")
    lines = "\n".join(f"- {p} ({copies[p][0] / 1e6:.0f} MB, last changed {day(copies[p][1])}: {copies[p][2]})" for p in fresh)
    text = (f"These old work copies of yours hold work that is saved nowhere else. Which can go? You know best.\n{lines}\n"
            "Delete those you don't need: colony scratch --clear PATH PATH …  Keep one you do: colony scratch --keep PATH "
            f"--for 14d --why \"…\"  Any still here on {day(now + ANSWER)} has its changes kept in your repository under "
            "refs/colony/kept/, and then the copy goes. Make new copies in $TMPDIR, your own folder, not straight in /tmp. "
            "No reply needed.")
    try:
        mail.send(mail.address(root), text, quiet=True, by="colony")
    except Exception:
        return out
    return dict(at=now, since={**since, **dict.fromkeys(fresh, now)})


def _row(now):
    return dict(at=now, due=dict(count=0, bytes=0), freed=dict(count=0, bytes=0), spared={})


def _spare(row, kind, path, size):
    spare = row["spared"].setdefault(kind, dict(bytes=0, paths=[]))
    spare["paths"].append(path)
    spare["bytes"] += size


def _finish(row, candidates, days, held=()):
    pruned = []
    for folder, path, st, size, repos, *unsaved in candidates:
        if path in held:
            _spare(row, "held", path, size)
            continue
        refs = []
        for tree in unsaved[0] if unsaved and days else ():
            ref = _keep_changes(tree, os.path.relpath(tree, folder), row["at"])
            if ref is None:
                break
            refs += [ref] * bool(ref)
        else:
            tree = None
        if tree is not None:
            _spare(row, "dirty", path, size)
            continue
        if refs:
            row.setdefault("kept", []).append(dict(path=path, refs=refs, repo=repos[0]))
        kind = _clear(folder, path, days, st, row["at"]) if days else "due"
        if kind == "lease":
            _spare(row, kind, path, size)
            continue
        count = row[kind]
        count["count"] += 1
        count["bytes"] += size
        if kind == "freed":
            pruned.extend(repos)
    _prune(pruned)


def _temp_entries(folder, managed, mounts, skipped):
    """Direct entries of shared temp, excluding system names and anything the user doesn't own."""
    try:
        device = os.stat(folder).st_dev
        with os.scandir(folder) as entries:
            for entry in entries:
                if entry.name in managed:
                    reason = "managed"
                elif TEMP_RESERVED.match(entry.name):
                    reason = "reserved"
                elif entry.path in mounts:
                    reason = "mount"
                else:
                    try:
                        st = entry.stat(follow_symlinks=False)
                    except OSError:
                        reason = "unreadable"
                    else:
                        reason = _blocked(st, os.getuid(), device)
                        if not reason:
                            yield entry.name, st
                            continue
                skipped[reason] = skipped.get(reason, 0) + 1
    except OSError:
        return


def shared_entries(roots, folders, mounts, skipped):
    """The user's direct temporary entries outside project folders and provider-managed storage."""
    from . import providers
    folder = os.path.realpath(TEMP.parent)
    managed = [board.home(), *roots, *(board.workdir(r) for r in roots)]
    managed += [p.scratch_container() for p in providers.PROVIDERS.values()]
    managed += [f for fs in folders.values() for f in fs]
    prefix = folder + "/"
    managed_paths = {path for p in managed if p is not None for path in (os.path.abspath(p), os.path.realpath(p))}
    managed = {p[len(prefix):].split("/", 1)[0] for p in managed_paths if p.startswith(prefix)} | {TEMP.name}
    return folder, dict(_temp_entries(folder, managed, mounts, skipped))


def _shared_sweep(now, days, cutoff, folders, notes, live, held, mounts, notices, protected, late=(), old=None):
    """Sweep direct temp entries, attributing only those with an identifiable project."""
    skipped = {}
    folder, entries = shared_entries(notes, folders, mounts, skipped)
    citations = _temp_citations(folder, entries, notes)
    sessions, workdirs = {}, {}
    for root, names in live.items():
        for name in names:
            sessions.setdefault(name, set()).add(root)
        tree = board.workdir(root)
        repo = _repository(tree) if (tree / ".git").is_file() else os.path.realpath(tree / ".git")
        if repo:
            workdirs.setdefault(repo, set()).add(root)
    rows, due = {None: _row(now)}, {}
    for name, st in sorted(entries.items()):
        path = os.path.join(folder, name)
        matches = protected.matches(path)
        kind = _protected_kind(matches)
        if kind == "project":
            skipped[kind] = skipped.get(kind, 0) + 1
            continue
        entry = _inspect(path, st, cutoff, os.getuid(), st.st_dev, sessions, mounts)
        if entry.blocked:
            skipped[entry.blocked] = skipped.get(entry.blocked, 0) + 1
            continue
        cited = citations.get(name, {})
        owners = set(cited) | {root for _, root, _ in matches if root is not None}
        for session in entry.sessions:
            owners.update(sessions[session])
        repos = [_repository(tree) for tree in entry.trees]
        if not owners:
            for repo in repos:
                owners.update(workdirs.get(repo, ()))
        root = next(iter(owners)) if len(owners) == 1 else None
        if root not in rows:
            rows[root] = _row(now)
        row = rows[root]
        if kind:
            _spare(row, kind, path, entry.size)
            _protection_notices(matches, path, notices, root)
        elif path in held:
            _spare(row, "held", path, entry.size)
        elif entry.sessions:
            _spare(row, "live", path, entry.size)
        elif cited:
            _spare(row, "cited", path, entry.size)
            for owner, iid in cited.items():
                notices[owner].append((path, f"named in {iid}'s notes, an item still open"))
        elif dirty := _unsaved(entry.trees):
            if copy := bool(days) and root is not None and _old_copy(entry, now):
                if old is not None:
                    old[root][path] = (entry.size, entry.changed, dirty[1])
                if path in late:
                    due.setdefault(root, []).append((folder, path, st, entry.size, repos, entry.trees))
                    continue
            _spare(row, "dirty", path, entry.size)
            if root is not None and not copy:
                notices[root].append((path, f"holds a git worktree with {dirty[1]} ({dirty[0]})"))
        elif _in_use(entry, cutoff):
            _spare(row, "read", path, entry.size)
        else:
            due.setdefault(root, []).append((folder, path, st, entry.size, repos))
    held_now = _held([folder]) if days and due else ()
    for root, candidates in due.items():
        _finish(rows[root], candidates, days, held_now)
    unclaimed = rows.pop(None)
    return {str(r): row for r, row in rows.items()}, unclaimed, skipped


def sweep(now=None):
    """Sweep project and shared scratch, keeping the results in maintenance.json."""
    from . import scratch
    now = time.time() if now is None else now
    days = allowed()
    cutoff = now - (days or DAYS) * 86400
    was = state()
    kept = dict(was.get("projects") or {})
    told = dict(was.get("told") or {})                # {root: [paths named to its agent]}: each said once
    roots = [r for r in board.projects(adopt=False) if r.exists()]
    # the night's check is marked begun first: one that fails part way is not run again every few minutes
    _keep(dict(was, at=now))
    folders = _folders(roots)
    held = _held({os.path.realpath(TEMP.parent), *(f for fs in folders.values() for f in fs)})
    notes = {r: _notes(r) for r in roots}
    live = {r: _live(r) for r in roots}
    notices = {r: [] for r in roots}
    asked = dict(was.get("asked") or {})              # {root: {at, since: {path: when it was asked about}}}
    late = {p for a in asked.values() for p, t in (a.get("since") or {}).items() if now - t >= ANSWER - 3600}
    old = {r: {} for r in roots}                      # each project's old work copies with unsaved changes tonight
    mounts = _mounts()
    services, leases = scratch.user_services(), scratch.leases(now)
    archived = [Path(p) for p in board.archived_off(roots) if Path(p).is_dir()]
    protected = _protections([*roots, *archived], services, leases)
    clear_days = days if services is not None else 0
    for r in roots:
        last, done = kept.get(str(r)), _done(r)
        fs = folders.get(r) or []
        leased = any(board.path_within(lease["path"], f) or board.path_within(f, lease["path"])
                     for lease in [*leases, *(was.get("leases") or ())] for f in fs)
        if last and not leased and not (last.get("due") or {}).get("count") \
                and not {"read", "dirty"} & set(last.get("spared") or {}) and done == last.get("done") \
                and _idle_since(r, last.get("at") or 0):
            continue                                  # private scratch waits until the project has done more work
        row, candidates = dict(_row(now), done=done), []
        own = {os.path.realpath(d) for d in temp_dirs(r)}
        devices = {}
        for f, p in _entries(fs):
            matches = protected.matches(p)
            kind = _protected_kind(matches)
            if kind == "project" or (p in held and not kind):
                continue
            try:
                if f not in devices:
                    devices[f] = os.stat(f).st_dev
                st = os.lstat(p)
            except OSError:
                continue
            entry = _inspect(p, st, cutoff, os.getuid(), devices[f], mounts=mounts)
            if entry.blocked:
                continue
            if kind:
                _spare(row, kind, p, entry.size)
                _protection_notices(matches, p, notices, r)
            elif os.path.basename(p) in live[r] and f not in own:
                _spare(row, "live", p, entry.size)
            elif iid := _cited(p, notes[r]):
                _spare(row, "cited", p, entry.size)
                notices[r].append((p, f"named in {iid}'s notes, an item still open"))
            elif dirty := _unsaved(entry.trees):
                if copy := bool(days) and _old_copy(entry, now):
                    old[r][p] = (entry.size, entry.changed, dirty[1])
                    if p in late:
                        candidates.append((f, p, st, entry.size, [_repository(t) for t in entry.trees], entry.trees))
                        continue
                _spare(row, "dirty", p, entry.size)
                if not copy:
                    notices[r].append((p, f"holds a git worktree with {dirty[1]} ({dirty[0]})"))
            elif _in_use(entry, cutoff):
                _spare(row, "read", p, entry.size)
            else:
                candidates.append((f, p, st, entry.size, [_repository(t) for t in entry.trees]))
        _finish(row, candidates, clear_days)
        kept[str(r)] = row
    shared, unclaimed, skipped = _shared_sweep(now, clear_days, cutoff, folders, notes, live, held, mounts, notices,
                                              protected, late, old)
    kept = {str(r): kept[str(r)] for r in roots if str(r) in kept}
    next_told = {}
    for r in roots:
        said = {p for p in told.get(str(r), ()) if os.path.lexists(p)}
        fresh = {}
        for p, why in notices[r]:
            if p not in said:
                fresh.setdefault(p, []).append(why)
        said.update(_tell(r, [(p, ". ".join(dict.fromkeys(why))) for p, why in fresh.items()], days or DAYS))
        if said:
            next_told[str(r)] = sorted(said)
    if days:                                          # with removal off nothing goes, so there is nothing to ask
        asked = {str(r): a for r in roots if (a := _ask(r, {p: v for p, v in old[r].items() if os.path.lexists(p)},
                                                        asked.get(str(r)) or {}, now)) and a["at"]}
    total = lambda what, rows: {u: sum((row.get(what) or {}).get(u, 0) for row in rows) for u in ("bytes", "count")}
    # what is due is each project's as of its last sweep; what was freed, tonight's alone
    rows = [*kept.values(), *shared.values(), unclaimed]
    out = dict(at=now, removal=days, projects=kept, shared=shared, unclaimed=unclaimed, temp_skipped=skipped,
               leases=scratch.leases(now), services_checked=services is not None, told=next_told, asked=asked, due=total("due", rows),
               freed=total("freed", [v for v in rows if v.get("at") == now]))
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
    """Each open milestone's count of open items, kept for the page and the plan reading (reckoning.py, R244)."""
    from . import reckoning
    try:
        reckoning.check(now)
    except Exception:
        pass


ELEMENTS = [sweep, facts, start_texts, reckon]   # the check's elements, in order: others join as they come up
