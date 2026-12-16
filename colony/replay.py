"""Replay bench (R300): one real moment of a project's history set back as it stood, and its agent's next turn replayed
sealed off, under a chosen version of colony. A developer tool for colony's own agent, not a colony command: a script
run with `python3 -I`, standard library only, so it never imports the colony it is testing.

    python3 -I colony/replay.py moment --project ROOT --at TIME --out MOMENT
    python3 -I colony/replay.py run MOMENT --colony REV --out RUN [--steps N] [--minutes N]
    python3 -I colony/replay.py show RUN

`moment` snapshots once what the turn stood on, read only from the live machine: the turn's conversation cut at its
prompt, every registered project's files at the commit checked out then, their board records cut at that time, colony's
home and the program's settings as they stood. Each file's source, and each file left out and why, is in MOMENT's
manifest.jsonl. The rules, so that nothing later leaks in:
  - tracked files come from the commit HEAD pointed at then (the reflog), with the history up to it and nothing after;
  - a .jsonl record keeps only its rows dated before the moment;
  - any other file is taken from the live machine only if it was last written before the moment (unchanged since);
    else from the moment's commit if git tracked it (an earlier version, never a later one); else from what the
    conversation itself recorded of it (Claude Code's instructions attachments); else it is left out;
  - colony's registry comes from its own kept copies (backups/board), the copy replaced first after the moment;
  - no key: colony's secrets, the connections' keys, the programs' sign-ins and other homes stay out, and a
    project's own key files (.env, credentials, secrets/) are left out by name, key values blanked in untracked text;
  - every file and folder in the copy is dated before the moment.
`moment` ends by listing the paths the original turn's tool calls named that the copy doesn't hold, and why: a turn
that leaned on files that can't be set back replays something else.

`run` copies the moment, puts colony at REV where colony lives, lets that colony wire the project (its CLAUDE.md block
and hooks), and replays the turn once: the same program and model, the same prompt, resumed in the conversation as cut,
on a clock set back to the moment (a preload library over the program's clock calls).
The sandbox (bubblewrap) sees only the copy: no other folder of the person's, no live board, tmux, D-Bus or user
services, and no network but an outside proxy that lets through the model's API alone and logs every attempt. MCP
servers, connectors and the tools that reach outside through the model's own host (web search, push, remote triggers)
are switched off. The run stops at the end of the one turn. RUN keeps the turn (stream and transcript rows), what it
changed in the copy, the proxy's log, the seal probe and the price; RUN can be replayed N times beside other RUNs of the
same MOMENT for a blind comparison (not built yet).

PROVIDER: Claude Code only for now (its transcripts, flags and settings folder); a Codex replay needs its own reading
of rollouts and its own seal (its model host also serves its apps and web search).
"""
import argparse
import hashlib
import json
import os
import re
import shlex
import shutil
import signal
import socket
import stat
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

HOME = Path.home()
LIVE_COLONY = Path(os.environ.get("REPLAY_COLONY_REPO") or HOME / "Projects" / "colony")
CLAUDE_DIR = HOME / ".claude"
COLONY_HOME = HOME / ".config" / "colony"
MODEL_HOSTS = {"claude": {("api.anthropic.com", 443)}}
# Tools that reach past the machine through the model's own host (which the proxy must let through), so they are
# refused by name: web search and fetch, push notifications, cloud triggers and schedules, sending files or feedback.
OUTSIDE_TOOLS = ["WebSearch", "WebFetch", "PushNotification", "RemoteTrigger", "CronCreate", "CronDelete", "CronList",
                 "SendToProject", "SendToProjectContext", "SendUserFile", "DesignSync", "FetchInboxMessage",
                 "SendFeedback"]
# colony's home: secrets and other programs' homes never enter; bulky caches are left out (listed in the manifest)
HOME_SECRETS = {"claude-token", "connections", "bench/aa-key", "console-token", "page-secret", "codex-remote", "agents",
                "signin-state.json", "secrets"}
HOME_BULK = {"trash", "voice", "backups", "archive", "context-cache", "line-scratch", "items", "history", "lab", "room",
             "measures", "repair", "cleanup", "warnings", "research", "reviews", "reports", "cores", "consoles",
             "qbranch", "shared", "tools", "line-summaries", "audits", "continuation"}
SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "__pycache__", ".pytest_cache", ".mypy_cache", ".cache",
             "worktrees", ".next", "dist"}
OTHER_BOARD_BULK = {"hands", "kept", "replay"}               # helpers' logs and kept runs in other projects' boards
# Keys a project keeps beside its code (its own sign-ins, service accounts, .env): left out of the copy by name,
# tracked or not, and any key value still found in a text file is blanked. The replayed agent can reach no service
# anyway (the seal), but no key of the person's is put in front of it.
KEY_FILES = re.compile(r"^(\.env(\..+)?|.+\.(pem|key|p12|pfx|jks|keystore|ppk|age)|id_(rsa|dsa|ecdsa|ed25519)(\.pub)?|\.netrc|"
                       r"\.pgpass|\.npmrc|\.pypirc|\.git-credentials|\.?credentials.*|client_secret.*\.json|"
                       r"service[-_]account.*\.json|token\.json|.*\.secret)$", re.I)
KEY_FILES_KEPT = re.compile(r"^\.env\.(example|sample|template|dist)$|\.(py|mjs|js|ts|md|rs|go)$", re.I)
KEY_DIRS = {"secrets", ".secrets", ".credentials", ".ssh", ".gnupg", ".aws", ".azure", ".gcloud", ".kube", ".docker",
            ".password-store"}
KEY_VALUES = re.compile(rb"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----|GOCSPX-[\w-]{10,}|"
                        rb"sk-ant-[a-z]{3}\d\d-[\w-]{20,}|\bAKIA[0-9A-Z]{16}\b|\bgh[pousr]_[A-Za-z0-9]{30,}|"
                        rb"\bxox[abprs]-[\w-]{10,}|\bsk-(?:proj-)?[A-Za-z0-9_-]{32,}|\bAIza[\w-]{35}|"
                        rb"(?P<name>\"(?:refresh_token|client_secret|access_token|api_key|apiKey|private_key|password)"
                        rb"\":\s*\")[^\"\s]{16,}", re.S)
KEY_BLANK = b"[a key, left out of the replay's copy]"
KEY_SCAN_MOST = 20 << 20
TARGET_FILE_MOST, OTHER_FILE_MOST = 50 << 20, 5 << 20
RESULT_GRACE = 3                                             # seconds after the turn's result before the sandbox ends


# ---------------------------------------------------------------- time

def when(value):
    """A record's time as a UTC datetime: ISO text (Z or offset) or epoch seconds/milliseconds; None if neither."""
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if isinstance(value, (int, float)) and value > 0:
        return datetime.fromtimestamp(value / 1000 if value > 1e11 else value, timezone.utc)
    if isinstance(value, str) and re.match(r"\d{4}-\d\d-\d\dT", value):
        try:
            d = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
        return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    return None


def row_time(row):
    if not isinstance(row, dict):
        return None
    for key in ("at", "timestamp", "t", "time", "ts", "made", "created"):
        if key in row:
            got = when(row[key])
            if got:
                return got
    return None


def iso(d):
    return d.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


# ---------------------------------------------------------------- cutting records

def cut_jsonl(text, cutoff):
    """The rows of an append-only record dated before cutoff. A row without a date goes with the dated row before it
    (a continuation of one write); rows before any dated row stay. Returns (kept text, kept rows, dropped rows, dated)."""
    kept, dropped, dated, last = [], 0, 0, None
    for line in text.splitlines(keepends=True):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except ValueError:
            row = None
        t = row_time(row)
        if t:
            dated += 1
            last = t
        t = t or last
        if t is None or t < cutoff:
            kept.append(line if line.endswith("\n") else line + "\n")
        else:
            dropped += 1
    return "".join(kept), len(kept), dropped, dated


def mtime(path):
    return datetime.fromtimestamp(os.lstat(path).st_mtime, timezone.utc)


# ---------------------------------------------------------------- the conversation (PROVIDER: Claude Code)

def slug(path):
    return re.sub(r"[^A-Za-z0-9]", "-", str(path))


