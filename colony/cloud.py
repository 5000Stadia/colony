"""Heavy test runs on the provider's cloud computers (R383): `colony cloud run` sends one clean copy of a commit, spreads a
list of test pieces over several computers and ends when every result is in a local folder.

PROVIDER: only Claude Code has these computers, and only its interactive program starts one or reads one back, so both go
through a terminal of our own (tmux). The reading back is `claude --teleport`: it loads the whole conversation into this
machine's records without a model turn, and the results are taken from there. An agent on any program can call this."""
import base64
import binascii
import getpass
import io
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tarfile
import tempfile
import time
import zlib
from pathlib import Path

MOST = 100 << 20                       # what Claude Code sends without a git host
EVERY = 300                            # seconds between two readings
QUIET = 14 * 60                        # a wait there prints within ten minutes: longer without a word is a machine gone quiet
BLINK = 1                              # seconds between two looks at a screen
NUDGES = 3                             # in a row, without a word in between
WAIT = "python3 there.py wait"
KEEP_ON = (f"Then run this exact foreground command with timeout 600000 ms, and repeat it until its last line begins with "
           f"finished: {WAIT}   (say nothing between repeats; never end your turn while its last line begins with waiting, "
           f"because the machine pauses when you go quiet; the long @@ lines are packed results for another program, not "
           f"for you.) When it says finished, answer with one word: done.")
README = ("A prepared test run, sent by `colony cloud`. tree.tar.gz or tree.pack holds the tested tree. "
          "job.json lists the test commands. "
          "there.py runs them and packs the results for the computer that sent this.\n")


class Stop(Exception):
    """Said to the caller in one sentence; nothing is left running here."""


# ---- what is sent ----

def suspicious(name, data):
    """What in a file looks like a key, or None. A made-up password in a test isn't one; a key's own form is."""
    from . import board, replay
    base = name.rsplit("/", 1)[-1]
    if (replay.KEY_FILES.search(base) and not replay.KEY_FILES_KEPT.search(base)) \
            or replay.KEY_DIRS & set(name.split("/")[:-1]):
        return "its name is a key file's"
    for m in replay.KEY_VALUES.finditer(data):
        if b"password" not in (m.group("name") or b""):
            return "it holds what looks like a key"
    return "it holds what looks like a key" if re.search(board._KEYS.pattern.encode(), data) else None


def read_pieces(path):
    pieces, seen = [], set()
    for n, line in enumerate(Path(path).read_text().splitlines(), 1):
        if not line.strip() or line.startswith("#"):
            continue
        parts = line.split("\t", 2)
        try:
            name, expected, command = parts[0].strip(), float(parts[1] or 0), parts[2].strip()
        except (IndexError, ValueError):
            raise Stop(f"{path} line {n} isn't NAME, expected seconds (or nothing), command, with tabs between.")
        if not name or not command or name in seen:
            raise Stop(f"{path} line {n}: a piece needs a name of its own and a command.")
        seen.add(name)
        pieces.append((name, expected, command))
    if not pieces:
        raise Stop(f"{path} lists no pieces.")
    return pieces


