"""The relay (R174): colony's own small server between Tailscale Serve and each app a project serves, so the person
sees colony's bar over an app while it is being built, with no project changing a line of its own.

For each address `colony serve` gave a project (https port H, the app at local port P), the relay listens on loopback at
H + OFFSET and passes every connection to P. To one visitor alone, this machine's owner by the login Tailscale names
each visitor with (Tailscale strips one a visitor sends; a public or tagged visitor has none), it adds one line to the
pages it passes on: `<script src="/__colony/bar.js">`, which the relay fetches from the board, as it does the bar's
sound (`/__colony/voice`). Everything else goes through as the bytes it was: other visitors, files, an app's live
connections (a dev server's reload socket).

It is a process of its own, apart from the board, so a board restart never takes an app down; the board starts it when
it doesn't answer and restarts it only when this file changes (`ensure`). While it isn't running, Tailscale points
straight at the apps (serving.restore), so a relay down is an app still reached.

The prior art (roadmap/R174.md): injecting proxies ask the app for an uncompressed page and leave one that comes
compressed anyway alone, touch only a 200 text/html answer to a page load, keep the page streaming, mark it private to
the visitor, and let the script past a page's content policy.
"""
import asyncio
import collections
import hashlib
import json
import os
import re
import secrets
import shlex
import signal
import subprocess
import sys
import time
import urllib.parse
from pathlib import Path

OFFSET = 10000               # the relay's port for https port H is H + OFFSET, on loopback
LOOK = 5                     # seconds between looks at what is served
SNIFF = 64 * 1024            # how much of a page is held at most to find where the script goes
OWN = {"/__colony/voice": "/voice", "/__colony/read-aloud/took": "/read-aloud/took", "/__colony/read-aloud/pace": "/read-aloud/pace"}
TAG = '<script src="/__colony/bar.js" defer nonce="{nonce}"></script>'

Route = collections.namedtuple("Route", "app query")


# --- HTTP heads, as bytes in and out (latin-1 carries any byte through unchanged)

def split_head(raw):
    lines = raw.decode("latin-1").split("\r\n")
    headers = []
    for line in lines[1:]:
        if line:
            name, _, value = line.partition(":")
            headers.append([name.strip(), value.strip()])
    return lines[0], headers


def get(headers, name):
    return next((v for k, v in headers if k.lower() == name.lower()), None)


def drop(headers, *names):
    low = {n.lower() for n in names}
    return [h for h in headers if h[0].lower() not in low]


def join(first, headers):
    return (first + "\r\n" + "".join(f"{k}: {v}\r\n" for k, v in headers) + "\r\n").encode("latin-1")


def widen(policy, nonce, board):
    """A page's Content-Security-Policy with room for the bar and nothing else changed: its script (by the script's own
    nonce where the policy goes by nonces, else as the page's own origin), its fetches and sound from that origin, and
    the board's box as a frame. A directive that only falls back to another is given one of its own, so widening it
    widens nothing else."""
    dirs = [d.strip() for d in policy.split(";") if d.strip()]
    named = {d.split()[0].lower(): i for i, d in enumerate(dirs)}

    def add(name, source, fallback):
        if name not in named:
            base = next((named[f] for f in fallback if f in named), None)
            if base is None:
                return                                   # nothing restricts it
            dirs.append(" ".join([name] + dirs[base].split()[1:]))
            named[name] = len(dirs) - 1
        words = [w for w in dirs[named[name]].split() if w.lower() != "'none'"]
        if source not in words:
            words.append(source)
        dirs[named[name]] = " ".join(words)
    scripts = next((n for n in ("script-src-elem", "script-src") if n in named), "script-src")
    rule = dirs[named[scripts]] if scripts in named else dirs[named["default-src"]] if "default-src" in named else ""
    nonced = any(w.startswith("'nonce-") or w == "'strict-dynamic'" for w in rule.split())
    add(scripts, f"'nonce-{nonce}'" if nonced else "'self'", ("default-src",))
    add("connect-src", "'self'", ("default-src",))
    add("media-src", "'self'", ("default-src",))
    add("frame-src", board, ("child-src", "default-src"))
    return "; ".join(dirs)


