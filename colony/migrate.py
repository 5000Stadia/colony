"""Migrate and go: everything colony keeps, carried in one archive to a fresh install under the same username, and back
in place there as if colony had just restarted (R127). The person, 2026-10-28: "I am wanting to make sure we have a data
folders-like migrate and go structure so I can drag and drop to a fresh deployment and it functions similarly as if I
just restarted", and "I might just wipe the drive - install the best linux distro for this and redeploy colony with
migration".

    colony migrate --list            what a pack takes, part by part, with sizes, and what it leaves out; writes nothing
    colony migrate --pack DIR        one archive (.tar.zst; .tar.gz where zstd is missing) and its manifest into DIR,
                                     with the program to unpack it with (colony.pyz); the archive is then read back whole
    colony migrate --unpack ARCHIVE  on the new machine: everything back at its own path (under this home folder,
                                     where it was packed under another), then what belongs to the machine made again,
                                     and what to sign in to

A pack takes colony's home, every project folder on the board and on its Archived shelf (they come back from there),
each one's conversations (Claude Code's folders of them, an old install's steward's too; Codex's are in colony's home), and the
colony program's own checkout with its git history. It leaves out what the new machine makes again (a Python
environment, node_modules, caches, the voice's model) and every sign-in and key, which the person enters again there.
An archive and not loose files: the disk it goes on may keep neither permissions nor links (NTFS). Paths are kept
whole, so the same username unpacks everything in place. Under another home folder, what was under the old one comes
back at the same place under this one, and everything colony keeps is re-pointed from the old paths to the new in one
journaled pass: its records, each project's program histories, the folders named by a hash of a path, git worktrees.
"""
import calendar
import copy
import io
import json
import os
import re
import shlex
import shutil
import socket
import stat
import subprocess
import sys
import tarfile
import time
from pathlib import Path

from . import board

FORMAT = 1
MANIFEST = "COLONY-MIGRATE.json"     # the archive's first member: what it holds, read before anything is unpacked
CACHE_TAG = b"Signature: 8a477f597d28d172789f06886806bc55"   # a folder that says it is a cache (bford.info/cachedir)
# Files a project keeps that look like keys: packed as they are (the project needs them to run), and named, so the
# person knows the archive holds them. Seen: Kernos's .env, credentials.json and secrets/*.key.
KEYLIKE = re.compile(r"^(\.env(\.(?!example$|sample$|template$).+)?|.+\.(pem|key|p12|pfx)|credentials.*\.json"
                     r"|id_(rsa|ed25519|ecdsa)|\.netrc|\.pgpass)$")
CODEX_CACHES = ("cache", "tmp", ".tmp", "shell_snapshots")   # in each of colony's Codex homes: Codex fetches or makes
                                                             # them again (.tmp: its ~100 MB plugin clone)
ZSTD_MAGIC = b"\x28\xb5\x2f\xfd"     # how a zstd stream begins, whatever its file is called
PROGRESS = 30                        # seconds between the lines a long pack says how far it has got


def into_colony(say=print):
    """Change the still colony to ~/Colony, resuming any interrupted change-over."""
    from . import layout
    return layout.into_colony(say)


def _tracked(root):
    """The project's files under git: a key already committed is in its history, and moving a tracked file (or a source
    folder that happens to be called secrets/) would change the project's code under it."""
    got = subprocess.run(["git", "-C", str(root), "ls-files", "-z"], capture_output=True)
    if got.returncode:
        return set()
    files = {Path(root) / f for f in got.stdout.decode(errors="replace").split("\0") if f}
    return files | {d for f in files for d in f.parents}


def project_keys(root):
    """Key-like files and secrets folders the project keeps untracked, without following its links or opening git
    history."""
    root = Path(root)
    tracked = _tracked(root)
    for folder, dirs, files in os.walk(root, followlinks=False):
        dirs[:] = [d for d in dirs if d not in (".git", "node_modules", "__pycache__")]
        for name in list(dirs):
            if name == "secrets":
                if Path(folder) / name not in tracked:
                    yield Path(folder) / name
                dirs.remove(name)
        for name in files:
            if KEYLIKE.match(name) and Path(folder) / name not in tracked:
                yield Path(folder) / name


def keep_project_keys(root, say=print):
    """A moved-in project keeps links to its machine's keys; only link names travel with the project."""
    from . import layout
    root = Path(root)
    storage = board.secrets() / "project-keys" / board.ident(root)
    paths = list(project_keys(root))
    # A previous move may have stopped after moving a key but before installing its link.
    if storage.exists():
        paths += [root / p.relative_to(storage) for p in project_keys(storage)]
    for path in sorted(set(paths)):
        dest = storage / path.relative_to(root)
        if path.is_symlink():
            # Existing external links already keep keys out of a portable copy.
            if not path.resolve().is_relative_to(root.resolve()):
                board.exclude_local(root, path.relative_to(root).as_posix())
                continue
        if path.exists() and path.is_symlink():
            raise ValueError(f"{path} links to a key inside the project; move that key outside before retrying")
        if path.exists():
            layout._transfer(path, dest)
        if not path.is_symlink():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.symlink_to(dest, target_is_directory=dest.is_dir())
        # The link names this machine's key folder: a .gitignore's `secrets/` matches only a folder, not this link.
        board.exclude_local(root, path.relative_to(root).as_posix())
        say(f"Key kept on this machine: {path.relative_to(root)} ({dest})")


def program():
    """The colony program's own checkout (with its git history), or None where colony was installed another way."""
    here = Path(__file__).resolve().parent.parent
    return here if (here / ".git").exists() and (here / "pyproject.toml").is_file() else None


def claude_key(folder):
    """The name Claude Code gives a folder's conversations (PROVIDER: as providers.ClaudeCode reads them)."""
    return re.sub(r"[^A-Za-z0-9-]", "-", str(folder))


def size(n):
    for unit, at in (("GB", 2 ** 30), ("MB", 2 ** 20), ("KB", 2 ** 10)):
        if n >= at:
            return f"{n / at:.1f} {unit}"
    return f"{n} B"


def _under(path, folder):
    return str(path).startswith(str(folder).rstrip("/") + "/")


# ---------------------------------------------------------------- what a pack takes

def _projects(reg):
    """Every project on the board, then those on its Archived shelf, then the folder each works in where that is another
    (a second agent's): [(kind, name, folder)]. Read only: a folder new in a projects folder isn't put on the board by
    looking."""
    on = board.projects(reg, adopt=False)
    shelf = [Path(k) for k in board.archived_off(on)]
    out = [(kind, root.name, root) for kind, roots in (("project", on), ("archived", shelf)) for root in roots]
    return out + [(kind, f"{root.name}'s folder", board.workdir(root)) for kind, _, root in out
                  if board.workdir(root) != root]