def split(pieces, machines):
    """Longest first, each to the machine with the least to do. A piece with no expected time counts as a middling one."""
    known = sorted(p[1] for p in pieces if p[1])
    usual = known[len(known) // 2] if known else 60
    shares = [[0, []] for _ in range(min(machines, len(pieces)))]
    for name, expected, command in sorted(pieces, key=lambda p: -(p[1] or usual)):
        least = min(shares, key=lambda s: s[0])
        least[0] += expected or usual
        least[1].append([name, command])
    return [s[1] for s in shares]


def git(tree, *args, data=None):
    p = subprocess.run(["git", "--no-replace-objects", "-C", str(tree), *args], input=data, capture_output=True)
    if p.returncode:
        raise Stop(f"git {args[0]} failed in {tree}: {p.stderr.decode().strip()[:300]}")
    return p.stdout


def history(a, revisions, found):
    """Collect exactly these commits, trees and blobs. Check every path and read each distinct blob once."""
    objects, names, blobs = set(), set(), {}
    for rev in revisions:
        if why := suspicious("", git(a.tree, "cat-file", "commit", rev)):
            found.append((f"commit {rev}", why))
        objects.add(rev.encode())
        objects.add(git(a.tree, "rev-parse", rev + "^{tree}").strip())
        for entry in git(a.tree, "ls-tree", "-rtz", "--full-tree", rev).split(b"\0")[:-1]:
            meta, path = entry.split(b"\t", 1)
            _, kind, oid = meta.split()
            if kind == b"commit":                    # a submodule belongs to another repository
                continue
            objects.add(oid)
            name = os.fsdecode(path)
            if kind == b"blob" and name not in a.allow:
                if name not in names and (why := suspicious(name, b"")):
                    found.append((name, why))
                names.add(name)
                blobs.setdefault(oid, name)
    ids = list(blobs)
    for i in range(0, len(ids), 64):
        batch = ids[i:i + 64]
        data = io.BytesIO(git(a.tree, "cat-file", "--batch", data=b"\n".join(batch) + b"\n"))
        for oid in batch:
            actual, kind, size = data.readline().split()
            if actual != oid or kind != b"blob":
                raise Stop(f"Couldn't check {blobs[oid]}. Nothing was sent.")
            if why := suspicious("", data.read(int(size))):
                found.append((blobs[oid], why))
            data.read(1)                             # newline after the blob
    return objects


def prepare(a, out):
    """OUT/sent: a new repository of one commit, holding the tree as an archive, the pieces and the runner."""
    user = a.user or getpass.getuser()
    if user == "root" and not a.user:
        user = "tester"
    if user == "root" or user.isdigit() or user.startswith("-"):
        raise Stop("Choose an ordinary user name with --user. Nothing was sent.")
    if a.history and a.leave:
        raise Stop("--history needs whole trees to preserve commit hashes, so it cannot be combined with --leave.")
    revisions = list(dict.fromkeys(git(a.tree, "rev-parse", "--verify", "--end-of-options", f"{r}^{{commit}}").decode().strip()
                                   for r in [a.commit or "HEAD", *a.history]))
    rev = revisions[0]
    pieces, setup = read_pieces(a.pieces), Path(a.setup).read_text()
    found = [(n, w) for n, text in ((a.setup, setup), (a.pieces, Path(a.pieces).read_text()))
             if (w := suspicious("", text.encode()))]
    if a.history:
        objects = history(a, revisions, found)
    else:
        for path in a.leave:
            git(a.tree, "cat-file", "-e", f"{rev}:{path.rstrip('/')}")
        data = git(a.tree, "archive", "--format=tar", rev, "--", ".", *[f":(exclude){p}" for p in a.leave])
        with tarfile.open(fileobj=io.BytesIO(data)) as tar:
            for m in tar:
                why = m.name not in a.allow and suspicious(m.name, tar.extractfile(m).read() if m.isreg() else b"")
                if why:
                    found.append((m.name, why))
    if found:
        problems = list(dict.fromkeys(found))
        raise Stop("Nothing was sent. " + "; ".join(f"{n}: {w}" for n, w in problems[:20])
                   + ". Omit the affected files or commits, or name a made-up key's file with --allow.")
    if a.history:
        packed = git(a.tree, "pack-objects", "--stdout", "--threads=1", data=b"\n".join(sorted(objects)) + b"\n")
    else:
        packed = subprocess.run(["gzip", "-6"], input=data, capture_output=True, check=True).stdout
    if len(packed) > MOST:
        raise Stop(f"Nothing was sent: packed, the tree is {len(packed) >> 20} MB, over the 100 MB that can go up. "
                   "Send fewer commits or leave out files the tests don't need.")
    sent = out / "sent"
    sent.mkdir(parents=True)
    if a.history:
        (sent / "shallow").write_text("\n".join(revisions) + "\n")
    (sent / ("tree.pack" if a.history else "tree.tar.gz")).write_bytes(packed)
    (sent / "README.md").write_text(README)
    shutil.copy(a.setup, sent / "setup.sh")
    shutil.copy(Path(__file__).with_name("cloud_there.py"), sent / "there.py")
    shares = split(pieces, a.machines)
    (sent / "job.json").write_text(json.dumps({"machines": shares, "at_once": a.at_once, "limit": a.limit, "user": user}))
    git(sent, "init", "-q", "-b", "main")
    git(sent, "add", "-A", "-f")
    git(sent, "-c", "user.name=colony cloud", "-c", "user.email=colony@users.noreply.github.com", "-c",
        "commit.gpgsign=false", "commit", "-q", "-m", "A prepared test run")
    return {"commit": rev, "label": a.label, "began": time.time(), "left_out": a.leave, "mb": round(len(packed) / 2**20, 1),
            "machines": [{"pieces": [p[0] for p in s], "blocks": {}} for s in shares]}


# ---- Claude Code's own screens ----

def clean_env():
    return {k: v for k, v in os.environ.items() if not re.match(r"COLONY|CLAUDE|TMUX", k)}


class Screen:
    """One run of the interactive program, on a tmux server of its own that goes when this ends."""
    def __init__(self, cwd, *args):
        # The program scrolls a long conversation inside its own window, so the window is as tall as a whole run's.
        self.home = tempfile.mkdtemp(prefix="colony-cloud-", dir="/tmp")     # short: a socket's path has a limit
        line = "exec " + shlex.join(["claude", *args])
        subprocess.run(["tmux", "-S", f"{self.home}/s", "-f", "/dev/null", "start-server", ";", "set-option", "-g",
                        "history-limit", "200000", ";", "set-option", "-g", "remain-on-exit", "on", ";", "new-session", "-d",
                        "-x", "400", "-y", "2000", "-c", str(cwd), line], env=clean_env(), check=True, capture_output=True)

    def tmux(self, *args):
        return subprocess.run(["tmux", "-S", f"{self.home}/s", *args], capture_output=True, text=True, env=clean_env()).stdout

    def text(self, all_of_it=False):
        return self.tmux("capture-pane", "-p", "-J", *(["-S", "-"] if all_of_it else []))

    def dead(self):
        return self.tmux("display-message", "-p", "#{pane_dead}").strip() != "0"

    def key(self, *keys):
        self.tmux("send-keys", *keys)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.tmux("kill-server")
        shutil.rmtree(self.home, ignore_errors=True)

    def until(self, *signs, seconds):
        """The screen's text once it shows one of these signs, or once the program has ended."""
        end = time.time() + seconds
        while time.time() < end:
            text = self.text()
            if any(re.search(s, text) for s in signs):
                return text
            if self.dead():
                return self.text(True)                     # tmux's own note of the end pushes the first line off the screen
            time.sleep(BLINK)
        return self.text()


def start(out, state, n):
    """Machine n's session, begun. Its two questions, the folder's and the upload's, are answered for this copy alone."""
    prompt = ("This repository is a prepared test run. Change nothing, commit nothing, push nothing, and don't look into "
              f"failures. First run: python3 there.py begin {n}   {KEEP_ON}")
    with Screen(out / "sent", "--model", "haiku", "--effort", "low", "--cloud", prompt) as s:
        link, answered = r"claude --teleport (session_\w+)", 0
        while True:
            text = s.until(link, r"❯ No,", seconds=180)
            if m := re.search(link, text):
                break
            asked = re.search(r"Trust this folder\?|Upload this repository", text)
            if not asked or "❯ No," not in text or answered > 5:
                raise Stop(f"Claude Code didn't start cloud computer {n}. Its screen says: {last_words(text)}")
            answered += 1
            s.key("Down")
            if "❯ Yes," in s.until(r"❯ Yes,", seconds=10):
                s.key("Enter")
                gone = time.time() + 20
                while asked.group() in s.text() and time.time() < gone:
                    time.sleep(BLINK)
        state["machines"][n - 1].update(id=m.group(1), link=f"https://claude.ai/code/{m.group(1)}", changed=time.time(),
                                        seen=0, nudged=0)


def last_words(text):
    lines = [x.strip(" │─") for x in text.splitlines()]
    return " / ".join([x for x in lines if x and not x.startswith("Pane is dead")][-6:])[-500:] or "nothing"


def conversation(out, session):
    """The session's whole conversation as the program shows it, with no model turn; None when it didn't load."""
    with Screen(out / "sent", "--teleport", session) as s:
        if "Session resumed" not in s.until("Session resumed", "❯ No,", seconds=150):
            return None, last_words(s.text())
        s.key("C-o")
        if "Showing detailed transcript" not in s.until("Showing detailed transcript", seconds=30):
            return None, last_words(s.text())               # folded, it would hide what the commands printed
        # It shows only the newest messages until asked: about two hours in, the oldest answers were gone from the count,
        # a machine hard at work looked silent, and the word sent to wake it broke off its wait (Jan 1, two runs).
        s.key("C-e")
        s.until(r"ctrl\+e to (?:collapse|hide)", seconds=10)
        before, end = None, time.time() + 30
        while (text := s.text(True)) != before and time.time() < end:
            before = text
            time.sleep(BLINK)
        return text, ""


def blocks(text):
    """{number: records} of the result blocks a screen shows whole, their wrapped lines joined again."""
    found, lines = {}, text.splitlines()
    for i, line in enumerate(lines):
        m = re.search(r"@@ (\d+) (\d+) (\d+)(?: +(\S+))?\s*$", line)       # the screen may put all of the data on the next lines
        if not m:
            continue
        k, crc, size, data = int(m[1]), int(m[2]), int(m[3]), m[4] or ""
        for more in lines[i + 1:]:
            if len(data) >= size or not re.fullmatch(r"\s*[\w+/=]+\s*", more, re.A):
                break
            data += more.strip()
        if len(data) == size and zlib.crc32(data.encode()) == crc:
            try:
                found[k] = json.loads(zlib.decompress(base64.b64decode(data)))
            except (binascii.Error, zlib.error, ValueError):
                pass
    return found


def unread(m):
    return [str(k) for k in range(1, m.get("total", 0) + 1) if str(k) not in m["blocks"]]


def take(m, text, now):
    """Count the runner's waits and new blocks until it finishes. Reprinting a block never buys another wait."""
    had = len(m["blocks"])
    m["blocks"].update({str(k): v for k, v in blocks(text).items()})
    m["turns"] = max(m.get("turns", 0), len(re.findall(r"^\s*● ", text, re.M)))
    if "total" not in m:
        waits = len(re.findall(r"waiting: \d+ of \d+ pieces", text))
        if over := re.findall(r"finished blocks=(\d+)", text):
            m.update(total=int(over[-1]), changed=now, nudged=0)
        elif waits > m["seen"] or len(m["blocks"]) > had:
            m.update(seen=max(waits, m["seen"]), changed=now, nudged=0)
    limits = list(re.finditer(r"You've hit your .*", text))
    if len(limits) > m.get("limits", 0):
        m["limits"] = len(limits)
        if not re.search(r"waiting: \d+ of|finished blocks=", text[limits[-1].start():]):
            m["stopped"] = limits[-1].group().strip()[:150]     # no word moves it until that lifts
    lost = unread(m)
    m["done"] = "total" in m and not lost
    delay = EVERY - 5 if lost else QUIET
    if m["done"] or m.get("stopped") or now - m["changed"] < delay + m["nudged"] * EVERY:
        return None
    m["nudged"] += 1
    if lost:
        return f"Run this and answer with one word, done: python3 there.py again {' '.join(lost)}"
    return f"The test run isn't finished. {KEEP_ON}"


def nudge(out, m, text):
    try:
        subprocess.run(["claude", "-p", text, "--cloud", m["id"]], cwd=out / "sent", env=clean_env(),
                       stdin=subprocess.DEVNULL, capture_output=True, timeout=180)
    except subprocess.TimeoutExpired:
        pass                                               # unheard, it is said again a while later


def records(state):
    return [r for m in state["machines"] for k in sorted(m["blocks"], key=int) for r in m["blocks"][k]]


def save(out, state):
    """run.json, what a later `read` goes on from, and results.json and the failed pieces' logs, what the caller wants."""
    def put(name, value):
        (out / f"{name}.part").write_text(json.dumps(value, indent=1))
        (out / f"{name}.part").replace(out / name)
    put("run.json", state)
    have = {r["name"]: r for r in records(state) if r["name"]}
    wanted = [p for m in state["machines"] for p in m["pieces"]]
    missing = [p for p in wanted if p not in have]
    machines = []
    for m in state["machines"]:
        setup = next((r for k in m["blocks"] for r in m["blocks"][k] if not r["name"]), {})
        spent = [have[p]["seconds"] for p in m["pieces"] if p in have]
        machines.append({"session": m.get("id"), "link": m.get("link"), "done": m.get("done", False), "turns": m.get("turns", 0),
                         "setup_exit": setup.get("exit"), "setup_seconds": setup.get("seconds"), "cores": setup.get("cores"),
                         "memory_gb": setup.get("memory_gb"), "pieces": len(m["pieces"]), "piece_seconds": round(sum(spent))})
        if setup.get("tail"):
            (out / f"setup-{len(machines)}.log").write_text(setup["tail"])
    for r in have.values():
        if r.get("tail"):
            where = out / ("logs" if r["exit"] else "passed")
            where.mkdir(exist_ok=True)
            (where / (re.sub(r"[^\w.-]", "_", r["name"]) + ".log")).write_text(r["tail"])
    complete = not missing and all(m["done"] for m in machines)
    result = {"complete": complete, "commit": state["commit"], "label": state["label"], "missing": missing,
              "minutes": round((state.get("ended", time.time()) - state["began"]) / 60, 1), "machines": machines,
              "pieces": {p: {k: v for k, v in have[p].items() if k not in ("name", "tail")} for p in wanted if p in have}}
    put("results.json", result)
    return result


def follow(out, state):
    """Read every machine until each has said it all or been given up: silent, or damaged, however often it is asked."""
    given_up = []
    rest = EVERY / 5                              # the first readings come sooner: a small run is over by then
    while True:
        for n, m in enumerate(state["machines"], 1):
            if m.get("done") or m in given_up or not m.get("id"):
                continue
            text, why = conversation(out, m["id"])
            now, finished = time.time(), "total" in m
            word = take(m, text, now) if text is not None else None
            if not finished and "total" in m:
                print(f"cloud computer {n} finished, {len(m['blocks'])} of {m['total']} blocks read.", flush=True)
            if not m.get("done") and (m.get("stopped") or m["nudged"] > NUDGES or now - m["changed"] >= 30 * 60):
                have = {r["name"] for block in m["blocks"].values() for r in block}
                left = [p for p in m["pieces"] if p not in have]
                missing = ", ".join(left[:5]) or "the final report"
                if len(left) > 5:
                    missing += f" and {len(left) - 5} more pieces"
                if m.get("stopped"):
                    why = f"Claude's limit stopped it ({m['stopped']})"
                elif lost := unread(m):
                    why = "block " + ", ".join(lost) + " still unread after retries"
                print(f"cloud computer {n} is missing {missing}: {why or 'it went silent'}.", flush=True)
                given_up.append(m)                         # the others still have results to bring
            elif word:
                nudge(out, m, word)
            save(out, state)
        if all(m.get("done") or m in given_up or not m.get("id") for m in state["machines"]):
            state["ended"] = time.time()
            return save(out, state)
        time.sleep(rest)
        rest = min(EVERY, rest * 2)


def report(out, r):
    bad = {n: p for n, p in r["pieces"].items() if p["exit"]}
    print(f"{r['commit'][:9]} on {len(r['machines'])} cloud computers, {r['minutes']:g} minutes: "
          f"{len(r['pieces']) - len(bad)} pieces passed, {len(bad)} failed, {len(r['missing'])} without a result.")
    for n, m in enumerate(r["machines"], 1):
        print(f"  {n}: {m['pieces']} pieces, setup {m['setup_seconds']} s, {m['turns']} model turns  {m['link']}")
        if m["setup_exit"]:
            print(f"     its setup failed: {out}/setup-{n}.log")
    for n, p in list(bad.items())[:12]:
        print(f"FAIL {n}: {p['last'][:120]}")
    if len(bad) > 12:
        print(f"and {len(bad) - 12} more failed pieces")
    if r["missing"]:
        print("NOT COMPLETE, no result for: " + ", ".join(r["missing"][:12]) + (" …" if len(r["missing"]) > 12 else ""))
        print(f"Before sending those again: colony cloud read {out} goes on with the computers that stopped, where they stopped.")
    print(f"Everything: {out}/results.json, failed pieces' logs in {out}/logs, the end of each passing one's in {out}/passed. The sessions stay on claude.ai until deleted there.")
    return 3 if not r["complete"] else 1 if bad else 0


def main(a):
    """0: every piece passed. 1: some failed. 2: not started, or stopped. 3: some results are missing."""
    out = Path(a.out).resolve()
    for sig in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, lambda *_: sys.exit(2))       # so our own terminal goes with us
    state = None
    try:
        for program in ("claude", "tmux"):
            if not shutil.which(program):
                raise Stop(f"This needs {program}, which isn't on this computer.")
        if a.what == "run":
            if out.exists() and any(out.iterdir()):
                raise Stop(f"{out} isn't empty; a run needs a folder of its own (colony cloud read DIR goes on with one).")
            state = prepare(a, out)
            save(out, state)
            for n in range(1, len(state["machines"]) + 1):
                start(out, state, n)
                save(out, state)
                print(f"cloud computer {n} started: {state['machines'][n - 1]['link']}", flush=True)
        else:
            if not (out / "run.json").exists():
                raise Stop(f"{out} holds no cloud run.")
            state = json.loads((out / "run.json").read_text())
            for m in state["machines"]:
                if m.get("id") and not m.get("done"):
                    if m.pop("stopped", None):
                        m.update(nudged=0, changed=time.time() - QUIET)     # its limit may have lifted: spoken to at once
                    else:
                        m.update(nudged=0, changed=time.time(), seen=0)
        return report(out, follow(out, state))
    except (Stop, OSError, subprocess.SubprocessError) as e:
        print(e)
    except KeyboardInterrupt:
        print("Interrupted.")
    if state and state["machines"][0].get("id"):
        print(f"What was started in the cloud goes on by itself; colony cloud read {out} fetches its results."
              + ("" if state["machines"][-1].get("id") else " Not every computer was started."))
    return 2