HEAD, BODY = re.compile(rb"<head\b[^>]*>", re.I), re.compile(rb"<body\b", re.I)
HTML, DOCTYPE = re.compile(rb"<html\b[^>]*>", re.I), re.compile(rb"<!doctype[^>]*>", re.I)


def place(buf, tag, done):
    """The start of a page with the script in it: after <head>, else before <body>, else (once no more of the page can
    show either) after <html>, after the doctype, or first. None while more of the page is needed to tell."""
    m = HEAD.search(buf)
    if m:
        return buf[:m.end()] + tag + buf[m.end():]
    m = BODY.search(buf)
    if m:
        return buf[:m.start()] + tag + buf[m.start():]
    if not done:
        return None
    for rx in (HTML, DOCTYPE):
        m = rx.search(buf)
        if m:
            return buf[:m.end()] + tag + buf[m.end():]
    return tag + buf


async def body(reader, headers):
    """A response's body as it arrives, unwrapped from chunks where it came in them."""
    if "chunked" in (get(headers, "Transfer-Encoding") or "").lower():
        while True:
            line = await reader.readline()
            if not line:
                return
            size = int(line.split(b";")[0].strip() or b"0", 16)
            if not size:
                while (await reader.readline()) not in (b"\r\n", b"\n", b""):
                    pass                                 # trailers
                return
            yield await reader.readexactly(size)
            await reader.readline()
    elif get(headers, "Content-Length") is not None:
        left = int(get(headers, "Content-Length"))
        while left > 0:
            chunk = await reader.read(min(left, 65536))
            if not chunk:
                return
            left -= len(chunk)
            yield chunk
    else:
        while chunk := await reader.read(65536):
            yield chunk


async def pipe(reader, writer):
    try:
        while chunk := await reader.read(65536):
            writer.write(chunk)
            await writer.drain()
    except (ConnectionError, asyncio.IncompleteReadError):
        pass


def close(*writers):
    for w in writers:
        try:
            w.close()
        except Exception:
            pass