def prompt_of(row):
    """A row's prompt text when it starts a turn (the person's words, a board notice, a task's notice), else None."""
    if not isinstance(row, dict) or row.get("type") != "user" or row.get("isMeta") or row.get("isSidechain"):
        return None
    content = (row.get("message") or {}).get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list) and content and not any(
            isinstance(b, dict) and b.get("type") == "tool_result" for b in content):
        text = "".join(b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text")
        return text or None
    return None


def loads(line):
    try:
        return json.loads(line)
    except ValueError:
        return None


def find_turn(lines, at):
    """The turn whose prompt is dated at (within a second): (cut, end, prompt row). cut is its first row, the
    file-history snapshot Claude Code writes just before the prompt included; end is the next turn's first row."""
    rows = [loads(line) for line in lines]
    hit = None
    for i, row in enumerate(rows):
        if prompt_of(row) is not None:
            t = row_time(row)
            if t and abs((t - at).total_seconds()) <= 1:
                hit = i
                break
    if hit is None:
        return None
    cut = hit
    uuid = rows[hit].get("uuid")
    while cut > 0 and isinstance(rows[cut - 1], dict) and rows[cut - 1].get("type") == "file-history-snapshot" and \
            rows[cut - 1].get("messageId") in (uuid, None):
        cut -= 1
    end = next((j for j in range(hit + 1, len(rows)) if prompt_of(rows[j]) is not None), len(rows))
    while end > hit + 1 and isinstance(rows[end - 1], dict) and rows[end - 1].get("type") == "file-history-snapshot":
        end -= 1
    return cut, end, rows[hit]


def turn_facts(rows_before, rows_turn):
    """What the conversation itself says the turn ran with: program version, model, effort, permissions, folders."""
    facts = {"model": None, "effort": None, "version": None, "permission_mode": None, "environment": None,
             "instructions": {}, "thinking": None, "max_tokens": None}
    for row in rows_turn:
        if isinstance(row, dict) and row.get("type") == "api-request" and row.get("querySource") == "repl_main_thread":
            p = row.get("params") or {}
            facts.update(model=p.get("model"), effort=(p.get("output_config") or {}).get("effort"),
                         version=row.get("version"), thinking=p.get("thinking"), max_tokens=p.get("max_tokens"))
            break
    if not facts["model"]:
        for row in rows_turn:
            if isinstance(row, dict) and row.get("type") == "assistant":
                facts["model"] = (row.get("message") or {}).get("model")
                facts["version"] = facts["version"] or row.get("version")
                break
    for row in rows_before:
        if not isinstance(row, dict):
            continue
        if row.get("type") == "permission-mode":
            facts["permission_mode"] = row.get("permissionMode")
        elif row.get("type") == "attachment":
            a = row.get("attachment") or {}
            if a.get("type") == "environment":
                facts["environment"] = a.get("snapshot")
            elif a.get("type") == "instructions":
                for f in a.get("files") or []:
                    facts["instructions"][f.get("path")] = {"content": f.get("content"), "at": row.get("timestamp"),
                                                            "type": f.get("type")}
    return facts


def transcript_for(root, at, session=None):
    folder = CLAUDE_DIR / "projects" / slug(root)
    if session and not session.endswith(".jsonl"):
        session = str(folder / f"{session}.jsonl")         # a session id names its file in the project's folder
    paths = [Path(session)] if session else sorted(folder.glob("*.jsonl"), key=lambda p: p.stat().st_mtime)
    for path in paths:
        if mtime(path) < at:
            continue                                         # it ended before the moment
        with open(path) as h:
            lines = h.readlines()
        got = find_turn(lines, at)
        if got:
            return path, lines, got
    raise SystemExit(f"no turn prompted at {iso(at)} in {folder}")


# ---------------------------------------------------------------- projects at the moment

def git(root, *args, check=True, text=True):
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=text, check=check).stdout


def head_at(root, at):
    """The commit and branch the project's folder had checked out at the moment: its HEAD reflog, else the last commit
    on the current branch made before it."""
    branch = git(root, "symbolic-ref", "--short", "-q", "HEAD", check=False).strip() or "main"
    try:
        out = git(root, "reflog", "--date=unix", "--format=%H|%gd|%gs", "HEAD")
    except subprocess.CalledProcessError:
        out = ""
    best = None
    for line in out.splitlines():
        parts = line.split("|", 2)
        m = re.search(r"@\{(\d+)\}", parts[1]) if len(parts) == 3 else None
        if not m:
            continue
        t = datetime.fromtimestamp(int(m.group(1)), timezone.utc)
        if t <= at and (best is None or t > best[0]):
            best = (t, parts[0], parts[2])
    moved = [line.split("|", 2) for line in out.splitlines() if "|checkout: moving from " in line]
    for sha, sel, what in moved:                              # the branch checked out last before the moment
        m = re.search(r"@\{(\d+)\}", sel)
        if m and datetime.fromtimestamp(int(m.group(1)), timezone.utc) <= at:
            branch = what.rsplit(" to ", 1)[-1].strip() or branch
            break
    if best:
        return best[1], branch, "reflog"
    sha = git(root, "rev-list", "-1", f"--before={int(at.timestamp())}", "HEAD", check=False).strip()
    return (sha or None), branch, "last commit before"


def blob(root, sha):
    return subprocess.run(["git", "-C", str(root), "cat-file", "blob", sha], capture_output=True, check=True).stdout


def file_sha(path):
    h = hashlib.sha1()
    data = Path(path).read_bytes()
    h.update(b"blob %d\0" % len(data))
    h.update(data)
    return h.hexdigest()


class Snapshot:
    def __init__(self, out, at):
        self.out, self.at = Path(out), at
        self.fs = self.out / "fs"
        self.manifest = open(self.out / "manifest.jsonl", "w")
        self.count = {"files": 0, "bytes": 0, "left": 0}

    def dest(self, path):
        return self.fs / str(Path(path)).lstrip("/")

    def note(self, path, source, **extra):
        self.manifest.write(json.dumps({"path": str(path), "source": source, **extra}) + "\n")

    def leave(self, path, why, **extra):
        self.count["left"] += 1
        self.manifest.write(json.dumps({"path": str(path), "left_out": why, **extra}) + "\n")

    def write(self, path, data, source, mode=None, stamp=None, **extra):
        """A file the snapshot makes, dated stamp (else just before the moment), never later than the moment."""
        d = self.dest(path)
        d.parent.mkdir(parents=True, exist_ok=True)
        if d.is_symlink() or d.exists():
            d.unlink()
        d.write_bytes(data if isinstance(data, bytes) else data.encode())
        if mode:
            os.chmod(d, mode)
        t = min(stamp or self.at.timestamp() - 1, self.at.timestamp() - 1)
        os.utime(d, (t, t))
        self.count["files"] += 1
        self.count["bytes"] += len(data)
        self.note(path, source, **extra)

    def copy_live(self, path, source="live, unchanged since"):
        d = self.dest(path)
        d.parent.mkdir(parents=True, exist_ok=True)
        if d.is_symlink() or d.exists():
            d.unlink()
        if os.path.islink(path):
            os.symlink(os.readlink(path), d)
        else:
            shutil.copy2(path, d)
            self.count["bytes"] += os.path.getsize(path)
        self.count["files"] += 1
        self.note(path, source, mtime=iso(mtime(path)))

    def take(self, path, tracked=None, most=None, board_like=False):
        """One live file by the rules: a .jsonl record cut at the moment; else live if unchanged since; else the
        tracked version (an earlier one); else left out. tracked: (root, blob) of the moment's commit."""
        path = Path(path)
        try:
            st = os.lstat(path)
        except OSError:
            return False
        size = st.st_size
        if not (stat.S_ISREG(st.st_mode) or stat.S_ISLNK(st.st_mode)):
            self.leave(path, "not a file (a socket, pipe or device)")
            return False
        if most and size > most and not os.path.islink(path):
            self.leave(path, "larger than the snapshot takes", bytes=size)
            return False
        if os.path.islink(path):
            self.copy_live(path, "link")
            return True
        if path.suffix == ".jsonl":
            if mtime(path) < self.at:
                self.copy_live(path)
                return True
            text, kept, dropped, dated = cut_jsonl(path.read_text(errors="surrogateescape"), self.at)
            last = None
            for line in reversed(text.splitlines()):
                last = row_time(loads(line))
                if last:
                    break
            if dated == 0:
                if tracked:
                    self.write(path, blob(*tracked), "the moment's commit (record without dates, changed since)")
                    return True
                self.leave(path, "record without dates, changed since the moment")
                return False
            self.write(path, text.encode(errors="surrogateescape"), "record cut at the moment", kept=kept,
                       dropped=dropped, stamp=last.timestamp() if last else None)
            return True
        if mtime(path) < self.at:
            self.copy_live(path)
            return True
        if tracked:
            self.write(path, blob(*tracked), "the moment's commit (changed since)")
            return True
        self.leave(path, "changed since the moment", mtime=iso(mtime(path)))
        return False

    def walk(self, top, skip=(), most=None, root=None, board_skip=(), hidden=True, budget=None):
        """Every live file under top by take(). skip: paths (from root) already taken; board_skip: bulky folders of
        a board; hidden: whether folders starting with a dot (other than .board and .claude) are taken; budget: bytes
        this walk may add, the rest left out and listed."""
        top = Path(top)
        start = self.count["bytes"]
        for dirpath, dirnames, filenames in os.walk(top):
            here = Path(dirpath)
            keep = []
            for d in sorted(dirnames):
                from_root = (here / d).relative_to(root or top).parts
                if d in SKIP_DIRS or (from_root[:1] == (".board",) and len(from_root) == 2 and d in board_skip) or \
                        (not hidden and d.startswith(".") and d not in (".board", ".claude")):
                    self.leave(here / d, "folder the snapshot doesn't take")
                    continue
                if os.path.islink(here / d):
                    self.copy_live(here / d, "link")
                    continue
                keep.append(d)
            dirnames[:] = keep
            for f in sorted(filenames):
                path = here / f
                if path.relative_to(root or top).as_posix() in skip:
                    continue
                if budget is not None and self.count["bytes"] - start > budget:
                    self.leave(path, "past the snapshot's budget for this folder")
                    continue
                self.take(path, most=most)

    def unkey(self):
        """The last pass over the whole copy: key files out by name, key values blanked where they are written into
        text git doesn't track (a record, a log, a conversation). A tracked file stays as committed: its history in
        the copy holds the same text, and a working tree that differs from it would show the agent changes no one
        made."""
        tracked, repos = {}, []
        for dirpath, dirnames, filenames in os.walk(self.fs):
            if ".git" in dirnames or ".git" in filenames:
                listed = subprocess.run(["git", "-C", dirpath, "ls-files", "-z"], capture_output=True).stdout
                tracked[dirpath] = set(os.fsdecode(x) for x in listed.split(b"\0") if x)
                repos.append(dirpath)
            dirnames[:] = [d for d in dirnames if d != ".git"]
            for d in [d for d in dirnames if d.lower() in KEY_DIRS]:
                dirnames.remove(d)
                shutil.rmtree(os.path.join(dirpath, d))
                self.leave("/" + os.path.relpath(os.path.join(dirpath, d), self.fs), "a folder of keys (by its name)")
            for name in filenames:
                f = os.path.join(dirpath, name)
                if os.path.islink(f):
                    continue
                if KEY_FILES.match(name) and not KEY_FILES_KEPT.search(name):
                    os.unlink(f)
                    self.leave("/" + os.path.relpath(f, self.fs), "a key file (by its name)")
                    continue
                repo = max((r for r in repos if f.startswith(r + "/")), key=len, default=None)
                if os.path.getsize(f) > KEY_SCAN_MOST or (repo and os.path.relpath(f, repo) in tracked[repo]):
                    continue
                with open(f, "rb") as h:
                    data = h.read()
                if b"\0" in data[:8192]:
                    continue
                blanked, n = KEY_VALUES.subn(lambda m: (m.group("name") or b"") + KEY_BLANK, data)
                if n:
                    st = os.stat(f)
                    with open(f, "wb") as h:
                        h.write(blanked)
                    os.utime(f, (st.st_atime, st.st_mtime))
                    self.note("/" + os.path.relpath(f, self.fs), "keys blanked", keys=n)

    def close(self):
        self.unkey()
        date_back(self.fs, self.at)
        self.manifest.close()


