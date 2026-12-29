"""What `colony cloud` runs on each cloud computer (R383): sent there beside the tested tree, never imported here.

  begin N    make an ordinary user, unpack the tree, start machine N's share in the background
  wait       up to nine minutes, then the results that are new; its last line says waiting or finished
  again K    print result block K once more

Everything there runs as root, which reads files a test has just locked: the setup and the pieces run as their own user.
Each result block is one line with its number and a checksum, small enough not to be cut."""
import base64
import json
import os
import pwd
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import zlib
from pathlib import Path

HERE = Path(__file__).resolve().parent
OUT = Path(os.environ.get("CLOUD_OUT", "/var/tmp/colony-cloud"))
JOB = HERE / "job.json"
USER = json.loads(JOB.read_text())["user"] if JOB.exists() else "tester"
WAIT = 540
BLOCK = 22000                          # a tool's output is cut there at about 30,000 characters
TAIL = 3500
PASS_TAIL = 1000                       # enough for a summary to compare by, or a digest of the tests run


def packed(records):
    return base64.b64encode(zlib.compress(json.dumps(records).encode(), 9)).decode()


def failed_tests(text):
    """The tests pytest's summary (-rfE) or unittest names as failed."""
    names = re.findall(r"^(?:FAILED|ERROR) (\S+::.+?)(?: - .*)?$", text, re.M)
    names += re.findall(r"^(?:FAIL|ERROR): (\S+ \([\w.]+\))", text, re.M)
    return sorted(set(names))


def as_user(command, cwd, env):
    """The command line that runs a shell command as the ordinary user (as we are, where we aren't root)."""
    told = [f"{k}={v}" for k, v in env.items()]
    who = ["runuser", "-u", USER, "--"] if os.geteuid() == 0 else []
    return [*who, "env", "-C", str(cwd), *told, "bash", "-c", command]


def user_env():
    """This machine's environment without the session's own variables, readable by the user."""
    env = {k: v for k, v in os.environ.items() if not re.match(r"CLAUDE|ANTHROPIC|COLONY|CLOUD_OUT|SUDO", k)}
    return env


def readable():
    """Programs and certificates that sit in root's home are the machine's own: let the user reach them."""
    os.chmod("/root", 0o711)
    for value in os.environ.values():
        for path in value.split(":"):
            path = Path(path)
            if str(path).startswith("/root/") and path.exists():
                for up in path.parents:
                    if str(up).startswith("/root/"):
                        up.chmod(up.stat().st_mode | 0o011)
                path.chmod(path.stat().st_mode | (0o055 if path.is_dir() else 0o044))


def begin(n):
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "machine").write_text(str(n))
    if os.geteuid() == 0:
        try:
            pwd.getpwnam(USER)
        except KeyError:
            subprocess.run(["useradd", "-m", "-s", "/bin/bash", USER], check=True)
        readable()
    start_work()
    print("started")


def start_work():
    with open(OUT / "work.log", "a") as log:
        p = subprocess.Popen([sys.executable, str(HERE / "there.py"), "work"], stdin=subprocess.DEVNULL, stdout=log,
                             stderr=log, start_new_session=True)
    (OUT / "pid").write_text(str(p.pid))


def alive():
    try:
        return "there.py" in Path(f"/proc/{(OUT / 'pid').read_text()}/cmdline").read_text()
    except OSError:
        return False


