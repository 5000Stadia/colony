"""Scratch leases and the local paths that projects and running user services depend on."""
import json
import os
import re
import shlex
import stat
import subprocess
import time
from pathlib import Path
from urllib.parse import unquote, urlsplit

from . import board

LEASES = "scratch-leases"
MAX_LEASE = 14 * 86400
SYSTEMD = "org.freedesktop.systemd1"


def leases(now=None):
    """Active leases, as of the requested time."""
    now = time.time() if now is None else now
    try:
        rows = json.loads((board.home() / f"{LEASES}.json").read_text())
    except FileNotFoundError:
        return []
    return [row for row in rows if row["until"] > now]


def _lease_path(path):
    path = Path(path).expanduser().absolute()
    return os.path.normpath(path.parent.resolve() / path.name)


def keep(path, root, duration, why, now=None):
    from . import maintenance, wakes
    match = re.fullmatch(r"([0-9]{1,5})([mhd])", str(duration or "").strip().lower())
    seconds = int(match[1]) * wakes.UNITS[match[2]] if match else 0
    if not 0 < seconds <= MAX_LEASE:
        raise ValueError("Give --for a duration from 1m through 14d.")
    why = (why or "").strip()
    if not why:
        raise ValueError("Give --why a reason for keeping the scratch.")
    root = Path(root).resolve()
    path = _lease_path(path)
    folder = os.path.realpath(maintenance.TEMP.parent)
    folders = [folder, *maintenance._folders([root]).get(root, ())]
    if not any(path != f and board.path_within(path, f) for f in folders):
        raise ValueError("Choose an entry inside a scratch folder.")
    with board.board_lock(LEASES):
        if os.lstat(path).st_uid != os.getuid():
            raise ValueError("Choose scratch owned by this user.")
        now = time.time() if now is None else now
        row = dict(path=path, project=str(root), by=os.environ.get("COLONY_HAND") or os.environ.get("COLONY_CONSOLE")
                   or str(root), why=why, until=now + seconds)
        _save([old for old in leases(now) if (old["path"], old["project"]) != (path, str(root))] + [row])
    return row


def clear(path, root):
    """Delete one piece of this project's scratch the project says can go, its git worktrees taken off their
    repository's list. Refused: what a program works in, another keeps or shows, or another project's work copy."""
    import shutil
    from . import maintenance
    root, path = Path(root).resolve(), _lease_path(path)
    shared = os.path.realpath(maintenance.TEMP.parent)
    folders = [shared, *maintenance._folders([root]).get(root, ())]
    if not any(path != f and board.path_within(path, f) for f in folders):
        raise ValueError(f"{path} is not in a scratch folder.")
    st = os.lstat(path)
    if st.st_uid != os.getuid():
        raise ValueError(f"{path} is another user's.")
    roots = [r for r in board.projects(adopt=False) if r.exists()]
    whose = maintenance._folders(roots)
    if any(r.resolve() != root and (path == f or board.path_within(path, f) or board.path_within(f, path))
           for r, fs in whose.items() for f in fs):
        raise ValueError(f"{path} is another project's.")
    if path in maintenance._held([shared, *folders]):
        raise ValueError(f"A program is working in {path}.")
    entry = maintenance._inspect(path, st, float("inf"), os.getuid(), st.st_dev, mounts=maintenance._mounts())
    if entry.blocked:
        raise ValueError(f"{path} can't be cleared here ({entry.blocked}).")
    repos = {repo for tree in entry.trees if (repo := maintenance._repository(tree))}
    others = {os.path.realpath(board.workdir(r) / ".git"): r for r in roots if r.resolve() != root}
    if theirs := next((others[repo] for repo in repos if repo in others), None):
        raise ValueError(f"{path} is a work copy of {theirs.name}.")
    with board.board_lock(LEASES):
        if any(board.path_within(row["path"], path) or board.path_within(path, row["path"]) for row in leases()):
            raise ValueError(f"{path} is kept with a lease (colony scratch --list); release it first.")
        if stat.S_ISDIR(st.st_mode):
            shutil.rmtree(path)
        else:
            os.unlink(path)
    maintenance._prune(repos)
    return path


def release(path, root):
    path, root = _lease_path(path), str(Path(root).resolve())
    with board.board_lock(LEASES):
        old = leases()
        left = [row for row in old if (row["path"], row["project"]) != (path, root)]
        if len(left) == len(old):
            raise ValueError(f"This project has no active lease on {path}.")
        _save(left)
    return path


def _save(rows):
    board.save_json(board.home() / f"{LEASES}.json", rows)


def _local_link(root, link):
    if not link:
        return None
    if not re.match(r"^[a-z][a-z0-9+.-]*://", link, re.I):
        return Path(root) / link.split("#", 1)[0]
    try:
        parsed = urlsplit(link)
    except ValueError:
        return None
    if parsed.scheme == "file" and parsed.netloc in ("", "localhost"):
        return Path(unquote(parsed.path))
    return None


def links(root):
    """Local targets from the Showcase and Library, including their history."""
    from . import pins, showcase
    for kind, records, key in (("showcase", board.read(root, showcase.FILE), "link"),
                               ("library", pins._all(root), "target")):
        for record in records:
            if path := _local_link(root, record.get(key)):
                yield path, kind


def _bus(*args):
    got = subprocess.run(["busctl", "--user", "--json=short", *args], check=True, capture_output=True, timeout=5)
    return [json.loads(line)["data"] for line in got.stdout.splitlines()]


def _command_paths(cwd, argv):
    for arg in argv:
        # An argv element can be a path with spaces or a command passed to a shell.
        try:
            lexer = shlex.shlex(arg, posix=True, punctuation_chars=True)
            lexer.whitespace_split = True
            lexer.commenters = ""
            words = list(lexer)
        except ValueError:
            words = []
        for word in (arg, *words):
            _, sep, value = word.partition("=")
            path = value if sep and value.startswith(("/", "./", "../")) else word
            path = path.rstrip(";|&<>)")
            if path.startswith("/"):
                yield Path(path)
            elif "/" in path and not path.startswith("-") and "://" not in path and not any(c.isspace() for c in path):
                yield cwd / path


def user_services():
    """{unit: paths} for running user services, or None if the service check was incomplete."""
    try:
        units, = _bus("call", SYSTEMD, "/org/freedesktop/systemd1", SYSTEMD + ".Manager", "ListUnitsByPatterns",
                      "asas", "1", "running", "1", "*.service")
        out = {}
        for name, _, _, _, _, _, obj, *_ in units[0]:
            working, *commands = _bus("get-property", SYSTEMD, obj, SYSTEMD + ".Service", "WorkingDirectory",
                                      "ExecStart", "ExecStartPre", "ExecStartPost", "ExecReload", "ExecStop", "ExecStopPost")
            cwd = Path(working.removeprefix("!") or Path.home())
            paths = {cwd}
            for group in commands:
                for executable, argv, *_ in group:
                    paths.add(cwd / executable)
                    paths.update(_command_paths(cwd, argv))
            out[name] = paths
        return out
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, IndexError):
        return None