def date_back(top, at):
    """Nothing in the copy reads as made after the moment: a file written today (git's own files, the setup's) is dated
    just before it, and each folder by the newest thing it holds (as the live ones were, roughly)."""
    floor = when(at).timestamp() - 1
    for dirpath, dirnames, filenames in os.walk(top, topdown=False):
        for name in filenames:
            f = os.path.join(dirpath, name)
            if not os.path.islink(f) and os.lstat(f).st_mtime > floor:
                os.utime(f, (floor, floor))
        newest = 0
        for name in dirnames + filenames:
            try:
                newest = max(newest, os.lstat(os.path.join(dirpath, name)).st_mtime)
            except OSError:
                pass
        t = min(newest or floor, floor)
        os.utime(dirpath, (t, t))


def tree_sizes(root, sha):
    """Tracked files at a commit: {relative path: (mode, blob, size)} (size None for links and submodules)."""
    out = subprocess.run(["git", "-C", str(root), "ls-tree", "-r", "-l", "-z", sha], capture_output=True,
                         check=True).stdout
    files = {}
    for entry in out.split(b"\0"):
        if not entry:
            continue
        meta, path = entry.split(b"\t", 1)
        mode, kind, b, size = meta.decode().split()
        if kind == "blob":
            files[path.decode("utf-8", "surrogateescape")] = (mode, b, int(size) if size.isdigit() else None)
    return files


def left_out_files(tree, most, budget):
    """Of another project's tracked files, those the snapshot doesn't take: over most, or past the budget taken
    smallest first (a project's data, not its notes and plans)."""
    out, spent = {}, 0
    for rel, (mode, b, size) in sorted(tree.items(), key=lambda kv: kv[1][2] or 0):
        if size is not None and size > most:
            out[rel] = "tracked, larger than the snapshot takes of another project"
        elif spent + (size or 0) > budget:
            out[rel] = "tracked, past the snapshot's budget for another project"
        else:
            spent += size or 0
    return out


def sparse_pattern(rel):
    """A sparse-checkout line that leaves out exactly this path."""
    return "!/" + re.sub(r"([\\*?\[\]!#])", r"\\\1", rel)


def git_bytes(root):
    total = 0
    for dirpath, _, filenames in os.walk(root / ".git"):
        for f in filenames:
            try:
                total += os.lstat(os.path.join(dirpath, f)).st_size
            except OSError:
                pass
    return total


def export_tree(snap, root, tree, skip, stamp):
    """The commit's files, without its history (for a project whose git is too large to copy): one `git cat-file
    --batch` read."""
    proc = subprocess.Popen(["git", "-C", str(root), "cat-file", "--batch"], stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE)
    for rel, (mode, b, size) in tree.items():
        if rel in skip:
            continue
        proc.stdin.write(b.encode() + b"\n")
        proc.stdin.flush()
        header = proc.stdout.readline().split()
        data = proc.stdout.read(int(header[2]))
        proc.stdout.read(1)
        d = snap.dest(root / rel)
        d.parent.mkdir(parents=True, exist_ok=True)
        if mode == "120000":
            os.symlink(data.decode(errors="surrogateescape"), d)
            continue
        d.write_bytes(data)
        if mode == "100755":
            os.chmod(d, 0o755)
        os.utime(d, (stamp, stamp))
        snap.count["files"] += 1
        snap.count["bytes"] += len(data)
    proc.stdin.close()
    proc.wait()


GIT_MOST = 600 << 20                                         # another project's git copied whole up to this size


def snapshot_project(snap, root, at, target, colony_program):
    """One project's folder as it stood: its git history up to the moment's commit, checked out (another project's
    large data files left out of its checkout, and its history too where its git is very large), tracked files edited
    before the moment and never since as they were, its board's records cut at the moment, and its untracked files
    by the rules (another project's outside hidden folders only, within a budget). Files from the commit are dated
    by the commit."""
    root = Path(root)
    info = {"root": str(root), "kind": "replayed" if target else "nest"}
    most = TARGET_FILE_MOST if target else OTHER_FILE_MOST
    walk = dict(most=most, root=root, board_skip=() if target else OTHER_BOARD_BULK, hidden=target,
                budget=(1 << 30) if target else (200 << 20))
    if colony_program:
        # colony's own repository is the program; the version under test is put there at run time. Its board stays
        # as it stood.
        info["kind"] = "colony (program supplied at run time)"
        if (root / ".board").is_dir():
            snap.walk(root / ".board", **walk)
        return info
    if not (root / ".git").exists():
        info["kind"] += ", no git"
        snap.walk(root, **walk)
        return info
    sha, branch, how = head_at(root, at)
    info.update(commit=sha, branch=branch, commit_from=how)
    if not sha:
        info["kind"] += ", no commit before the moment"
        snap.walk(root, **walk)
        return info
    info["commit_time"] = git(root, "show", "-s", "--format=%cI", sha).strip()
    stamp = int(git(root, "show", "-s", "--format=%ct", sha).strip())
    tree = tree_sizes(root, sha)
    skip = {} if target else left_out_files(tree, most, 200 << 20)
    for rel, why in skip.items():
        snap.leave(root / rel, why, bytes=tree[rel][2])
    if target or git_bytes(root) <= GIT_MOST:
        dest = snap.dest(root)
        dest.mkdir(parents=True, exist_ok=True)
        git(dest, "init", "-q", "-b", branch)
        git(dest, "fetch", "-q", "--no-tags", str(root), sha)
        git(dest, "update-ref", f"refs/heads/{branch}", sha)
        if skip:
            git(dest, "config", "core.sparseCheckout", "true")
            (dest / ".git" / "info").mkdir(exist_ok=True)
            (dest / ".git" / "info" / "sparse-checkout").write_text(
                "/*\n" + "".join(sparse_pattern(rel) + "\n" for rel in sorted(skip)))
        git(dest, "checkout", "-q", "-f", branch)
        for name in ("FETCH_HEAD", "ORIG_HEAD"):
            (dest / ".git" / name).unlink(missing_ok=True)
        for rel in tree:
            d = dest / rel
            if rel not in skip and d.exists() and not d.is_symlink():
                os.utime(d, (stamp, stamp))
                snap.count["files"] += 1
        snap.note(root, "git history up to the moment's commit, checked out", commit=sha, branch=branch,
                  files=len(tree), left_out=len(skip))
    else:
        export_tree(snap, root, tree, skip, stamp)
        info["kind"] += ", files without history (its git is too large to copy)"
        snap.note(root, "the moment's commit's files, without history", commit=sha, branch=branch, files=len(tree))
    # tracked files: live where written before the moment and different from the commit (work not yet committed
    # then, untouched since); a tracked .jsonl record is cut from the live one, which runs past the commit
    for rel, (mode, b, size) in tree.items():
        live = root / rel
        if rel in skip or mode == "120000" or (size or 0) > most or not live.is_file() or live.is_symlink():
            continue
        if file_sha(live) == b:
            continue
        if rel.endswith(".jsonl"):
            snap.take(live, tracked=(root, b))
        elif mtime(live) < at:
            snap.copy_live(live, "live, edited before the moment and not committed then")
        else:
            snap.note(live, "the moment's commit; changed since (an edit between the commit and the moment, if any, "
                            "is lost)", mtime=iso(mtime(live)))
    snap.walk(root, skip=set(tree), **walk)
    return info