class Relay:
    def __init__(self, person, board_port, board_origin):
        self.person, self.board_port, self.board_origin = person, board_port, board_origin

    async def handle(self, reader, writer, route):
        app_w = None
        try:
            try:
                raw = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 60)
            except (asyncio.TimeoutError, asyncio.IncompleteReadError, asyncio.LimitOverrunError, ConnectionError):
                return
            first, headers = split_head(raw[:-4])
            method, target = (first.split(" ") + ["", ""])[:2]
            person = bool(self.person) and (get(headers, "Tailscale-User-Login") or "").lower() == self.person.lower()
            path = urllib.parse.urlsplit(target).path
            if path.startswith("/__colony/"):
                return await self.own(writer, target, path, person, route)
            upgrade = bool(get(headers, "Upgrade")) and "upgrade" in (get(headers, "Connection") or "").lower()
            dest = get(headers, "Sec-Fetch-Dest")          # what the browser says a request is for, where it says
            # a page load is the browser's own (document), or one the app's service worker passed on with
            # fetch(event.request): that arrives with no destination, still marked a navigation, which a page's own
            # fetch can't be (an app with a worker showed the bar on its first page and never again, Nov 23, 2026)
            passed = dest == "empty" and get(headers, "Sec-Fetch-Mode") == "navigate"
            page = (person and method == "GET" and not upgrade and not get(headers, "HX-Request")
                    and (dest == "document" or passed if dest else "text/html" in (get(headers, "Accept") or "")))
            if not upgrade:                              # one request a connection: a second page load is never hidden
                headers = drop(headers, "Connection", "Keep-Alive", "Proxy-Connection") + [["Connection", "close"]]
            if page:
                headers = drop(headers, "Accept-Encoding") + [["Accept-Encoding", "identity"]]
            try:
                app_r, app_w = await asyncio.open_connection("127.0.0.1", route.app)
            except OSError:
                return await self.plain(writer, 502, "The app isn't answering.")
            app_w.write(join(first, headers))
            await app_w.drain()
            up = asyncio.ensure_future(pipe(reader, app_w))   # a request's body, and an upgraded socket's traffic
            try:
                await (self.answer(app_r, writer) if page else pipe(app_r, writer))
            finally:
                up.cancel()
        finally:
            close(writer, *([app_w] if app_w else []))

    async def answer(self, app_r, writer):
        """The app's answer to a page load of the person's, the bar's script in it where it is a page."""
        while True:
            raw = await app_r.readuntil(b"\r\n\r\n")
            first, headers = split_head(raw[:-4])
            code = (first.split(" ") + [""])[1]
            if not (code.startswith("1") and code != "101"):
                break
            writer.write(raw)                            # 100 Continue and the like, passed on
        encoded = (get(headers, "Content-Encoding") or "identity").lower() != "identity"
        if code != "200" or "text/html" not in (get(headers, "Content-Type") or "").lower() or encoded:
            writer.write(raw)
            return await pipe(app_r, writer)
        nonce = secrets.token_urlsafe(12)
        tag = TAG.format(nonce=nonce).encode()
        out = drop(headers, "Content-Length", "Transfer-Encoding", "Connection", "Keep-Alive")
        out = [[k, widen(v, nonce, self.board_origin)] if k.lower() == "content-security-policy" else [k, v] for k, v in out]
        cache = get(out, "Cache-Control")
        if cache is None:
            out.append(["Cache-Control", "private"])
        elif "public" in cache.lower():
            out = [[k, re.sub("public", "private", v, flags=re.I)] if k.lower() == "cache-control" else [k, v] for k, v in out]
        elif not re.search("private|no-store", cache, re.I):
            out = [[k, v + ", private"] if k.lower() == "cache-control" else [k, v] for k, v in out]
        vary = get(out, "Vary")
        out = drop(out, "Vary") + [["Vary", (vary + ", " if vary else "") + "Tailscale-User-Login"]] + [["Connection", "close"]]
        writer.write(join(first, out))
        held, placed = b"", False
        async for chunk in body(app_r, headers):
            if placed:
                writer.write(chunk)
            else:
                held += chunk
                done = place(held, tag, len(held) >= SNIFF)
                if done is not None:
                    writer.write(done)
                    placed = True
            await writer.drain()
        if not placed:
            writer.write(place(held, tag, True))
        await writer.drain()

    async def own(self, writer, target, path, person, route):
        """The bar's own files, from the board, for the person alone."""
        query = urllib.parse.urlsplit(target).query
        if not person or (path != "/__colony/bar.js" and path not in OWN):
            return await self.plain(writer, 404, "Not found")
        to = f"/read-aloud.js?{route.query}&relay=1" if path == "/__colony/bar.js" else OWN[path] + (f"?{query}" if query else "")
        try:
            br, bw = await asyncio.open_connection("127.0.0.1", self.board_port)
        except OSError:
            return await self.plain(writer, 502, "The board isn't answering.")
        bw.write(f"GET {to} HTTP/1.1\r\nHost: 127.0.0.1:{self.board_port}\r\nConnection: close\r\n\r\n".encode())
        await bw.drain()
        await pipe(br, writer)
        close(bw)

    async def plain(self, writer, code, words):
        data = words.encode()
        writer.write(f"HTTP/1.1 {code} {'Not Found' if code == 404 else 'Bad Gateway'}\r\nContent-Type: text/plain; "
                     f"charset=utf-8\r\nContent-Length: {len(data)}\r\nConnection: close\r\n\r\n".encode() + data)
        await writer.drain()