def linked_worktrees(folder):
    """The linked worktrees of the repository a folder holds, by git's own list: [(path, there)], `there` false where
    git still lists one whose folder has gone. Not the folder's own checkout."""
    got = subprocess.run(["git", "-C", str(folder), "worktree", "list", "--porcelain"], capture_output=True, text=True)
    if got.returncode or not (Path(folder) / ".git").is_dir():       # a worktree itself lists its main's
        return []
    trees = [Path(line[len("worktree "):]) for line in got.stdout.splitlines() if line.startswith("worktree ")]
    return [(tree, (tree / ".git").is_file()) for tree in trees[1:]]


def outside_worktrees(reg=None):
    """Each project's linked worktrees kept outside its folder: [(project, path, there)]. Inside, a worktree is packed
    with its project; outside, it is a part of its own, or, where its folder has gone, named as not carried."""
    reg = reg or board.registry()
    folders = _projects(reg)
    out = []
    for _, name, folder in folders:
        for tree, there in linked_worktrees(folder):
            if not any(tree == p or _under(tree, p) for _, _, p in folders):
                out.append((name, tree, there))
    return out


def _units():
    """The user services projects set up for themselves on this machine (colony's own is made again by autostart)."""
    from . import autostart
    folder = autostart.path().parent
    return [f for f in sorted([*folder.glob("*.service"), *folder.glob("*.timer")])
            if f.name not in (autostart.unit_name(), autostart.keeper("service"), autostart.keeper("timer"))] if folder.is_dir() else []


def _recorded(roots):
    """The conversations colony recorded for these folders, each provider's: (folder, transcript)."""
    try:
        rows = json.loads((board.home() / "conversations.json").read_text())
    except (OSError, ValueError):
        rows = {}
    from . import console
    for root in roots:
        row = console.conversation_row(rows, root)
        for saved in [row, *(row.get("by_provider") or {}).values()]:
            if saved.get("transcript"):
                yield root, Path(saved["transcript"])
        try:
            yield root, Path(json.loads((Path(root) / ".board" / "context-session.json").read_text())["path"])
        except (OSError, ValueError, KeyError, TypeError):
            pass


def parts(reg=None):
    """What a pack takes, as [{kind, name, path, inside}]: colony's home, the program, each project folder on the board and
    on its shelf, the Claude Code conversations of each (and of colony's home, where an old install's steward worked), and a recorded
    conversation kept anywhere else. One inside another (the projects in the program's folder) is packed with it, and
    keeps its own name and size; inside names the outermost."""
    from . import providers
    reg = reg or board.registry()
    out, seen = [], set()

    def add(kind, name, path):
        path = Path(path)
        if str(path) not in seen and path.exists():
            seen.add(str(path))
            out.append({"kind": kind, "name": name, "path": path, "inside": None})

    add("home", "colony's folder" if board.colony_folder() else "colony's home", board.colony_folder() or board.home())
    if board.colony_folder():
        add("conversation", "Codex's project homes", board.codex_homes())
    if program():
        add("program", "the colony program", program())
    folders = _projects(reg)
    for kind, name, path in folders:
        add(kind, name, path)
    for name, tree, there in outside_worktrees(reg):     # one inside colony's folder (an item's) is packed with it
        if there and not any(_under(tree, p["path"]) for p in out):
            add("worktree", f"{name}'s worktree {tree.name}", tree)
    # Claude Code keeps a folder's conversations under its own name for it, and those of each folder inside it (a
    # helper's worktree, a run in a subfolder) under a longer one that begins the same; each is named for the folder
    # it belongs to most nearly
    keys = {}
    for name, place in [("colony's home", board.home()), *([("the colony program", program())] if program() else []),
                        *[(name, p) for _, name, p in folders]]:
        keys.setdefault(claude_key(place), name)
    talks = Path(providers.get("claude").config_home()) / "projects"
    for d in sorted(talks.iterdir()) if talks.is_dir() else []:
        near = max((k for k in keys if d.name == k or d.name.startswith(k + "-")), key=len, default=None)
        if near and d.is_dir() and not d.is_symlink():
            rest = d.name[len(near):].lstrip("-")
            add("claude", "the steward (retired)" if (keys[near], rest) == ("colony's home", "monitor") else
                f"{keys[near]} ({rest})" if rest else keys[near], d)
    for root, transcript in _recorded([p for _, _, p in folders]):
        if transcript.is_file() and not any(_under(transcript, p["path"]) for p in out):
            add("conversation", f"{Path(root).name}'s conversation", transcript)
    for unit in _units():                            # back in place unpacked, never started by it
        add("service", unit.name, unit)
    out.sort(key=lambda p: str(p["path"]))
    for p in out:                                    # sorted, an outer one comes first and is settled first
        p["inside"] = next((str(q["path"]) for q in out if q["inside"] is None and q is not p
                            and _under(p["path"], q["path"])), None)
    return out


def _never():
    """Sign-ins and keys, found where the code keeps them: {path: (what it is, how it comes back)}. None is ever packed."""
    from . import providers
    claude, codex = providers.get("claude"), providers.get("codex")
    out = {Path(claude.config_home()) / ".credentials.json": ("Claude Code's sign-in", "claude, then /login"),
           Path(codex.config_home()) / "auth.json": ("Codex's sign-in", "codex login")}
    # Both places are excluded even before the first reader has moved a legacy key.
    out.update({folder / name: why for folder in (board.home(), board.secrets(create=False))
                for name, why in board.SECRET_PATHS.items()})
    return out


def _remade():
    """What colony's home holds that the new machine makes again: {path: why}."""
    from . import voice
    out = {voice.folder() / "env": "the voice's own Python (colony voice --setup)",
           voice.folder() / "cache": "the voice's clips, made as it reads aloud",
           voice.folder() / "samples": "the voice's samples, made as the board starts",
           voice.folder() / "added": "the voices added to Kokoro's, fetched again as the board starts",
           board.cache() / "context-cache": "colony's reading of transcripts, made again as it reads",
           board.cache() / "line-scratch": "colony's scratch, made again as it reads"}
    out.update({voice.folder() / f: "the voice's model (colony voice --setup)" for f in voice.FILES})
    return out


def _tagged(folder, names):
    if "CACHEDIR.TAG" not in names:
        return False
    try:
        with open(os.path.join(folder, "CACHEDIR.TAG"), "rb") as f:
            return f.read(len(CACHE_TAG)) == CACHE_TAG
    except OSError:
        return False


def _lsize(path):
    try:
        return os.lstat(path).st_size
    except OSError:
        return 0


def _bytes(folder):
    total, stack = 0, [str(folder)]
    while stack:
        try:
            with os.scandir(stack.pop()) as it:
                for e in it:
                    try:
                        if e.is_dir(follow_symlinks=False):
                            stack.append(e.path)
                        else:
                            total += e.stat(follow_symlinks=False).st_size
                    except OSError:
                        pass
        except OSError:
            pass
    return total