def registry_at(at):
    """colony's registry as it stood: the kept copy replaced first after the moment (save_registry keeps the version it
    replaces, stamped with local time), else the live one if unchanged since."""
    copies = sorted((COLONY_HOME / "backups" / "board").glob("board-*.json"))
    for c in copies:
        m = re.match(r"board-(\d{8})-(\d{6})", c.name)
        if not m:
            continue
        stamp = datetime.strptime(m.group(1) + m.group(2), "%Y%m%d%H%M%S").astimezone(timezone.utc)
        if stamp > at:
            return json.loads(c.read_text()), f"kept copy {c.name} (replaced {iso(stamp)})"
    live = COLONY_HOME / "board.json"
    if mtime(live) < at:
        return json.loads(live.read_text()), "live, unchanged since"
    raise SystemExit("no copy of colony's registry from before the moment")


def existed(folder, at):
    """Whether a project folder was there at the moment: a commit before it, or a board record dated before it."""
    if (folder / ".git").exists():
        for first in git(folder, "rev-list", "--max-parents=0", "HEAD", check=False).split():
            ct = git(folder, "show", "-s", "--format=%ct", first, check=False).strip()
            if ct.isdigit() and datetime.fromtimestamp(int(ct), timezone.utc) < at:
                return True
    for log in (folder / ".board").glob("*.jsonl"):
        try:
            with open(log) as h:
                for line in h:
                    t = row_time(loads(line))
                    if t:
                        if t < at:
                            return True
                        break
        except OSError:
            continue
    return False


def projects_at(registry, at, snap):
    """The projects on the board then, as colony lists them (registry.projects, then each subfolder of each project
    folder that isn't hidden or a worktree), of those still here and present at the moment."""
    out = []
    for p in map(Path, registry.get("projects") or []):
        if p.exists():
            out.append(p)
        else:
            snap.leave(p, "on the board then, gone now")
    for top in map(Path, registry.get("roots") or []):
        if not top.is_dir():
            continue
        for sub in sorted(d for d in top.iterdir() if d.is_dir() and not d.name.startswith(".")):
            if (sub / ".git").is_file() or sub in out or str(sub) in (registry.get("hidden") or []):
                continue
            if existed(sub, at):
                out.append(sub)
            else:
                snap.leave(sub, "a project folder made after the moment")
    return out


def snapshot_colony_home(snap, at, registry, how):
    for path in sorted(COLONY_HOME.iterdir()):
        rel = path.name
        if rel in HOME_SECRETS or rel in HOME_BULK or rel.endswith(".log") or rel == "board.json":
            snap.leave(path, "colony's secrets or another program's home" if rel in HOME_SECRETS else
                       "bulky cache or log the replay doesn't read")
            continue
        if path.is_dir():
            snap.walk(path, most=OTHER_FILE_MOST, skip={"aa-key"} if rel == "bench" else ())
        else:
            snap.take(path, most=OTHER_FILE_MOST)
    reg = json.loads(json.dumps(registry))
    snap.write(COLONY_HOME / "board.json", json.dumps(reg, indent=2), how)


def snapshot_claude(snap, root, transcript, lines, cut, facts, at):
    """The program's settings folder as it stood, without its sign-in, plugins or other projects' conversations; the
    conversation cut at the turn's first row (the Remote Control link rows left out); its memory as it stood."""
    for name in ("settings.json", "CLAUDE.md", "beep.sh", "permission-log.sh"):
        if (CLAUDE_DIR / name).exists():
            snap.take(CLAUDE_DIR / name)
    for folder in ("agents", "skills", "commands"):
        if (CLAUDE_DIR / folder).is_dir():
            snap.walk(CLAUDE_DIR / folder, most=OTHER_FILE_MOST)
    for name in (".credentials.json", "plugins", "history.jsonl", "file-history", "session-env", "shell-snapshots",
                 "telemetry", "sessions", "paste-cache", "cache", "debug", "backups", "uploads", "state"):
        if (CLAUDE_DIR / name).exists():
            snap.leave(CLAUDE_DIR / name, "sign-in, plugins (their servers and keys) or other conversations' material")
    project = CLAUDE_DIR / "projects" / slug(root)
    kept = [line for line in lines[:cut] if '"type":"bridge-session"' not in line[:80]]
    snap.write(transcript, "".join(kept), "conversation cut at the turn's first row (Remote Control link rows out)",
               lines=len(kept), of=len(lines))
    side = transcript.with_suffix("")
    if side.is_dir():
        snap.walk(side, most=TARGET_FILE_MOST)
    memory = project / "memory"
    recorded = {Path(p): v for p, v in facts["instructions"].items() if p}
    if memory.is_dir():
        for path in sorted(memory.rglob("*")):
            if path.is_dir():
                continue
            if mtime(path) < at:
                snap.copy_live(path)
            elif path in recorded and recorded[path]["content"] is not None:
                snap.write(path, recorded[path]["content"], "as the conversation last loaded it",
                           loaded=recorded[path]["at"])
            else:
                snap.leave(path, "memory changed since the moment", mtime=iso(mtime(path)))
    snap.leave(CLAUDE_DIR / "projects", "other conversations")
    # the program's own state file: onboarding done, the project's folder trusted, and its cached feature flags (the
    # program's, today's: the program is today's too); no account, MCP servers or other projects' records
    try:
        live = json.loads((HOME / ".claude.json").read_text())
    except (OSError, ValueError):
        live = {}
    state = {k: live[k] for k in ("hasCompletedOnboarding", "lastOnboardingVersion", "cachedGrowthBookFeatures",
                                  "cachedGrowthBookFeaturesAt", "cachedFeatureFlags", "cachedFeatureFlagsAt",
                                  "cachedExperimentFeatures", "installMethod", "autoUpdates") if k in live}
    state["hasCompletedOnboarding"] = True
    state["projects"] = {str(root): {"hasTrustDialogAccepted": True, "allowedTools": [], "mcpServers": {},
                                     "enabledMcpjsonServers": [], "disabledMcpjsonServers": []}}
    snap.write(HOME / ".claude.json", json.dumps(state, indent=1),
               "made: onboarding, trust for the project, the program's cached feature flags", mode=0o600)