# --- the process

def code_hash():
    return hashlib.sha256(Path(__file__).read_bytes()).hexdigest()[:16]


# The code this process runs, read once as it loads. A running relay says this of itself, never the file's hash as it
# is now: one that read the file afresh each time went on saying it ran the newest code, and was never started again.
LOADED = code_hash()


def routes():
    """{the relay's port: Route(the app's port, its project's query)} for every address colony serves."""
    from . import board, serving
    out = {}
    for key, rows in serving.records().items():
        for r in rows:
            out[r["https"] + OFFSET] = Route(r["port"], board.project_query(Path(key)))
    return out


def _status():
    from . import board
    return board.home() / "relay.json"


def board_port():
    from . import board
    try:
        args = json.loads((board.home() / "server.json").read_text())
        return int(args[args.index("--port") + 1])
    except (OSError, ValueError, IndexError):
        return 8790


async def run():
    from . import tailscale
    relay, servers, asked = Relay("", board_port(), ""), {}, 0
    while True:
        if time.time() - asked > 300:                    # who the person is, and where the board is, looked at again
            relay.person, relay.board_port, asked = tailscale.owner() or relay.person, board_port(), time.time()
            name = tailscale.status().get("name")
            relay.board_origin = f"https://{name}" if name else relay.board_origin
        want = routes()
        for port in [p for p, (route, _) in servers.items() if want.get(p) != route]:
            servers.pop(port)[1].close()
        for port, route in want.items():
            if port not in servers:
                try:
                    srv = await asyncio.start_server(lambda r, w, route=route: relay.handle(r, w, route), "127.0.0.1", port)
                except OSError:
                    continue                             # taken: Tailscale points straight at that app
                servers[port] = (route, srv)
        _status().write_text(json.dumps({"pid": os.getpid(), "hash": LOADED, "ports": sorted(servers), "at": time.time()}))
        await asyncio.sleep(LOOK)


def state():
    """What the running relay said of itself, or None where none runs."""
    try:
        s = json.loads(_status().read_text())
        os.kill(int(s["pid"]), 0)
        return s
    except (OSError, ValueError, KeyError, TypeError):
        return None


def session():
    from . import board
    return board.scoped("relay")


def ensure():
    """The relay running this file's code (the board, as it starts and when it looks): its state, or None."""
    s = state()
    if s and s.get("hash") == code_hash():
        return s
    stop(s)
    keep = ("COLONY_BOARD_HOME", "COLONY_SECRETS_HOME", "PYTHONPATH", "PATH")
    env = [x for k in keep if os.environ.get(k) for x in ("-e", f"{k}={os.environ[k]}")]
    # a relay that stops is started again within a second, by its own session: no app is left unreachable for long
    loop = f"while :; do {shlex.quote(sys.executable)} -m colony.relay; sleep 1; done"
    subprocess.run(["tmux", "new-session", "-d", "-s", session(), *env, "sh", "-c", loop],
                   cwd=Path(__file__).resolve().parent.parent, capture_output=True)
    for _ in range(30):
        s = state()
        if s and s.get("hash") == code_hash():
            return s
        time.sleep(0.1)
    return None


def stop(s=None):
    """The relay ended (the bar switched off, or its code changed)."""
    s = s or state()
    subprocess.run(["tmux", "kill-session", "-t", session()], capture_output=True)
    if s:
        try:
            os.kill(int(s["pid"]), signal.SIGTERM)
        except (OSError, ValueError, KeyError, TypeError):
            pass
    try:
        _status().unlink()
    except OSError:
        pass


def target(row, s):
    """Where Tailscale should send one served address: the relay, where it runs and listens for it; else the app."""
    return row["https"] + OFFSET if s and row["https"] + OFFSET in s.get("ports", []) else row["port"]


if __name__ == "__main__":
    asyncio.run(run())