class Plan:
    """What a pack takes, looked over once for the sizes (survey): each part's files and bytes, and what's left out and
    why. Packing walks it again by the same rules, taking what is there by then."""

    def __init__(self, parts):
        self.parts = parts
        self.never, self.remade = _never(), _remade()
        self.codex = board.codex_homes()
        self.repair = board.home() / "repair"
        self.left = []           # [{path, why, bytes}]: what the new machine makes again
        self.kept_out = []       # [{path, what, how}]: sign-ins and keys met inside what's packed
        self.keylike, self.unreadable, self.special = [], [], 0
        for p in parts:
            p.update(files=0, bytes=0)

    def _why(self, path, is_dir, is_link):
        """Why a pack leaves this out, ("never", what, how) or ("remade", why), or None."""
        if path in self.never:
            return ("never",) + self.never[path]
        if path in self.remade:
            return ("remade", self.remade[path])
        if path.parent.parent in (self.codex, self.repair):
            if is_dir and path.name in CODEX_CACHES:
                return ("remade", "Codex's own caches, made again as it runs")
            if path.name == "auth.json" and not is_link:            # its home links the person's; a copy is a sign-in
                return ("never", "a copy of Codex's sign-in", "codex login")
        if is_dir and path.name in ("node_modules", "__pycache__"):
            return ("remade", path.name)
        return None

    def _leave(self, path, why, is_dir):
        if why[0] == "never":
            self.kept_out.append({"path": str(path), "what": why[1], "how": why[2]})
        else:
            self.left.append({"path": str(path), "why": why[1], "bytes": _bytes(path) if is_dir else _lsize(path)})

    def walk(self, part, record=False):
        """Every file, folder and link of an outermost part that a pack takes, parents first. Recording, each file's size
        goes to every part holding it, and what's left out goes on the lists."""
        inner = {str(p["path"]): p for p in self.parts if p["inside"] == str(part["path"])}
        top = part["path"]
        if not top.is_dir() or top.is_symlink():                    # a conversation kept by itself
            if record:
                part["files"], part["bytes"] = 1, _lsize(top)
            yield top
            return
        stack = [(top, (part,))]
        while stack:
            folder, chain = stack.pop()
            try:
                with os.scandir(folder) as it:
                    entries = sorted(it, key=lambda e: e.name)
            except OSError:
                if record:
                    self.unreadable.append(str(folder))
                continue
            names = {e.name for e in entries}
            if chain[-1]["path"] != folder:                          # a part is taken whole, whatever it holds
                why = (("remade", "a Python environment") if "pyvenv.cfg" in names else
                       ("remade", "a cache (its CACHEDIR.TAG says so)") if _tagged(folder, names) else None)
                if why:
                    if record:
                        self._leave(folder, why, True)
                    continue
            yield folder
            below = []
            for e in entries:
                path = Path(e.path)
                try:
                    is_dir, is_link = e.is_dir(follow_symlinks=False), e.is_symlink()
                except OSError:
                    continue
                why = self._why(path, is_dir, is_link)
                if why:
                    if record:
                        self._leave(path, why, is_dir)
                    continue
                if is_dir:
                    below.append((path, chain + (inner[str(path)],) if str(path) in inner else chain))
                elif is_link or e.is_file(follow_symlinks=False):
                    if record:
                        try:
                            n = e.stat(follow_symlinks=False).st_size
                        except OSError:
                            continue                         # gone since its folder was read
                        for p in chain:
                            p["files"] += 1
                            p["bytes"] += n
                        if not is_link and KEYLIKE.match(e.name):
                            self.keylike.append(str(path))
                    yield path
                elif record:
                    self.special += 1                        # a socket or a pipe: nothing to carry
            stack.extend(reversed(below))

    def survey(self):
        for p in self.parts:
            if p["inside"] is None:
                for _ in self.walk(p, record=True):
                    pass
        return self

    @property
    def files(self):
        return sum(p["files"] for p in self.parts if p["inside"] is None)

    @property
    def bytes(self):
        return sum(p["bytes"] for p in self.parts if p["inside"] is None)