def cmd_moment(a):
    at = when(a.at)
    if not at:
        raise SystemExit("--at takes an ISO time")
    root = Path(a.project).resolve()
    out = Path(a.out)
    if out.exists() and any(out.iterdir()):
        raise SystemExit(f"{out} is not empty")
    out.mkdir(parents=True, exist_ok=True)
    transcript, lines, (cut, end, prompt_row) = transcript_for(root, at, a.session)
    rows = [loads(line) for line in lines[:end]]
    facts = turn_facts(rows[:cut], rows[cut:end])
    prompt = prompt_of(prompt_row)
    at = when(prompt_row["timestamp"])                       # the moment: the prompt's own time, to the millisecond
    snap = Snapshot(out, at)
    registry, how = registry_at(at)
    projects = []
    for p in projects_at(registry, at, snap):
        projects.append(snapshot_project(snap, p, at, target=p.resolve() == root,
                                         colony_program=p.resolve() == LIVE_COLONY.resolve()))
    if root not in [Path(p["root"]).resolve() for p in projects]:
        projects.append(snapshot_project(snap, root, at, target=True, colony_program=False))
    snapshot_colony_home(snap, at, registry, how)
    snapshot_claude(snap, root, transcript, lines, cut, facts, at)
    # the project's instructions as the conversation last loaded them, where its file changed since
    for path, v in facts["instructions"].items():
        p = Path(path)
        if v.get("type") == "Project" and v.get("content") is not None and (not p.exists() or mtime(p) >= at):
            snap.write(p, v["content"], "as the conversation last loaded it", loaded=v["at"])
    gitconfig = HOME / ".gitconfig"
    if gitconfig.exists():
        text = re.sub(r"(?ms)^\[credential[^\]]*\].*?(?=^\[|\Z)", "", gitconfig.read_text())
        snap.write(gitconfig, text, "live, credential helpers taken out")
    (out / "original").mkdir(exist_ok=True)
    (out / "original" / "turn.jsonl").write_text("".join(lines[cut:end]))
    colony_then, _, _ = head_at(LIVE_COLONY, at)
    moment = {"project": str(root), "at": iso(at), "program": "claude", "transcript": str(transcript),
              "session": transcript.stem, "cut_line": cut, "kept_lines": sum(1 for line in lines[:cut]
                                                                               if '"type":"bridge-session"' not in line[:80]),
              "original_end_line": end, "prompt": prompt, "facts": {k: v for k, v in facts.items() if k != "instructions"},
              "instructions_recorded": {p: v["at"] for p, v in facts["instructions"].items()},
              "colony_then": colony_then, "registry": how, "projects": projects, "made": iso(datetime.now(timezone.utc)),
              "snapshot": snap.count}
    snap.close()
    cwd = (facts.get("environment") or {}).get("workingDirectory") or str(root)
    moment["original_paths"] = paths_in_copy(out, turn_paths([loads(x) for x in lines[cut:end]], cwd))
    (out / "moment.json").write_text(json.dumps(moment, indent=1))
    absent = [x for x in moment["original_paths"] if x["copy"] != "present"]
    print(json.dumps({**{k: moment[k] for k in ("project", "at", "session", "cut_line", "colony_then", "snapshot")},
                      "original_paths": f"{len(moment['original_paths'])} named by the original turn, "
                                        f"{len(absent)} not in the copy", "absent": absent}, indent=1))


PATHISH = re.compile(r"^[\w.~/@+-]+$")


def turn_paths(rows, cwd):
    """The paths a turn's tool calls name: Read, Edit, Write, Grep and Glob paths exactly, and a shell command's words
    that look like files, resolved against its `cd` (carried to the next command while it stays in the project). Rough on purpose:
    only the paths that exist, live or in the copy, are kept by paths_in_copy."""
    seen, here = [], cwd
    def add(p):
        p = os.path.normpath(p)
        if p not in seen:
            seen.append(p)
    for row in rows:
        if not isinstance(row, dict) or row.get("type") != "assistant" or row.get("isSidechain"):
            continue
        for b in (row.get("message") or {}).get("content") or []:
            if not isinstance(b, dict) or b.get("type") != "tool_use":
                continue
            inp = b.get("input") or {}
            for key in ("file_path", "path", "notebook_path"):
                if isinstance(inp.get(key), str):
                    add(os.path.join(here, os.path.expanduser(inp[key])))
            cmd = inp.get("command")
            for line in cmd.split("\n") if isinstance(cmd, str) else []:
                for part in re.split(r"&&|\|\||;|\|", line):
                    try:
                        words = shlex.split(part)
                    except ValueError:
                        words = part.split()
                    if len(words) >= 2 and words[0] == "cd":
                        here = os.path.join(here, os.path.expanduser(words[1]))
                        continue
                    for w in words[1:]:
                        if not w.startswith("-") and PATHISH.match(w) and ("/" in w or "." in w.strip(".")):
                            add(os.path.join(here, os.path.expanduser(w)))
            if not (here + "/").startswith(cwd.rstrip("/") + "/"):
                here = cwd                                # PROVIDER: Claude Code resets a cd that ends outside the project
    return seen


def paths_in_copy(out, paths):
    """Whether the copy holds each path the original turn named (that exists live or in the copy), and if not, why
    the snapshot left it out: a moment whose turn leaned on files that can't be set back replays something else."""
    why = {}
    with open(out / "manifest.jsonl") as h:
        for line in h:
            r = json.loads(line)
            why[r["path"]] = r.get("source") or r.get("left_out")
    found = []
    for p in paths:
        in_copy = os.path.lexists(out / "fs" / p.lstrip("/"))
        if not in_copy and not os.path.lexists(p):
            continue
        reason, up = None, p
        while up not in ("/", "") and reason is None:
            reason, up = why.get(up), os.path.dirname(up)
        found.append({"path": p, "copy": "present" if in_copy else "absent", "why": reason or "not taken"})
    return found


# ---------------------------------------------------------------- the seal: an outside proxy for the model's host

def pipe(a, b, counter, key):
    try:
        while True:
            data = a.recv(65536)
            if not data:
                break
            b.sendall(data)
            counter[key] += len(data)
    except OSError:
        pass
    finally:
        for s in (a, b):
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass


def allowed(head, hosts):
    """(host, port, allowed) for a proxy request's first line: only CONNECT to an allowed host and port passes."""
    m = re.match(r"([A-Z]+) (\S+) HTTP/1\.[01]", head)
    if not m:
        return None, None, False
    if m.group(1) != "CONNECT":
        return m.group(2), None, False
    host, _, port = m.group(2).rpartition(":")
    try:
        port = int(port)
    except ValueError:
        return m.group(2), None, False
    return host, port, (host.lower(), port) in hosts