def shell(command, cwd, env, limit, log):
    """Run one command to its end or its limit; (exit, seconds). What it leaves running goes with it."""
    began = time.time()
    with open(log, "wb") as f:
        p = subprocess.Popen(as_user(command, cwd, env), stdin=subprocess.DEVNULL, stdout=f, stderr=f,
                             env=user_env(), start_new_session=True)
        try:
            code = p.wait(limit)
        except subprocess.TimeoutExpired:
            code = 124
            f.write(f"\nstopped at its limit of {limit:g} seconds\n".encode())
        try:
            os.killpg(p.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        p.wait()
    return code, round(time.time() - began, 1)


def record(name, code, seconds, log):
    text = Path(log).read_text(errors="replace")
    lines = [x.strip() for x in text.splitlines() if x.strip()]
    result = [x for x in lines if re.search(r"\d+ (passed|failed|error)", x)]
    r = {"name": name, "exit": code, "seconds": seconds, "last": (result or lines or [""])[-1].strip("= ")[:300],
         "tail": text[-TAIL if code else -PASS_TAIL:]}
    if code:
        r["failed"] = failed_tests(text)
    return r


def keep(r, lock=threading.Lock()):
    with lock, open(OUT / "results.jsonl", "a") as f:
        f.write(json.dumps(r) + "\n")


def kept():
    try:
        return [json.loads(x) for x in (OUT / "results.jsonl").read_text().splitlines()]
    except OSError:
        return []


def share():
    job = json.loads(JOB.read_text())
    return job, job["machines"][int((OUT / "machine").read_text()) - 1]


def work():
    job, pieces = share()
    root = os.geteuid() == 0
    if root:
        account = pwd.getpwnam(USER)
        if account.pw_uid < 1000 or account.pw_dir in ("/", "/root"):
            sys.exit("The tests need an ordinary user.")
        home = Path(account.pw_dir)
    else:
        home = OUT / "home"
    tree = home / "tree"
    env = {"HOME": home, "USER": USER, "LOGNAME": USER}
    if not (OUT / "ready").exists():
        shutil.rmtree(tree, ignore_errors=True)
        tree.mkdir(parents=True)
        if (HERE / "shallow").exists():
            shutil.copy(HERE / "tree.pack", home)
            shutil.copy(HERE / "shallow", home)
            # A clone of a shallow repository drops unreferenced commits, even with --shared.
            checkout = ("git index-pack --stdin < ../tree.pack && cp ../shallow .git/shallow && "
                        "sed '1d;s|.*|create refs/tags/cloud-& &|' .git/shallow | git update-ref --stdin && "
                        "git reset --hard -q $(head -1 .git/shallow)")
        else:
            subprocess.run(["tar", "-xzf", str(HERE / "tree.tar.gz"), "-C", str(tree)], check=True)
            checkout = ("git add -A -f && git -c user.name=tests -c user.email=tests@users.noreply.github.com "
                        "commit -q -m tree")
        shutil.copy(HERE / "setup.sh", home / "setup.sh")
        if root:
            subprocess.run(["chown", "-R", f"{USER}:", str(home)], check=True)
        code, seconds = shell(f"git init -q -b main && {checkout} && bash ../setup.sh",
                              tree, env, job["limit"], OUT / "setup.log")
        mem = re.search(r"MemTotal:\s+(\d+)", Path("/proc/meminfo").read_text())
        keep({**record("", code, seconds, OUT / "setup.log"), "cores": os.cpu_count(),
              "memory_gb": round(int(mem.group(1)) / 2**20)})
        if code:
            (OUT / "finished").touch()
            return
        (OUT / "ready").touch()
    done = {r["name"] for r in kept()}
    left = [(i, p) for i, p in enumerate(pieces) if p[0] not in done]
    lock = threading.Lock()

    def lane():
        while True:
            with lock:
                if not left:
                    return
                i, (name, command) = left.pop(0)
            tmp = Path(f"/tmp/p{i}") if root else OUT / f"p{i}"
            shutil.rmtree(tmp, ignore_errors=True)
            tmp.mkdir()
            if root:
                shutil.chown(tmp, USER, USER)
            log = OUT / f"piece-{i}.log"
            code, seconds = shell(command, tree, {**env, "TMPDIR": tmp}, job["limit"], log)
            keep(record(name, code, seconds, log))
            shutil.rmtree(tmp, ignore_errors=True)

    lanes = [threading.Thread(target=lane) for _ in range(job["at_once"])]
    for t in lanes:
        t.start()
    for t in lanes:
        t.join()
    (OUT / "finished").touch()


def say(k, block):
    print(f"@@ {k} {zlib.crc32(block.encode())} {len(block)} {block}")


def wait(seconds=WAIT):
    end = time.time() + seconds
    while not (OUT / "finished").exists() and time.time() < end:
        if not alive() and not (OUT / "finished").exists():
            start_work()                             # the machine was put away and brought back: go on where it stopped
        time.sleep(min(1, seconds))
    over, have = (OUT / "finished").exists(), kept()
    blocks = sorted(OUT.glob("block-*"), key=lambda p: int(p.name[6:]))
    sent = sum(int(p.read_text().split(" ", 1)[0]) for p in blocks)
    take = have[sent:]
    while len(take) > 1 and len(packed(take)) > BLOCK:
        take = take[:-(len(take) // 4 or 1)]
    k = len(blocks)
    if take:
        k += 1
        block = packed(take)
        (OUT / f"block-{k}").write_text(f"{len(take)} {block}")
        say(k, block)
    sent += len(take)
    if over and sent == len(have):
        print(f"finished blocks={k}")
    else:
        print(f"waiting: {sum(1 for r in have if r['name'])} of {len(share()[1])} pieces done")


if __name__ == "__main__":
    what = sys.argv[1]
    if what == "begin":
        begin(int(sys.argv[2]))
    elif what == "work":
        work()
    elif what == "wait":
        wait(*map(float, sys.argv[2:]))
    elif what == "again":
        for k in sys.argv[2:]:
            say(int(k), (OUT / f"block-{k}").read_text().split(" ", 1)[1])