def _crontab():
    try:
        r = subprocess.run(["crontab", "-l"], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return ""
    return r.stdout if r.returncode == 0 else ""


def machine(reg=None):
    """What belongs to this machine and isn't carried as files, recorded so the new one can be made the same or the
    person told: the voice, starting with the machine, remote access, the programs and sign-ins in use, which of the
    projects' own services were enabled, and the crontab's lines (not a file of the person's: kept here whole)."""
    from . import autostart, providers, voice
    reg = reg or board.registry()
    used = {providers.key(providers.of(p)) for p in board.projects(reg, adopt=False) if p.exists()}
    used.add(providers.key(providers.of(None)))                       # the default, for new projects
    homes = {board.home(), board.secrets(create=False)}
    keys = sorted({f.stem if f.parent == folder / "connections" else f.parent.name
                   for folder in homes for f in (folder / "connections").rglob("*.env")})
    token = any((p / "claude-token").is_file() and (p / "claude-token").stat().st_size for p in homes)
    mine = {u.name for u in _units()}
    enabled = sorted({w.name for w in autostart.path().parent.glob("*.wants/*") if w.name in mine})
    on = autostart.available() and autostart.on()
    return {"voice": voice.ready(), "autostart": on, "lingers": bool(on and autostart.lingers()),
            "remote": reg["settings"].get("tailscale") or "", "https": bool(reg["settings"].get("https_board")),
            "providers": sorted(used), "claude_token": token,
            "connection_keys": keys, "aa_key": any((p / "bench/aa-key").exists() for p in homes), "crontab": _crontab(),
            "services_enabled": enabled}


def _outside(plan):
    """The sign-ins and keys outside what's packed: named, so the manifest says each stays behind."""
    met = {r["path"] for r in plan.kept_out}
    return [{"path": str(p), "what": what, "how": how} for p, (what, how) in plan.never.items()
            if str(p) not in met and (p.exists() or p.is_symlink())]


def _strays(plan, machine):
    """Existing home-folder paths referenced by services/cron, outside all packed roots. Only name them: unrelated
    project code is never silently added to a migration. Shell words keep quoted paths with spaces together."""
    text = machine["crontab"]
    for part in plan.parts:
        if part["kind"] == "service":
            try:
                text += "\n" + Path(part["path"]).read_text(errors="replace")
            except OSError:
                pass
    home, found = str(Path.home()), set()
    text = text.replace("%h", home).replace("${HOME}", home).replace("$HOME", home)
    for line in text.splitlines():
        words = shlex.shlex(line, posix=True, punctuation_chars=";&|<>()")
        words.whitespace_split = True
        try:
            for word in words:
                word = os.path.expanduser(word)
                start = word.find(home + "/")
                if start < 0:
                    continue
                path = Path(word[start:]).resolve()
                if path.exists() and not any(path == p["path"] or _under(path, p["path"]) for p in plan.parts):
                    found.add(str(path))
        except ValueError:                              # an unfinished quoted command cannot be read as shell words
            continue
    return sorted(found)


def _project_keys(reg):
    """The keys projects keep on this machine (keep_project_keys), never packed: [{project, folder, files}], by name
    only, so the new machine can say which to enter again and where each project's links expect them."""
    keys = board.secrets(create=False) / "project-keys"
    names = {value: Path(path).name for value, path in (reg.get("ids") or {}).items()}
    out = []
    for folder in sorted(keys.iterdir()) if keys.is_dir() else ():
        files = sorted(str(p.relative_to(folder)) for p in folder.rglob("*") if p.is_file() and not p.is_symlink())
        if folder.is_dir() and files:
            out.append({"project": names.get(folder.name, folder.name), "folder": str(folder), "files": files})
    return out


def manifest(plan, reg=None):
    """What the archive holds and leaves out, for the person and for the unpack: of a key, only its name."""
    settings = machine(reg)
    return {"colony_migrate": FORMAT, "made": board.now(), "machine_name": socket.gethostname(),
            "user": os.environ.get("USER", ""), "home": str(Path.home()), "colony_home": str(board.home()),
            "program": str(program()) if program() else None, "project_keys": _project_keys(reg or board.registry()),
            "parts": [{"kind": p["kind"], "name": p["name"], "path": str(p["path"]), "inside": p["inside"],
                       "files": p["files"], "bytes": p["bytes"]} for p in plan.parts],
            "files": plan.files, "bytes": plan.bytes,
            "left_out": {"remade": plan.left, "sign_ins_and_keys": plan.kept_out + _outside(plan),
                         "unreadable": plan.unreadable, "sockets_and_pipes": plan.special},
            "keylike_packed": plan.keylike, "machine": settings, "outside_but_run": _strays(plan, settings),
            "worktrees_not_carried": _uncarried(reg), "first_run": _first_run(plan)}


def _first_run(plan):
    """Each program's own first-run answers (no sign-in, no key), for the folders packed, so its consoles on the new
    machine don't stop at screens the person answered already: {provider: state}."""
    from . import providers
    folders = [p["path"] for p in plan.parts if p["kind"] not in ("claude", "conversation", "service")]
    out = {}
    for key, provider in providers.PROVIDERS.items():
        if state := provider.first_run(folders):
            out[key] = state
    return out


def _uncarried(reg=None):
    """Linked worktrees git lists outside their project whose folder has gone: named, as nothing of them can travel."""
    return [{"project": name, "path": str(tree)} for name, tree, there in outside_worktrees(reg) if not there]


def report(plan, say=print):
    """The plan in plain lines: each part with its size, the biggest, the total, and what's left out and why."""
    home = str(Path.home())
    short = lambda p: "~" + str(p)[len(home):] if _under(p, home) else str(p)
    by = lambda *kinds: [p for p in plan.parts if p["kind"] in kinds]
    say("What colony migrate --pack takes, before compression:")
    for title, kinds in (("colony", ("home", "program")), ("Projects on the board", ("project",)),
                         ("Archived projects, off the board (they come back from its Archived shelf)", ("archived",)),
                         ("Projects' linked worktrees kept outside their folders (back in place, repaired)",
                          ("worktree",)),
                         ("Conversations, Claude Code's (Codex's are in colony's home, codex-remote)", ("claude",)),
                         ("Conversations recorded elsewhere", ("conversation",)),
                         ("Services projects set up for themselves (back in place unpacked, not started)", ("service",))):
        ps = by(*kinds)
        if ps:
            say(f"  {title}:")
            for p in ps:
                say(f"    {p['name'][:40]:40} {size(p['bytes']):>9}  {short(p['path'])}"
                    + (f"  (inside {short(p['inside'])})" if p["inside"] else ""))
    biggest = sorted(by("home", "program", "project", "archived"), key=lambda p: -p["bytes"])[:6]
    talks = sum(p["bytes"] for p in by("claude"))
    say("  Biggest: " + ", ".join(f"{p['name']} {size(p['bytes'])}" for p in biggest)
        + (f"; Claude Code's conversations {size(talks)} all told" if talks else ""))
    say(f"Total: {size(plan.bytes)} in {plan.files:,} files, less once compressed")
    groups = {}
    for r in plan.left:
        g = groups.setdefault(r["why"], [0, 0])
        g[0], g[1] = g[0] + 1, g[1] + r["bytes"]
    if groups:
        say(f"Left out, made again on the new machine ({size(sum(g[1] for g in groups.values()))}):")
        for why, (n, b) in sorted(groups.items(), key=lambda g: -g[1][1]):
            say(f"    {why}: {n} ({size(b)})")
    never = plan.kept_out + _outside(plan)
    if never:
        say("Never packed, entered again on the new machine:")
        for r in never:
            say(f"    {short(r['path'])}: {r['what']} ({r['how']})")
    if plan.keylike:
        say(f"Packed as they are, so keep the archive private: {len(plan.keylike)} project file(s) that look like keys ("
            + ", ".join(short(p) for p in plan.keylike[:4]) + (", …" if len(plan.keylike) > 4 else "") + ")")
    if plan.unreadable:
        say(f"Couldn't be read, so not packed: {len(plan.unreadable)} folder(s) ({', '.join(plan.unreadable[:3])})")
    if gone := _uncarried():
        say("Linked worktrees git still lists whose folder has gone, so nothing of them travels (git worktree prune "
            "forgets them): " + ", ".join(f"{row['project']}'s {short(row['path'])}" for row in gone))


def _cron(m):
    """The crontab's own lines, without its comments."""
    return [l.strip() for l in m["crontab"].splitlines() if l.strip() and not l.lstrip().startswith("#")]


def listing(say=print):
    """colony migrate --list."""
    plan = Plan(parts()).survey()
    report(plan, say)
    keys = board.secrets(create=False) / "project-keys"
    if keys.is_dir():
        say("Project keys kept on this machine, entered again after moving to another machine:")
        for path in sorted(keys.rglob("*")):
            if path.is_file() and not path.is_symlink():
                say(f"    {path.relative_to(keys)} ({path})")
    settings = machine()
    lines = _cron(settings)
    if lines:
        say(f"The crontab ({len(lines)} line{'s' * (len(lines) != 1)}) isn't a file a pack can carry: its manifest keeps "
            "the lines, and the unpack shows them to add again.")
    if outside := _strays(plan, settings):
        say("Not in the archive, though referenced by this machine's services or crontab: " + ", ".join(outside)
            + ". Copy these separately before wiping the old drive.")
    return plan


# ---------------------------------------------------------------- packing

class _Exactly:
    """A file read for exactly the size it had when opened: one that grows is cut there, one that shrinks is padded, so
    the archive stays whole while a transcript is still being written."""

    def __init__(self, f, n):
        self.f, self.left, self.short = f, n, False

    def read(self, n=-1):
        n = self.left if n < 0 else min(n, self.left)
        data = self.f.read(n)
        if len(data) < n:
            self.short = True
            data += b"\0" * (n - len(data))
        self.left -= len(data)
        return data


def _still_since():
    """When colony was last marked still (epoch seconds), while it still is: None once it runs again."""
    from . import handover
    mark = handover._mark()
    if not mark.get("still"):
        return None
    try:
        return calendar.timegm(time.strptime(mark["at"], "%Y-%m-%dT%H:%M:%SZ"))
    except (KeyError, TypeError, ValueError):
        return None


def _at_work(plan):
    """Projects mid-work now: as colony's watcher saw them, or with a conversation written in the last two minutes.
    A conversation last written before a still stop's mark ended before it: a clean stop's turns aren't mid-work. The
    mark is written after every session has ended, to the second, so a write within its second came before it."""
    busy = set(board.at_work_now())
    still = _still_since()
    for root, transcript in _recorded([p["path"] for p in plan.parts if p["kind"] in ("project", "archived")]):
        try:
            written = transcript.stat().st_mtime
            if time.time() - written < 120 and (still is None or written >= still + 1):
                busy.add(str(Path(root).resolve()))
        except OSError:
            pass
    return sorted(Path(b).name for b in busy)


def _zstd():
    return shutil.which("zstd")


def _write(path, plan, head, say):
    """The archive at path: the manifest first, then every outermost part. (members, bytes, files cut) as packed."""
    info = tarfile.TarInfo(MANIFEST)
    info.size, info.mtime, info.mode = len(head), time.time(), 0o600
    proc = None
    if _zstd():
        proc = subprocess.Popen([_zstd(), "-q", "-T0", "--check", "-f", "-o", str(path)], stdin=subprocess.PIPE)
        tar = tarfile.open(fileobj=proc.stdin, mode="w|", format=tarfile.PAX_FORMAT, bufsize=1 << 20)
    else:
        tar = tarfile.open(path, "w:gz", format=tarfile.PAX_FORMAT, compresslevel=6)
    tar.copybufsize = 1 << 16
    members = done = 0
    cut, last = [], time.time()
    try:
        tar.addfile(info, io.BytesIO(head))
        for part in plan.parts:
            if part["inside"] is not None:
                continue
            for p in plan.walk(part):
                name = str(p).lstrip("/")
                try:
                    if stat.S_ISREG(os.lstat(p).st_mode):
                        with open(p, "rb") as f:
                            member = tar.gettarinfo(arcname=name, fileobj=f)
                            reader = _Exactly(f, member.size) if member.isreg() else None
                            tar.addfile(member, reader)
                        if reader and reader.short:
                            cut.append(str(p))
                        done += member.size if member.isreg() else 0
                    else:
                        member = tar.gettarinfo(str(p), arcname=name)
                        if member is None:
                            continue
                        tar.addfile(member)
                except FileNotFoundError:
                    continue                                 # gone since it was listed
                except PermissionError:
                    plan.unreadable.append(str(p))
                    continue
                members += 1
                if time.time() - last > PROGRESS:
                    last = time.time()
                    say(f"  packed {size(done)} of {size(plan.bytes)}…")
        tar.close()
    finally:
        if proc:
            proc.stdin.close()
            if proc.wait():
                raise OSError(f"zstd stopped (exit {proc.returncode}) writing {path}")
    with open(path, "rb") as f:
        os.fsync(f.fileno())
    return members, done, cut


class _Reading:
    """An archive read as a stream, through zstd where it is one (or Python's own, from 3.14). whole: the reader took it
    to its end, so zstd's own check of it counts; stopped early, zstd is let go."""

    def __init__(self, path):
        self.path, self.proc, self.whole = Path(path), None, False

    def __enter__(self):
        with open(self.path, "rb") as f:
            zst = f.read(4) == ZSTD_MAGIC
        try:
            if zst and _zstd():
                self.proc = subprocess.Popen([_zstd(), "-d", "-q", "-c", str(self.path)], stdout=subprocess.PIPE)
                self.tar = tarfile.open(fileobj=self.proc.stdout, mode="r|", bufsize=1 << 20)
            else:
                self.tar = tarfile.open(self.path, "r|*", bufsize=1 << 20)
        except (tarfile.ReadError, tarfile.CompressionError):
            if self.proc:
                self.proc.kill()
                self.proc.wait()
            raise SystemExit(f"colony: {self.path} can't be opened as an archive here"
                             + (": it needs zstd (sudo apt install zstd)" if zst and not _zstd() else ""))
        self.tar.copybufsize = 1 << 20
        return self

    def members(self):
        """Each member after the manifest, the reader keeping no list of them (a stream is read once)."""
        for m in self.tar:
            if m.name != MANIFEST:
                yield m
            if len(self.tar.members) > 4096:
                del self.tar.members[:-1]

    def __exit__(self, *exc):
        if self.proc:
            if exc[0] or not self.whole:
                self.proc.kill()
            else:
                while self.proc.stdout.read(1 << 20):       # tar's closing blocks
                    pass
            self.proc.stdout.close()
            if self.proc.wait() and self.whole and not exc[0]:
                raise OSError(f"zstd found {self.path} damaged (exit {self.proc.returncode})")
        self.tar.close()
        return False


def verify(path):
    """Read an archive back whole: (members, bytes) it holds, every byte decompressed and checked on the way."""
    members = done = 0
    with _Reading(path) as r:
        for m in r.members():
            members += 1
            if m.isreg():
                f = r.tar.extractfile(m)
                while f.read(1 << 20):
                    pass
                done += m.size
        r.whole = True
    return members, done


def _pyz(dest):
    """The program to unpack with on a machine without colony yet: this one, as a single file Python runs."""
    import zipfile
    package = Path(__file__).resolve().parent
    target, partial = dest / "colony.pyz", dest / "colony.pyz.part"
    with zipfile.ZipFile(partial, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("__main__.py", "import sys\nfrom colony.cli import main\nsys.exit(main())\n")
        for f in sorted(package.rglob("*")):
            if f.is_file() and "__pycache__" not in f.parts:
                z.write(f, str(f.relative_to(package.parent)))
    partial.replace(target)
    return target


class NoRoom(SystemExit):
    """A pack not started for want of room where it would go (the nightly copy drops its oldest and tries again)."""


def pack(dest, say=print):
    """colony migrate --pack DIR: the archive, its manifest and the program to unpack it with, into DIR."""
    dest = Path(dest).expanduser().resolve()
    reg = board.registry()
    plan = Plan(parts(reg))
    within = next((p for p in plan.parts if dest == p["path"] or _under(dest, p["path"])), None)
    if within:
        raise SystemExit(f"colony: {dest} is inside {within['path']}, which the archive takes: choose a folder outside "
                         "what's packed (another disk, ideally)")
    plan.survey()
    report(plan, say)
    need = plan.bytes + 1536 * (plan.files + 1) + 2 ** 20         # each file's header, padding and PAX record
    dest.mkdir(parents=True, exist_ok=True)
    free = shutil.disk_usage(dest).free
    if free < need:
        raise NoRoom(f"colony: {dest} has {size(free)} free, and the archive can take up to {size(need)} (less once "
                         "compressed, but a pack is never started that might not finish): make room, or choose another disk")
    busy = _at_work(plan)
    if shutil.which("tmux") and _board_running():
        say("Colony is running: its own files can change while they are copied. For a copy to rely on before wiping "
            "the old drive, colony stop first; every console resumes its conversation after the move.")
    if busy:
        say(f"Mid-work now: {', '.join(busy)}. Packing goes on: a conversation still being written is taken as it stands "
            "at that moment, whole up to there. For the cleanest copy, colony stop first (each console resumes its "
            "conversation after the move).")
    stamp = time.strftime("%Y-%m-%d-%H%M")
    name = f"colony-{stamp}.tar." + ("zst" if _zstd() else "gz")
    archive, partial = dest / name, dest / (name + ".part")
    note = manifest(plan, reg)
    say(f"Packing into {archive}" + ("" if _zstd() else " (zstd isn't here, so gzip: slower, and larger)") + "…")
    try:
        members, done, cut = _write(partial, plan, json.dumps(note, indent=1).encode(), say)
        say("Reading it back whole…")
        got = verify(partial)
    except BaseException:
        partial.unlink(missing_ok=True)
        raise
    if got != (members, done):
        partial.unlink(missing_ok=True)
        raise SystemExit(f"colony: the archive didn't read back as written ({got[0]:,} entries and {size(got[1])}, of "
                         f"{members:,} and {size(done)}), so it wasn't kept: try again, or another disk")
    partial.replace(archive)
    note.update(packed={"entries": members, "bytes": done, "archive_bytes": archive.stat().st_size,
                        "compression": "zstd" if _zstd() else "gzip", "changed_while_packing": cut})
    note["left_out"]["unreadable"] = plan.unreadable
    side = dest / f"colony-{stamp}.manifest.json"
    side.write_text(json.dumps(note, indent=1) + "\n")
    tool = _pyz(dest)
    say(f"Packed, and read back whole: {members:,} entries, {size(done)}, in {size(archive.stat().st_size)}.")
    say(f"  archive   {archive}")
    say(f"  manifest  {side}  (what it holds, and what it leaves out)")
    say(f"  program   {tool}  (to unpack it with, on a machine without colony yet)")
    if cut:
        say(f"  {len(cut)} file(s) changed as they were packed, each taken as it stood (the manifest names them)")
    say(f"On the new machine, signed in as {os.environ.get('USER') or Path.home().name}, with this disk attached:")
    say(f"  python3 {tool} migrate --unpack {archive}")
    return archive


# ---------------------------------------------------------------- unpacking

def _guard(note, pairs=()):
    """The extraction filter: tar's own (no device files, nothing outside its destination, no setuid bits), and besides,
    each member only inside a part the manifest names, never written through a link the archive itself made.
    Permissions stay as they were packed (tar's own filter would take away group write). Under another home (pairs),
    each member goes to its place here, and a link naming a path under the old home names the same place here."""
    roots = [p["path"].lstrip("/") for p in note["parts"]]
    links = set()

    def keep(member, dest):
        name = member.name
        if not any(name == r or name.startswith(r + "/") for r in roots) or member.isdev() or member.isfifo():
            raise ValueError(f"/{name} is outside what the manifest says this archive holds")
        bits = name.split("/")
        if any("/".join(bits[:i]) in links for i in range(1, len(bits))):
            raise ValueError(f"/{name} would be written through a link in the archive")
        if member.issym():
            links.add(name)
        if pairs:
            member = copy.copy(member)
            member.name = _place("/" + name, pairs).lstrip("/")
            if member.issym() and member.linkname.startswith("/"):
                member.linkname = _place(member.linkname, pairs)
            elif member.islnk():                             # a hard link names another member
                member.linkname = _place("/" + member.linkname.lstrip("/"), pairs).lstrip("/")
        if hasattr(tarfile, "tar_filter"):
            member = tarfile.tar_filter(member, dest).replace(mode=member.mode & 0o777, deep=False)
        return member
    return keep


def _board_running():
    return subprocess.run(["tmux", "has-session", "-t", board.scoped("board-server")],
                          capture_output=True).returncode == 0


def _place(path, pairs):
    """Where a path of the machine that packed the archive is on this one."""
    from .repoint import swap
    return swap(str(path), [tuple(p) for p in pairs])


def _moves(note):
    """How the archive's paths move here, as [(old, new)] prefixes, most particular first: colony's home, where it
    lands somewhere other than the home folder's move puts it (a board given its own home), then the old home folder
    to this one. Empty under the same home: everything back at its own path, as packed."""
    old_home, here = note["home"], str(Path.home())
    by_home = _place(note["colony_home"], [(old_home, here)])
    colony = str(board.home()) if "COLONY_BOARD_HOME" in os.environ else by_home
    pairs = [(note["colony_home"], colony)] if colony != by_home else []
    return pairs + ([(old_home, here)] if old_home != here else [])


def _unwritable(note, pairs):
    """The parts kept outside the old home, which come back at their own path, that can't be written there."""
    out = []
    for p in note["parts"]:
        if p["inside"] or _place(p["path"], pairs) != p["path"]:
            continue
        probe = Path(p["path"])
        while not (probe.exists() or probe.is_symlink()) and probe != probe.parent:
            probe = probe.parent
        if not os.access(probe if probe.is_dir() else probe.parent, os.W_OK):
            out.append(p["path"])
    return out


def _journal():
    """The record of an unpack under another home still being re-pointed: on this machine, outside what was unpacked."""
    return board.machine_state() / "unpack.json"


def _save_journal(path, value):
    board.save_json(path, value)
    with open(path, "rb") as stream:
        os.fsync(stream.fileno())


def unpack(archive, force=False, say=print):
    """colony migrate --unpack ARCHIVE: everything back at its own path (or its place under this home folder, then
    re-pointed), then what belongs to this machine made again."""
    archive = Path(archive).expanduser().resolve()
    if not archive.is_file():
        raise SystemExit(f"colony: no archive at {archive}")
    journal = _journal()
    try:
        begun = json.loads(journal.read_text())
    except (OSError, ValueError):
        begun = None
    if begun and begun.get("archive") != str(archive):
        if not force:
            raise SystemExit(f"colony: unpacking {begun.get('archive')} here hasn't finished: colony migrate --unpack "
                             "that archive again finishes it (--force unpacks this one instead)")
        begun = None
    with _Reading(archive) as r:
        first = r.tar.next()
        if first is None or first.name != MANIFEST:
            raise SystemExit(f"colony: {archive} isn't an archive colony migrate --pack made")
        note = json.loads(r.tar.extractfile(first).read())
        if note.get("colony_migrate") != FORMAT:
            raise SystemExit(f"colony: {archive} was made by another version of colony migrate: unpack it with the "
                             "colony.pyz packed beside it")
        pairs = [tuple(p) for p in begun["pairs"]] if begun else _moves(note)
        if not begun:
            target = Path(_place(note["colony_home"], pairs))
            for home in dict.fromkeys([board.home(), target]):
                if home.exists() and any(home.iterdir()) and not force:
                    raise SystemExit(f"colony: {home} already holds a colony, which unpacking would write over: --force "
                                     "does, if that's what you want")
        if shutil.which("tmux") and _board_running():
            raise SystemExit("colony: colony is running here: colony stop first, then unpack")
        if not (begun and "extract" in begun["done"]):
            free = shutil.disk_usage(Path.home()).free
            if free < note["bytes"]:
                raise SystemExit(f"colony: the archive holds {size(note['bytes'])}, and {Path.home()} has {size(free)} free")
            stuck = _unwritable(note, pairs) if pairs else []
            if stuck:
                raise SystemExit("colony: nothing unpacked: these were kept outside the home folder there and come back "
                                 f"at their own path, which can't be written here: {', '.join(stuck)}. Make each "
                                 "writable for this user (or its folder), then unpack again")
            try:
                made = time.strftime("%Y-%m-%d %H:%M", time.localtime(board.epoch(note["made"])))
            except (KeyError, ValueError):
                made = "at an unknown time"
            say(f"Unpacking colony from {note['machine_name']}, packed {made}: {note['files']:,} files, "
                f"{size(note['bytes'])}, each to its own path"
                + (f" (what was under {note['home']} to its place under {Path.home()})" if pairs else "") + "…")
            if pairs and not begun:
                begun = {"archive": str(archive), "pairs": pairs, "done": []}
                _save_journal(journal, begun)
            try:
                r.tar.extractall("/", members=r.members(), filter=_guard(note, pairs))
            except (OSError, ValueError, tarfile.TarError) as err:      # a member refused, or one that couldn't be written
                raise SystemExit(f"colony: unpacking stopped: {err}. What was unpacked before it stays; once that's put "
                                 "right, --force unpacks it all again")
            r.whole = True
            if begun:
                begun["done"].append("extract")
                _save_journal(journal, begun)
    from . import handover
    handover.hold_restore("This colony was unpacked from an archive.")
    if begun:
        try:
            _follow(note, begun, journal, say)
        except (OSError, ValueError) as err:
            raise SystemExit(f"colony: unpacked, but re-pointing it to this home folder stopped: {err}. Once that's put "
                             f"right, colony migrate --unpack {archive} again finishes it from where it stopped")
        from .repoint import swap
        note = swap(note, pairs)                         # what remake names, at its place here
    kinds = [p["kind"] for p in note["parts"]]
    say(f"Unpacked: colony's home, {kinds.count('project')} project folder(s) on the board and {kinds.count('archived')} "
        f"archived, {kinds.count('claude')} folder(s) of Claude Code's conversations"
        + (f", {kinds.count('worktree')} linked worktree(s) kept outside their project" if "worktree" in kinds else "")
        + (", and the colony program" if "program" in kinds else "") + ".")
    if note.get("worktrees_not_carried"):
        say("Not in the archive, as their folders had gone before the pack: "
            + ", ".join(f"{row['project']}'s linked worktree {row['path']}" for row in note["worktrees_not_carried"]))
    from . import providers
    for key, state in (note.get("first_run") or {}).items():
        if said := providers.get(key).restore_first_run(state):
            say(said)
    remake(note, say=say)
    return note


def _folders(note):
    """The project folders the archive and the board name: on the board and its shelf, by path and by identity."""
    reg = board.registry()
    olds = [p["path"] for p in note["parts"] if p["kind"] in ("project", "archived")]
    return list(dict.fromkeys(olds + [*reg["projects"], *(reg.get("ids") or {}).values()]))


def _roots(note, pairs):
    """The folders whose .board/ may name a path from before (each at its place here): the projects on the board and
    its shelf, second agents, and the lead's item worktrees."""
    roots = [Path(_place(p, pairs)) for p in _folders(note)]
    for base in (board.items_home(), board.agents_home()):
        roots += [b.parent for b in [*base.glob("*/.board"), *base.glob("*/*/.board")]]
    return list(dict.fromkeys(roots))


def _follow(note, begun, journal, say):
    """After unpacking under another home: everything colony keeps re-pointed from the old paths to the new, in one
    pass of steps, each written to the journal as done, so a pass interrupted anywhere finishes when run again and
    nothing is done twice. Colony's records first, then what each Codex home holds, the git worktrees, then each
    project by repoint (its program histories, the folders and keys named by a hash of its path), and the retired
    steward's (R152) where an old install still has its folder."""
    from . import console, providers, repoint, tokens
    pairs = [tuple(p) for p in begun["pairs"]]
    done = begun["done"]

    def step(name, action):
        if name not in done:
            action()
            done.append(name)
            _save_journal(journal, begun)

    if "plan" not in begun:                               # read before the records say the new paths
        codex = board.codex_homes()
        begun["plan"] = {"projects": [[o, _place(o, pairs)] for o in _folders(note) if _place(o, pairs) != o],
                         "codex": sorted(d.name for d in codex.iterdir() if d.is_dir() and not d.name.startswith("."))
                         if codex.is_dir() else []}
        _save_journal(journal, begun)
    moved = [(Path(o), Path(n)) for o, n in begun["plan"]["projects"]]

    def records(changes=pairs):
        for path in sorted(set(repoint.records(_roots(note, pairs)))):
            repoint.rewrite(path, changes)
    step("records", records)
    for name in begun["plan"]["codex"]:
        step(f"codex:{name}", lambda name=name: providers.get("codex").retarget_history(board.codex_homes() / name, pairs))

    def worktrees():
        mains = [n for _, n in moved] + [Path(_place(p["path"], pairs)) for p in note["parts"] if not p["inside"]]
        for main in dict.fromkeys(mains):
            if not (main / ".git").is_dir():
                continue
            trees = [Path(_place(link.read_text().strip(), pairs)).parent
                     for link in sorted((main / ".git" / "worktrees").glob("*/gitdir"))]
            linked = [str(tree) for tree in trees if (tree / ".git").is_file()]
            if gone := [str(tree) for tree in trees if not (tree / ".git").is_file()]:
                say(f"Not found here, so not repaired: {main.name}'s linked worktree {', '.join(gone)} (git worktree "
                    "prune forgets it, once nothing in it is wanted)")
            fixed = subprocess.run(["git", "-C", str(main), "worktree", "repair", *linked], capture_output=True, text=True)
            if fixed.returncode:
                raise ValueError(f"git worktree repair failed for {main}: {fixed.stderr.strip()}")
    step("worktrees", worktrees)

    def history(old, new):
        """A folder without colony's identity (a second agent's shared folder, an old shelf entry): its histories."""
        changes = []
        for name in ("claude", "codex"):
            changes += providers.get(name).repoint_history(str(old), str(new))[0]
        if changes:
            records(changes)

    def project(old, new):
        if new.is_dir():
            repoint.repoint(old, new) if board.ident(new, make=False) else history(old, new)

    for old, new in moved:
        step(f"project:{new}", lambda old=old, new=new: project(old, new))
    steward = Path(note["colony_home"]) / "monitor", tokens.old_steward()
    if steward[0] != steward[1]:
        step("steward", lambda: history(*steward))
    journal.unlink()
    lost = [board.name_of(n) for _, n in moved if n.is_dir() and console.saved_conversation(n)
            and not providers.of(n).verify_history(n)]
    say(f"Re-pointed from {note['home']} to {Path.home()}: colony's records, {len(moved)} project folder(s) and their "
        "conversations, git worktrees" + (f". Not found again by its program: {', '.join(lost)}'s conversation (each "
                                         "starts a fresh one)" if lost else ""))


def remake(note, say=print):
    """What belongs to this machine, made again as the old one had it, each step said as it goes; what the old machine
    ran that the archive doesn't carry; then what's the person's to do, in order: install, sign in, keys, start."""
    m = note["machine"]
    checkout = Path(note["program"]) if note.get("program") else None
    agents = [("Claude Code", "claude", "https://claude.com/claude-code")] if "claude" in m["providers"] else []
    agents += [("Codex", "codex", "https://developers.openai.com/codex")] if "codex" in m["providers"] else []
    late = [label for label, program_, _ in agents if not shutil.which(program_)]
    say("This machine:")
    say("  The colony command: " + _command(checkout))
    if m["voice"]:
        say("  The voice: making it again (Kokoro, about 500 MB: a few minutes)…")
        say("  The voice: " + _voice())
    else:
        say("  The voice: it wasn't set up there (colony voice --setup, about 500 MB)")
    if m["autostart"]:
        # the service keeps the PATH it finds programs on as it is written: one installed later isn't on it
        say("  Starting with the machine: " + _autostart(checkout, m)
            + (f"; once {' and '.join(late)} {'is' if len(late) == 1 else 'are'} installed, colony settings autostart on "
               "again, so it finds " + ("it" if len(late) == 1 else "them") if late else ""))
    else:
        say("  Starting with the machine: it was off there (Settings › Start with the machine turns it on)")
    say("  Remote access: " + _remote(m))
    envs = sorted({str(Path(r["path"]).parent) for r in note["left_out"]["remade"]
                   if r["why"] in ("a Python environment", "node_modules")})
    if envs:
        say("Left behind in these folders, to be made again when next needed (a Python environment, node_modules): "
            + ", ".join(envs[:8]) + (", …" if len(envs) > 8 else ""))
    services = [p["name"] for p in note["parts"] if p["kind"] == "service"]
    if services:
        on = [s for s in m.get("services_enabled", []) if s in services]
        say(f"Back in place but not started, the services projects set up for themselves: {', '.join(services)}"
            + (f". Enabled there: {', '.join(on)}; each is started again with systemctl --user enable --now NAME, "
               "once its project runs here" if on else ""))
    if _cron(m):
        say("The old machine's crontab had these lines, set up by projects (crontab -e adds them again): "
            + " | ".join(_cron(m)))
    if note.get("outside_but_run"):
        say("Not in the archive, though the old machine's services or crontab ran them: "
            + ", ".join(note["outside_but_run"]))
    needed = [("tmux", "tmux", "sudo apt install tmux"), ("git", "git", "sudo apt install git"), *agents]
    missing = [f"{label} ({how})" for label, program_, how in needed if not shutil.which(program_)]
    if missing:
        say("To install here: " + "; ".join(missing))
    say("Sign in again, as sign-ins never travel in the archive: "
        + "; ".join((["Claude Code (claude, then /login)"] if "claude" in m["providers"] else [])
                    + (["Codex (codex login)"] if "codex" in m["providers"] else [])))
    later = (["colony's long-lived Claude sign-in (claude setup-token, pasted in Settings)"] if m["claude_token"] else []) \
        + ([f"the keys of {', '.join(m['connection_keys'])} (the Connections page)"] if m["connection_keys"] else []) \
        + (["the Artificial Analysis key (colony bench key)"] if m["aa_key"] else []) \
        + [f"{row['project']}'s own keys, {', '.join(row['files'])}, into {row['folder']} (where its links expect them)"
           for row in note.get("project_keys") or []]
    if later:
        say("Then enter again: " + "; ".join(later))
    say("Then start colony: colony board. Nothing runs by itself until you check the restored copy. "
        "When ready, use Checked, resume on the board or colony resume --restored.")


def _command(checkout):
    """The colony command, installed as the start script installs it: this checkout, editable, for this user."""
    if shutil.which("colony"):
        return "here"
    if not checkout:
        return "not here: install colony again (its start script)"
    if not _has("pip"):
        return f"not installed, as pip isn't here (sudo apt install python3-pip, then {checkout / 'start'})"
    base = [sys.executable, "-m", "pip", "install", "--user", "-q", "-e", str(checkout)]
    r = subprocess.run(base, capture_output=True, text=True)
    if r.returncode:
        r = subprocess.run(base + ["--break-system-packages"], capture_output=True, text=True)
    return ("installed (~/.local/bin/colony)" if r.returncode == 0 else
            f"not installed ({(r.stderr or r.stdout).strip()[-200:]}): {checkout / 'start'} tries again")


def _has(module):
    import importlib.util
    return importlib.util.find_spec(module) is not None


def _voice():
    from . import voice
    if not _has("ensurepip"):
        return "not made yet: Python can't make an environment here (sudo apt install python3-venv, then colony voice --setup)"
    try:
        voice.setup(say=lambda line: None)
        return "made again (Kokoro, in colony's home)"
    except Exception as err:                       # the voice is extra: Chat reads in the phone's own until it's back
        return (f"not made ({err.__class__.__name__}: {str(err)[:160]}); Chat reads in the phone's own voice until "
                "colony voice --setup succeeds")


def _autostart(checkout, m):
    """On again, written by the checkout's own code, so the service starts that checkout (not the program unpacking)."""
    from . import autostart
    if not autostart.available():
        return "not here: this machine doesn't run systemd"
    if not checkout:
        return "on once colony is installed again (Settings › Start with the machine)"
    r = subprocess.run([sys.executable, "-c", "from colony import autostart; print(autostart.turn(True))"],
                       cwd=str(checkout), capture_output=True, text=True, env=dict(os.environ, PYTHONPATH=str(checkout)))
    said = (r.stdout.strip().splitlines() or [""])[-1] if r.returncode == 0 else ""
    if not said:
        return (f"not turned on ({(r.stderr or r.stdout).strip()[-200:]}): Settings › Start with the machine, once "
                "colony runs")
    return said + (" (it started at boot there too: sudo loginctl enable-linger $USER does that here)"
                   if m.get("lingers") and not autostart.lingers() else "")


def _remote(m):
    """Remote access as it was: Tailscale is the person's to install and log in to; colony takes it up again."""
    from . import serving, tailscale
    if not m["remote"]:
        return "it was off there (colony remote sets it up, through Tailscale)"
    st = tailscale.status()
    if not st["installed"]:
        return (f"it was on there ({m['remote']}), and Tailscale isn't installed here: curl -fsSL "
                "https://tailscale.com/install.sh | sh, then sudo tailscale up --operator=$USER and log in with the "
                "account your phone uses, then colony remote")
    if not st["running"]:
        return (f"it was on there ({m['remote']}), and Tailscale isn't connected here: sudo tailscale up "
                "--operator=$USER and log in with the account your phone uses, then colony remote")
    why = serving.ready()
    return (f"Tailscale is connected as {st['name']}"
            + (f", where the old machine was {m['remote']}: colony remote takes up the new name (or remove the old "
               "machine in Tailscale's admin page first, and this one keeps its name)" if st["name"] != m["remote"] else "")
            + (f"; HTTPS once the board starts" if m["https"] and not why else f"; HTTPS: {why}" if m["https"] else "")
            + " (colony remote --check says where it stands)")