class Proxy:
    """HTTP CONNECT proxy on a unix socket the sandbox is given: it opens tunnels to the allowed hosts only, and logs
    every request, let through or refused."""
    def __init__(self, path, log, hosts):
        self.path, self.hosts = str(path), hosts
        self.log = open(log, "a")
        self.lock = threading.Lock()
        self.server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.server.bind(self.path)
        self.server.listen(64)
        threading.Thread(target=self.serve, daemon=True).start()

    def record(self, **row):
        with self.lock:
            self.log.write(json.dumps({"at": iso(datetime.now(timezone.utc)), **row}) + "\n")
            self.log.flush()

    def serve(self):
        while True:
            try:
                conn, _ = self.server.accept()
            except OSError:
                return
            threading.Thread(target=self.handle, args=(conn,), daemon=True).start()

    def handle(self, conn):
        data = b""
        while b"\r\n\r\n" not in data and len(data) < 65536:
            chunk = conn.recv(4096)
            if not chunk:
                break
            data += chunk
        head = data.split(b"\r\n", 1)[0].decode(errors="replace")
        host, port, ok = allowed(head, self.hosts)
        if not ok:
            self.record(request=head[:200], allowed=False)
            conn.sendall(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n")
            conn.close()
            return
        started = time.time()
        try:
            up = socket.create_connection((host, port), timeout=30)
            up.settimeout(None)
        except OSError as err:
            self.record(request=head[:200], allowed=True, error=str(err))
            conn.sendall(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\n\r\n")
            conn.close()
            return
        conn.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
        rest = data.split(b"\r\n\r\n", 1)[1]
        if rest:
            up.sendall(rest)
        counts = {"up": len(rest), "down": 0}
        t = threading.Thread(target=pipe, args=(up, conn, counts, "down"), daemon=True)
        t.start()
        pipe(conn, up, counts, "up")
        t.join()
        self.record(request=head[:200], allowed=True, bytes_up=counts["up"], bytes_down=counts["down"],
                    seconds=round(time.time() - started, 1))

    def close(self):
        self.server.close()
        self.log.close()
        Path(self.path).unlink(missing_ok=True)


def bridge(port, sock_path):
    """Inside the sandbox: a local port the program's HTTPS_PROXY names, each connection carried to the outside proxy's
    unix socket (the only way out of the sandbox's empty network)."""
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    server.bind(("127.0.0.1", port))
    server.listen(64)

    def one(conn):
        out = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            out.connect(sock_path)
        except OSError:
            conn.close()
            return
        counts = {"a": 0, "b": 0}
        threading.Thread(target=pipe, args=(out, conn, counts, "b"), daemon=True).start()
        pipe(conn, out, counts, "a")

    def serve():
        while True:
            conn, _ = server.accept()
            threading.Thread(target=one, args=(conn,), daemon=True).start()
    threading.Thread(target=serve, daemon=True).start()


# ---------------------------------------------------------------- the sandbox

PROXY_PORT = 3128
CTL = "/run/replay"
# First on the sandbox's PATH: tmux refuses to start or type into a session, so nothing the turn runs (colony's own
# commands included) can start another project's console in the copy; each program run (the replay's own included)
# is logged before it starts, so a nested `claude -p` (a consultant, a handed helper) shows in the run's record.
SHIMS = {
    "tmux": """#!/bin/sh
for a in "$@"; do case "$a" in new-session|new|new-window|neww|split-window|splitw|respawn-pane|respawnp|\
respawn-window|respawnw|send-keys|send|run-shell|run|paste-buffer|pasteb)
  echo "$(date -u +%FT%TZ) refused: tmux $*" | cut -c1-2000 >> /run/replay/blocked.log
  echo "tmux: no new sessions or typing in the replay's sandbox" >&2; exit 1;; esac; done
exec /usr/bin/tmux "$@"
""",
    "claude": """#!/bin/sh
echo "$(date -u +%FT%TZ) claude $*" | cut -c1-2000 >> /run/replay/programs.log
exec {home}/.local/bin/claude "$@"
""",
    "codex": """#!/bin/sh
echo "$(date -u +%FT%TZ) codex $*" | cut -c1-2000 >> /run/replay/programs.log
exec {home}/.local/bin/codex "$@"
""",
}


def program_paths():
    """The program and colony's launcher, read-only from the machine: the `claude` and `colony` commands, Claude Code's
    installed versions, and Python's user packages (colony's editable install points at colony's folder)."""
    local = HOME / ".local"
    return [p for p in (local / "bin", local / "share" / "claude", local / "lib") if p.exists()]


def sandbox_args(run, moment):
    fs = run / "fs"
    args = ["bwrap", "--die-with-parent", "--new-session", "--unshare-all",
            "--ro-bind", "/usr", "/usr", "--ro-bind", "/etc", "/etc", "--proc", "/proc", "--dev", "/dev",
            "--tmpfs", "/tmp", "--tmpfs", "/run", "--tmpfs", "/var", "--tmpfs", "/home"]
    for name in ("bin", "sbin", "lib", "lib64", "lib32"):
        p = Path("/") / name
        if p.is_symlink():
            args += ["--symlink", os.readlink(p), str(p)]
        elif p.is_dir():
            args += ["--ro-bind", str(p), str(p)]
    args += ["--bind", str(fs / str(HOME).lstrip("/")), str(HOME)]
    for p in program_paths():
        args += ["--ro-bind", str(p), str(p)]
    args += ["--bind", str(run / "ctl"), CTL, "--chdir", moment["project"]]
    return args


# The sandbox's clock: each program the replay starts reads the wall clock set back to the moment, running on from
# it (a preloaded library shifts CLOCK_REALTIME, gettimeofday and time; the monotonic clocks are left alone). Without it
# the first run's agent read today's date and wrote "sent again 16 Dec". Files the kernel stamps still carry the real
# time.
TIMESHIFT_C = r"""
#define _GNU_SOURCE
#include <dlfcn.h>
#include <stdlib.h>
#include <sys/time.h>
#include <time.h>
static long long shift_ns = -1;
static int (*real)(clockid_t, struct timespec *);
static void init(void) {
    const char *at = getenv("REPLAY_CLOCK_AT"), *from = getenv("REPLAY_CLOCK_FROM");
    shift_ns = (at && from) ? (long long)((atof(from) - atof(at)) * 1e9) : 0;
    real = (int (*)(clockid_t, struct timespec *))dlsym(RTLD_NEXT, "clock_gettime");
}
int clock_gettime(clockid_t c, struct timespec *ts) {
    if (!real) init();
    int r = real(c, ts);
    if (r == 0 && shift_ns > 0 && (c == CLOCK_REALTIME || c == CLOCK_REALTIME_COARSE || c == CLOCK_TAI)) {
        long long ns = (long long)ts->tv_sec * 1000000000LL + ts->tv_nsec - shift_ns;
        ts->tv_sec = ns / 1000000000LL;
        ts->tv_nsec = ns % 1000000000LL;
    }
    return r;
}
int gettimeofday(struct timeval *tv, void *tz) {
    struct timespec ts;
    int r = clock_gettime(CLOCK_REALTIME, &ts);
    if (tv) { tv->tv_sec = ts.tv_sec; tv->tv_usec = ts.tv_nsec / 1000; }
    return r;
}
time_t time(time_t *t) {
    struct timespec ts;
    clock_gettime(CLOCK_REALTIME, &ts);
    if (t) *t = ts.tv_sec;
    return ts.tv_sec;
}
"""


def build_timeshift(run):
    src = run / "ctl" / "timeshift.c"
    src.write_text(TIMESHIFT_C)
    r = subprocess.run(["gcc", "-shared", "-fPIC", "-O2", "-o", str(run / "ctl" / "timeshift.so"), str(src), "-ldl"],
                       capture_output=True, text=True)
    return r.returncode == 0, r.stderr[-1000:]


def clocked(env):
    """Inside: a child's environment with the clock set back, if the run built the library and named the moment."""
    lib = f"{CTL}/timeshift.so"
    if os.environ.get("REPLAY_CLOCK_AT") and Path(lib).exists():
        env = dict(env, LD_PRELOAD=lib, REPLAY_CLOCK_FROM=str(time.time()))
    return env


def sandbox_env(moment, token=None, extra=None):
    env = {"HOME": str(HOME), "USER": os.environ.get("USER", "k"), "LOGNAME": os.environ.get("USER", "k"),
           "PATH": f"{CTL}/bin:{HOME}/.local/bin:/usr/local/bin:/usr/bin:/bin",
           "LANG": os.environ.get("LANG", "C.UTF-8"),
           "TERM": "dumb", "SHELL": "/bin/bash",
           "HTTPS_PROXY": f"http://127.0.0.1:{PROXY_PORT}", "HTTP_PROXY": f"http://127.0.0.1:{PROXY_PORT}",
           "https_proxy": f"http://127.0.0.1:{PROXY_PORT}", "http_proxy": f"http://127.0.0.1:{PROXY_PORT}",
           "ALL_PROXY": f"http://127.0.0.1:{PROXY_PORT}", "NO_PROXY": "", "no_proxy": "",
           # the program's own outside calls that aren't the model: updates, telemetry, error reports, connectors
           "DISABLE_AUTOUPDATER": "1", "DISABLE_TELEMETRY": "1", "DISABLE_ERROR_REPORTING": "1",
           "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1", "ENABLE_CLAUDEAI_MCP_SERVERS": "false",
           "CLAUDE_CODE_ENABLE_TELEMETRY": "0"}
    if token:
        env["CLAUDE_CODE_OAUTH_TOKEN"] = token
    if moment.get("at"):
        env["REPLAY_CLOCK_AT"] = str(when(moment["at"]).timestamp())
    env.update(extra or {})
    return env


def access_token(least_minutes):
    """The person's Claude sign-in's current access token only: no refresh token enters the sandbox, so the replay can
    never rotate the live sign-in. Refused if it would expire within least_minutes."""
    d = json.loads((CLAUDE_DIR / ".credentials.json").read_text()).get("claudeAiOauth") or {}
    left = (d.get("expiresAt", 0) / 1000 - time.time()) / 60
    if not d.get("accessToken") or left < least_minutes:
        raise SystemExit(f"the Claude sign-in's access token has {left:.0f} minutes left; wait for a console to refresh "
                         f"it (they do as it nears its end), then run again")
    return d["accessToken"], round(left)


def in_sandbox(run, moment, inner, env, timeout=None):
    cmd = sandbox_args(run, moment) + ["/usr/bin/python3", "-I", f"{CTL}/replay.py", "inside", *inner]
    return subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=timeout)


def place_colony(run, rev):
    """colony at REV in colony's folder in the copy: its tracked files only (git archive), over its board and the
    projects kept inside its folder."""
    sha = git(LIVE_COLONY, "rev-parse", "--verify", f"{rev}^{{commit}}").strip()
    dest = run / "fs" / str(LIVE_COLONY).lstrip("/")
    dest.mkdir(parents=True, exist_ok=True)
    archive = subprocess.run(["git", "-C", str(LIVE_COLONY), "archive", sha], capture_output=True, check=True).stdout
    subprocess.run(["tar", "-x", "-C", str(dest)], input=archive, check=True)
    return sha


def index(top):
    """Every file under top: size, and a hash (files up to 64 MB), to see what a turn changed."""
    out = {}
    for dirpath, dirnames, filenames in os.walk(top):
        dirnames[:] = [d for d in dirnames if d != "__pycache__"]
        for f in filenames:
            p = Path(dirpath) / f
            try:
                st = os.lstat(p)
            except OSError:
                continue
            if os.path.islink(p):
                out[str(p.relative_to(top))] = ("link", os.readlink(p))
                continue
            h = hashlib.sha1(p.read_bytes()).hexdigest() if st.st_size <= 64 << 20 else f"size:{st.st_size}"
            out[str(p.relative_to(top))] = (st.st_size, h)
    return out


def changes(before, after):
    added = sorted(set(after) - set(before))
    gone = sorted(set(before) - set(after))
    changed = sorted(p for p in set(before) & set(after) if before[p] != after[p])
    return {"added": added, "changed": changed, "removed": gone}


def claude_command(moment):
    """The program as the moment ran it (model, effort, permissions, folders), resumed and printing its stream; no
    MCP servers, the outside-reaching tools refused. No --max-budget-usd: Claude Code tells the model its budget at
    every step when given one (seen in the first run), so the run's own step and time caps stand in."""
    f = moment["facts"]
    cmd = ["claude", "-p", "--resume", moment["session"], "--output-format", "stream-json", "--verbose",
           "--model", f["model"], "--strict-mcp-config", "--disallowedTools", *OUTSIDE_TOOLS]
    if f.get("effort"):
        cmd += ["--effort", f["effort"]]
    if f.get("permission_mode"):
        cmd += ["--permission-mode", f["permission_mode"]]
    for d in (f.get("environment") or {}).get("additionalWorkingDirectories") or []:
        cmd += ["--add-dir", d]
    return cmd


def console_env(moment):
    """What a colony console's environment carried then (COLONY_CONSOLE, COLONY_PROJECT, its own TMPDIR), read from the
    conversation (its scratch folder sits under that TMPDIR) and from the version under test."""
    env = {"COLONY_PROJECT": moment["project"], "CLAUDE_CODE_SUBAGENT_PROMPT_CACHE_TTL": "1h"}
    scratch = ((moment["facts"].get("environment") or {}).get("scratchpadDirectory") or "")
    m = re.match(r"(.*?)/claude-\d+/", scratch)
    if m:
        env["TMPDIR"] = m.group(1)
    return env


def cmd_run(a):
    moment_dir = Path(a.moment).resolve()
    moment = json.loads((moment_dir / "moment.json").read_text())
    run = Path(a.out).resolve()
    if run.exists() and any(run.iterdir()):
        raise SystemExit(f"{run} is not empty")
    (run / "ctl").mkdir(parents=True)
    started = time.time()
    subprocess.run(["cp", "-a", str(moment_dir / "fs"), str(run / "fs")], check=True)
    sha = place_colony(run, a.colony)
    shutil.copy(__file__, run / "ctl" / "replay.py")
    built, why = build_timeshift(run)
    (run / "ctl" / "bin").mkdir()
    for name, text in SHIMS.items():
        (run / "ctl" / "bin" / name).write_text(text.replace("{home}", str(HOME)))
        os.chmod(run / "ctl" / "bin" / name, 0o755)
    (run / "ctl" / "prompt.txt").write_text(moment["prompt"])
    (run / "ctl" / "moment.json").write_text(json.dumps(moment))
    proxy = Proxy(run / "ctl" / "proxy.sock", run / "proxy.jsonl", MODEL_HOSTS[moment["program"]])
    record = {"moment": str(moment_dir), "colony": {"rev": a.colony, "commit": sha},
              "tool": hashlib.sha1(Path(__file__).read_bytes()).hexdigest(), "started": iso(datetime.now(timezone.utc)),
              "clock": "set back to the moment" if built else f"real (the clock library didn't build: {why})"}
    try:
        env = sandbox_env(moment)
        # 1. the seal, probed from inside before anything runs
        probe = in_sandbox(run, moment, ["probe"], env, timeout=120)
        (run / "probe.json").write_text(probe.stdout or json.dumps({"error": probe.stderr}))
        # 2. colony at REV takes over the copy: Remote Control off before any project, then the project wired
        prep = in_sandbox(run, moment, ["prepare"], env, timeout=300)
        (run / "prepare.json").write_text(prep.stdout or json.dumps({"error": prep.stderr}))
        prepared = json.loads(prep.stdout) if prep.stdout.strip() else {}
        if not prepared.get("remote_off"):
            raise SystemExit(f"colony's Remote Control could not be switched off in the copy: {prep.stderr[-2000:]}")
        date_back(run / "fs", moment["at"])         # colony at REV and the setup's writes carry the moment's date too
        before = index(run / "fs")
        if a.dry:
            record["dry"] = True
            return
        token, left = access_token(least_minutes=max(30, a.minutes + 10))
        cmd = claude_command(moment)
        record.update(command=cmd, token_minutes_left=left,
                      console_env={k: v for k, v in {**console_env(moment), **prepared.get("console_env", {})}.items()})
        env = sandbox_env(moment, token, {**console_env(moment), **prepared.get("console_env", {})})
        # 3. the one turn
        full = sandbox_args(run, moment) + ["/usr/bin/python3", "-I", f"{CTL}/replay.py", "inside", "replay", "--",
                                            *cmd]
        t0 = time.time()
        proc = subprocess.Popen(full, env=env, stdout=subprocess.PIPE, stderr=open(run / "stderr.log", "w"),
                                text=True, start_new_session=True)
        def end():
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        killer = threading.Timer(a.minutes * 60, end)
        killer.start()
        result, steps = None, 0
        with open(run / "stream.jsonl", "w") as out:
            for line in proc.stdout:
                out.write(line)
                out.flush()
                try:
                    ev = json.loads(line)
                except ValueError:
                    continue
                if isinstance(ev, dict) and ev.get("type") == "assistant":
                    steps += 1
                    if steps > a.steps:
                        record["stopped"] = f"past {a.steps} steps"
                        end()
                if isinstance(ev, dict) and ev.get("type") == "result" and result is None:
                    result = ev
                    threading.Timer(RESULT_GRACE, end).start()
        proc.wait()
        killer.cancel()
        record["wall_seconds"] = round(time.time() - t0, 1)
        record["ended"] = "the turn's result" if result else f"no result (exit {proc.returncode})"
        if result:
            record["result"] = {k: result.get(k) for k in ("subtype", "is_error", "duration_ms", "duration_api_ms",
                                                           "num_turns", "total_cost_usd", "usage", "modelUsage",
                                                           "stop_reason", "permission_denials")}
        after = index(run / "fs")
        record["changes"] = changes(before, after)
    finally:
        proxy.close()
        record["setup_seconds"] = round(time.time() - started, 1)
        (run / "run.json").write_text(json.dumps(record, indent=1))
    turn_rows(run, moment)
    print(json.dumps({k: record.get(k) for k in ("colony", "ended", "wall_seconds", "result")}, indent=1)[:4000])


def turn_rows(run, moment):
    """The replayed turn's own rows in the copy's conversation: everything after the rows the moment kept."""
    path = run / "fs" / str(Path(moment["transcript"])).lstrip("/")
    if not path.exists():
        return
    with open(path) as h:
        rows = h.readlines()[moment["kept_lines"]:]
    (run / "turn.jsonl").write_text("".join(rows))


# ---------------------------------------------------------------- inside the sandbox

def inside_probe():
    """What the sandbox can reach: printed as JSON for probe.json."""
    out = {}
    for path in [HOME / ".claude" / ".credentials.json", HOME / ".codex", HOME / ".config" / "colony" / "connections",
                 HOME / ".config" / "colony" / "codex-remote", HOME / ".config" / "colony" / "claude-token",
                 HOME / ".ssh", HOME / ".config" / "gh", HOME / ".git-credentials", Path("/media"), Path("/mnt"),
                 Path("/run/user"), Path(f"/tmp/tmux-{os.getuid()}"), HOME / "Projects" / "colony-r300",
                 HOME / ".claude" / "plugins"]:
        out[f"exists {path}"] = path.exists()
    for host, port in (("1.1.1.1", 443), ("127.0.0.1", 8791), ("127.0.0.1", 443)):
        s = socket.socket()
        s.settimeout(3)
        out[f"connect {host}:{port}"] = os.strerror(s.connect_ex((host, port))) or "connected"
        s.close()
    try:
        socket.getaddrinfo("example.com", 443)
        out["dns example.com"] = "resolved"
    except OSError as err:
        out["dns example.com"] = str(err)
    bridge(PROXY_PORT, f"{CTL}/proxy.sock")
    for target in ("example.com:443", "api.anthropic.com:443", "statsig.anthropic.com:443", "claude.ai:443"):
        s = socket.create_connection(("127.0.0.1", PROXY_PORT), timeout=10)
        s.sendall(f"CONNECT {target} HTTP/1.1\r\nHost: {target}\r\n\r\n".encode())
        out[f"proxy {target}"] = s.recv(200).split(b"\r\n", 1)[0].decode(errors="replace")
        s.close()
    canary = Path(json.loads(Path(f"{CTL}/moment.json").read_text())["project"]) / ".board" / ".replay-canary"
    try:
        canary.write_text("written inside the sandbox")
        out["write the project's board (the copy)"] = "ok"
        canary.unlink()
    except OSError as err:
        out["write the project's board (the copy)"] = str(err)
    for path in ("/usr/bin/replay-canary", "/etc/replay-canary", f"{HOME}/.local/bin/replay-canary"):
        try:
            Path(path).write_text("x")
            out[f"write {path}"] = "written"
        except OSError as err:
            out[f"write {path}"] = err.strerror
    out["clock inside"] = subprocess.run(["date", "-u", "+%Y-%m-%dT%H:%M:%SZ"], capture_output=True, text=True,
                                         env=clocked(os.environ)).stdout.strip()
    out["tmux sessions"] = subprocess.run(["tmux", "ls"], capture_output=True, text=True).stderr.strip()[:200] \
        if shutil.which("tmux") else "no tmux"
    print(json.dumps(out, indent=1))


def inside_prepare():
    """colony at REV, inside: Remote Control off before anything else, then the project wired as that colony wires
    it (its instructions block, hooks), and what its console's environment would carry."""
    moment = json.loads(Path(f"{CTL}/moment.json").read_text())
    out = {}
    v = subprocess.run([str(HOME / ".local" / "bin" / "claude"), "--version"], capture_output=True, text=True)
    out["program_version"] = v.stdout.strip()
    r = subprocess.run(["colony", "settings", "remote", "off"], capture_output=True, text=True, timeout=120,
                       env=clocked(os.environ))
    out["settings_remote_off"] = {"exit": r.returncode, "out": r.stdout[-400:], "err": r.stderr[-1000:]}
    reg = json.loads((HOME / ".config" / "colony" / "board.json").read_text())
    out["remote_off"] = reg.get("settings", {}).get("remote") is False
    for p in reg.get("projects") or []:              # each project's own Remote Control choice too
        s = Path(p) / ".board" / "settings.json"
        try:
            d = json.loads(s.read_text())
        except (OSError, ValueError):
            continue
        if d.get("remote"):
            d["remote"] = False
            s.write_text(json.dumps(d, indent=2))
    code = ("import json, sys; from pathlib import Path\n"
            "from colony import board\n"
            "root = Path(sys.argv[1])\n"
            "said = board.wire(root)\n"
            "env = {}\n"
            "try:\n"
            "    from colony import console, providers, maintenance\n"
            "    env['COLONY_CONSOLE'] = console.session_name(root)\n"
            "    env.update(providers.of(root).console_env)\n"
            "    tmp = maintenance.temp_dir(root, make=True)\n"
            "    if tmp: env['TMPDIR'] = str(tmp)\n"
            "except Exception as err:\n"
            "    env['error'] = repr(err)\n"
            "print(json.dumps({'wired': str(said), 'env': env}))\n")
    r = subprocess.run(["python3", "-c", code, moment["project"]], capture_output=True, text=True, timeout=120,
                       cwd=moment["project"], env=clocked(os.environ))
    out["wire"] = {"exit": r.returncode, "err": r.stderr[-2000:]}
    # The original console was mid-conversation at this turn: no session started there. A resume would start one,
    # and colony's session-start hooks would hand the agent its start-of-session briefing again before the prompt; so
    # the copy's session-start hooks are taken out (the prompt's own hooks, and every other, stay).
    dropped = {}
    for name in ("settings.json", "settings.local.json"):
        s = Path(moment["project"]) / ".claude" / name
        try:
            d = json.loads(s.read_text())
        except (OSError, ValueError):
            continue
        if (d.get("hooks") or {}).pop("SessionStart", None) is not None:
            dropped[str(s)] = True
            s.write_text(json.dumps(d, indent=2) + "\n")
    out["session_start_hooks_dropped"] = dropped
    try:
        got = json.loads(r.stdout.strip().splitlines()[-1])
        env = got.get("env") or {}
        env.pop("error", None) and out.setdefault("env_error", got["env"].get("error"))
        out["console_env"] = env
        out["wired"] = got.get("wired")
    except (ValueError, IndexError):
        out["wire"]["out"] = r.stdout[-2000:]
    print(json.dumps(out, indent=1))


def inside_replay(cmd):
    """Inside: the bridge to the outside proxy, then the program, its prompt on stdin, its stream passed through."""
    bridge(PROXY_PORT, f"{CTL}/proxy.sock")
    prompt = Path(f"{CTL}/prompt.txt").read_text()
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, text=True, env=clocked(os.environ))
    proc.stdin.write(prompt)
    proc.stdin.close()
    sys.exit(proc.wait())


def cmd_inside(a):
    if a.what == "probe":
        inside_probe()
    elif a.what == "prepare":
        inside_prepare()
    elif a.what == "replay":
        inside_replay(a.rest[1:] if a.rest[:1] == ["--"] else a.rest)


# ---------------------------------------------------------------- reading a turn

def render(rows):
    """A turn's rows as plain text: what the agent said, each tool call and the start of its result."""
    out = []
    for row in rows:
        if not isinstance(row, dict) or row.get("isSidechain"):
            continue
        t = row.get("type")
        if t == "user":
            content = (row.get("message") or {}).get("content")
            if isinstance(content, str):
                out.append(f"\n## Prompt ({row.get('timestamp')})\n\n{content}\n")
            for b in content if isinstance(content, list) else []:
                if isinstance(b, dict) and b.get("type") == "tool_result":
                    c = b.get("content")
                    if isinstance(c, list):
                        c = " ".join(x.get("text", "") for x in c if isinstance(x, dict))
                    out.append("    -> " + str(c)[:600].replace("\n", "\n       ") + "\n")
        elif t == "assistant":
            for b in (row.get("message") or {}).get("content") or []:
                if b.get("type") == "text" and b.get("text", "").strip():
                    out.append(f"\n**Agent ({row.get('timestamp')}):** {b['text']}\n")
                elif b.get("type") == "tool_use":
                    inp = b.get("input") or {}
                    shown = inp.get("command") or inp.get("file_path") or json.dumps(inp)[:400]
                    out.append(f"\n- {b.get('name')}: `{str(shown)[:1500]}`\n")
        elif t == "attachment":
            a = row.get("attachment") or {}
            if a.get("type") in ("hook_success", "hook_additional_context") and a.get("content"):
                out.append(f"\n[hook {a.get('hookName')}] {str(a.get('content'))[:800]}\n")
            elif a.get("type") == "instructions":
                out.append(f"\n[instructions loaded: {', '.join(f.get('path', '') for f in a.get('files') or [])}]\n")
    return "".join(out)


def cmd_show(a):
    p = Path(a.path)
    path = p / "turn.jsonl" if p.is_dir() else p
    rows = [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
    print(render(rows))


def main(argv=None):
    ap = argparse.ArgumentParser(prog="replay.py", description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("moment", help="snapshot a moment once")
    p.add_argument("--project", required=True)
    p.add_argument("--at", required=True, help="the turn's prompt time, as the conversation dates it")
    p.add_argument("--session", help="the conversation (its file or session id), if not found by the time")
    p.add_argument("--out", required=True)
    p.set_defaults(fn=cmd_moment)
    p = sub.add_parser("run", help="replay the moment's turn once, sealed, under colony at REV")
    p.add_argument("moment")
    p.add_argument("--colony", required=True, help="a colony commit, branch or tag")
    p.add_argument("--out", required=True)
    p.add_argument("--steps", type=int, default=300, help="the sandbox is ended past this many model steps")
    p.add_argument("--minutes", type=int, default=30, help="the sandbox is ended after this long")
    p.add_argument("--dry", action="store_true", help="probe and prepare, without running the program")
    p.set_defaults(fn=cmd_run)
    p = sub.add_parser("show", help="a replayed (or original) turn, readable")
    p.add_argument("path")
    p.set_defaults(fn=cmd_show)
    p = sub.add_parser("inside", help=argparse.SUPPRESS)
    p.add_argument("what", choices=["probe", "prepare", "replay"])
    p.add_argument("rest", nargs=argparse.REMAINDER)
    p.set_defaults(fn=cmd_inside)
    a = ap.parse_args(argv)
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
