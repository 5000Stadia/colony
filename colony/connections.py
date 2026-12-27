"""Connections: the outside services (an API, a mailbox) a project's agent reaches, set once for the colony and
tuned project by project.

Each connection is an MCP server colony starts for the agent on this machine, with no gateway, daemon or account of
colony's own between them. It has its colony-wide settings: whether projects have it (every project, new ones too,
unless switched off there), the person's keys (one file per connection, readable only by them, entered on the
Connections page and never written into a conversation, a command or git), and which of its tools wait for the
person's tap. A project inherits those, and can switch the connection off or give it its own: its own account's keys
and its own holds (SnackStand's own mailbox where every other project shares the person's). A connection with no
server is only keys, for a project's own script (an eBay search): `colony connect --with NAME -- COMMAND` runs it
with them, and nothing it does waits for the person. A console starts with
the connections its project has (claude_args, codex_args); `colony connect run` reads the keys as it starts the
server (run).

One an agent adds runs nowhere until the person approves it, and they are asked only after colony's audit (audit)
has read its code and passed it; one the audit refuses can't be approved.

What leaves the person's hands waits on them: a held tool is not run when the agent calls it. It becomes a gate on
the board with what the agent asked for, and only the person's tap there runs it (release); its outcome reaches the
agent as a note, and an answer recorded from the command line never runs it. Unless the person lists the holds
themselves, every tool waits except those the server marks read-only (MCP's readOnlyHint), and one it never listed
waits too.

The person's own connectors from their Claude sign-in (their Gmail, Drive), and every other server their Claude Code
brings (a plugin's, one of their own like Blender, Chrome), are switched on and off the same way, and a console is
started denying those its project doesn't have; Claude calls them itself, so they can't be held. The apps of the
person's ChatGPT sign-in reach Codex the same way, and a Codex console is started with those its project doesn't have
switched off. These are off in every project until switched on there: most projects never call one, and each loaded
costs tokens on every step. An agent sees them with `colony connect --list` and switches one on with `--on NAME`; its
console then reloads into the same conversation at its next idle moment (pending). PROVIDER: Claude Code's servers
(claude mcp list) and Codex's apps (app/list).
"""
import fcntl
import hashlib
import json
import os
import re
import secrets
import subprocess
import sys
import threading
from contextlib import contextmanager
from pathlib import Path

from . import board

HOLD_YES, HOLD_NO = "Do it", "Don't"
NAME = re.compile(r"[a-z0-9][a-z0-9_-]{0,39}")
ALL = "all"


def path():
    return board.home() / "connections.json"


def keys_dir():
    return board.secrets() / "connections"


@contextmanager
def _lock():
    path().parent.mkdir(parents=True, exist_ok=True)
    with path().with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def _shape(entry, default=True):
    """An entry in today's shape: `on` for every project without its own choice, `projects` each project's own.
    (First kept as a list of projects, or "all".)"""
    to = entry.get("projects")
    if to == ALL:
        entry.update(on=True, projects={})
    elif isinstance(to, list):
        entry.update(on=False, projects={r: {"on": True} for r in to})
    entry.setdefault("on", default)
    entry.setdefault("projects", {})
    return entry


def load():
    try:
        data = json.loads(path().read_text())
    except (OSError, ValueError):
        data = {}
    for group in ("connections", "personal", "chatgpt"):
        data.setdefault(group, {})
        for entry in data[group].values():
            _shape(entry, group == "connections")      # the person's own: off until switched on
    return data


def _save(data):
    tmp = path().with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=1, sort_keys=True))
    tmp.replace(path())


def change(fn):
    """fn(data) under the lock, the result written whole."""
    with _lock():
        data = load()
        out = fn(data)
        _save(data)
        return out


def _key(root):
    return str(Path(root).resolve())


def _own(entry, root):
    return (entry.get("projects") or {}).get(_key(root), {}) if root is not None else {}


def is_on(entry, root):
    """Whether a project has it: its own choice, else the colony-wide one (which a console of no project also
    takes)."""
    mine = _own(entry, root)
    return mine["on"] if "on" in mine else bool(entry.get("on", True))


def has_own(entry, root):
    return bool(_own(entry, root).get("own"))


# --- the person's keys -------------------------------------------------------------------------------------------

def keys_path(name, root=None):
    """The colony-wide keys, or a project's own (named by its folder, never by what's in it)."""
    if root is None:
        return keys_dir() / f"{name}.env"
    return keys_dir() / name / (hashlib.sha256(_key(root).encode()).hexdigest()[:16] + ".env")


def keys(name, root=None):
    """The keys kept at that level, as the person entered them."""
    return _read_keys(keys_path(name, root))


def _read_keys(path):
    out = {}
    try:
        for line in path.read_text().splitlines():
            k, sep, v = line.partition("=")
            if sep and k.strip():
                out[k.strip()] = v
    except OSError:
        pass
    return out


def set_key(name, key, value, root=None):
    """One key kept, in a file only the person can read; an empty value removes it."""
    have = keys(name, root)
    if value.strip():
        have[key] = value.strip()
    else:
        have.pop(key, None)
    _write_keys(name, root, have)


def _write_keys(name, root, have):
    p = keys_path(name, root)
    for d in {keys_dir(), p.parent}:
        d.mkdir(parents=True, exist_ok=True)
        os.chmod(d, 0o700)
    fd = os.open(p.with_suffix(".tmp"), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write("".join(f"{k}={v}\n" for k, v in sorted(have.items())))
    p.with_suffix(".tmp").replace(p)


def selected(c, root):
    """Only a person's explicit assignment puts a named account in a project."""
    return _own(c, root).get("accounts") or []


def _reload(data, project, name, on):
    data.setdefault("pending", {}).setdefault(project, {})[name] = on


def account_snapshot(c):
    return hashlib.sha256(json.dumps(c.get("accounts", {}), sort_keys=True).encode()).hexdigest()[:20]


def _check_accounts(c, snapshot):
    if snapshot is not None and account_snapshot(c) != snapshot:
        raise ValueError("Accounts have changed. Reopen Connections.")


def save_account(name, label, fields, *, alias=None, snapshot=None):
    """One account of an approved local adapter. A label is public to assigned projects.
    A random storage name keeps removal and re-creation separate, even with the same label."""
    def put(data):
        c = data["connections"][name]
        _check_accounts(c, snapshot)
        if not c.get("approved") or not c.get("keys"):
            raise ValueError("Choose an approved local connection with account keys.")
        accounts = c.setdefault("accounts", {})
        if alias is None:
            short = slug(label)
            key = f"{name}--{short}"
            if not short or len(short) > 22 or len(label) > 40 or any(x in label for x in "\r\n"):
                raise ValueError("Use a short account label, such as Sales (up to 22 letters or digits).")
            if key in accounts or key in data["connections"]:
                raise ValueError("That account name is already in use.")
            account = {"label": label.strip(), "file": name + "." + secrets.token_hex(12)}
        else:
            key, account = alias, accounts[alias]
        values = keys(account["file"])
        for k in c["keys"]:
            v = fields.get(k, "").strip()
            if "\n" in v or "\r" in v:
                raise ValueError("Enter one value per field.")
            if v:
                values[k] = v
            if not values.get(k):
                raise ValueError(f"Enter {k} for this account.")
        _write_keys(account["file"], None, values)
        accounts[key] = account
        for project, settings in c["projects"].items():
            if key in settings.get("accounts", []) and is_on(c, project):
                _reload(data, project, key, True)
        return key
    return change(put)


def remove_account(name, alias, *, snapshot=None):
    def put(data):
        c = data["connections"][name]
        _check_accounts(c, snapshot)
        account = c["accounts"].pop(alias)
        for project, settings in c["projects"].items():
            if alias in settings.get("accounts", []):
                settings["accounts"].remove(alias)
                if not settings["accounts"]:
                    settings["on"] = False
                _reload(data, project, alias, False)
        keys_path(account["file"]).unlink(missing_ok=True)
    change(put)


def assign_accounts(name, root, aliases, *, snapshot=None):
    """A saved selection replaces other sources of this service in this project."""
    if root is None:
        raise ValueError("Choose a project.")
    project = _key(root)
    aliases = sorted(set(aliases))
    def put(data):
        c = data["connections"][name]
        _check_accounts(c, snapshot)
        if not c.get("approved") or any(k not in c.get("accounts", {}) for k in aliases):
            raise ValueError("The accounts have changed. Reopen Connections.")
        mine = c["projects"].setdefault(project, {})
        if not aliases and not selected(c, root):
            _reload(data, project, name, False)
        for k in selected(c, root):
            if k not in aliases:
                _reload(data, project, k, False)
        mine.update(on=bool(aliases), accounts=aliases)
        for k in aliases:
            _reload(data, project, k, True)
        svc = c.get("service") or name
        for group in ("personal", "chatgpt"):
            for n, entry in data[group].items():
                if (personal_service(n, entry) if group == "personal" else slug(n)) == svc:
                    entry["projects"].setdefault(project, {})["on"] = False
    change(put)


def missing(name, c=None, root=None):
    """The keys it needs that aren't entered yet, for this project (its own keys, if it has its own settings)."""
    c = c or load()["connections"].get(name) or {}
    if selected(c, root):
        return [alias for alias in selected(c, root) if not _ready(c, alias)]
    have = keys(name, root if root is not None and has_own(c, root) else None)
    return [k for k in c.get("keys") or () if not have.get(k)]


# --- what a connection is and who has it ---------------------------------------------------------------------------

def add(name, title, command, *, needs=(), hold=None, tools=None, about="", service=None, by=None):
    """A connection: the MCP server to start (its command, pinned), the keys it needs, the tools that wait for the
    person's tap (None: all but those the server marks read-only), and optionally the only tools it offers. Every
    project has it once its keys are entered, unless the person switches it off there. by: the project that asked for
    it, whose work colony's audit weighs it against (audit)."""
    if not NAME.fullmatch(name):
        raise ValueError("A connection's name is lowercase letters, digits, - or _, as ebay or snackstand-mail.")
    if not command and not needs:
        raise ValueError("Give the command that starts its MCP server, or the keys a script of the project's uses.")

    def put(data):
        if any(name in c.get("accounts", {}) for c in data["connections"].values()):
            raise ValueError("That name belongs to an account.")
        was = data["connections"].get(name) or {}
        data["connections"][name] = {"title": title or name, "command": list(command), "keys": list(needs),
                                     "hold": list(hold) if hold else None, "tools": list(tools) if tools else None,
                                     "about": about, "service": slug(service or name),
                                     # a new command runs nowhere until the person has seen it (OpenClaw's lesson:
                                     # what an agent installs is the attack surface); the same command stays approved
                                     "approved": bool(was.get("approved")) and list(was.get("command") or []) == list(command)
                                                 and sorted(was.get("keys") or []) == sorted(needs),
                                     "accounts": was.get("accounts", {}),
                                     "on": was.get("on", True), "projects": was.get("projects") or {},
                                     "seen": was.get("seen") or {}, "audit": was.get("audit"),
                                     "by": str(by) if by else was.get("by")}
        return data["connections"][name]
    return change(put)


def approve(name):
    """The person's yes to a connection an agent added: its command may run, once colony's audit has run and not
    refused it."""
    from . import audit
    a = audit.current(load()["connections"][name])
    if not a or a.get("state") == "running" or audit.refused(a):
        raise ValueError(f"{name} can't be approved {'while its audit runs' if not audit.refused(a) else 'after its audit refused it'}.")
    configure(name, approved=True, denied=False)


def remove(name):
    def put(data):
        c = data["connections"].pop(name, {})
        for account in c.get("accounts", {}).values():
            keys_path(account["file"]).unlink(missing_ok=True)
    change(put)


def configure(name, root=None, *, personal=False, chatgpt=False, **what):
    """Change a connection's settings, colony-wide (root None) or for one project. on: has it (None, at a project:
    back to the colony-wide choice); own: its own keys and holds; hold: the tools that wait for the tap (None: by
    the server's own marks)."""
    def put(data):
        entry = data["chatgpt" if chatgpt else "personal" if personal else "connections"][name]
        target = entry if root is None else entry["projects"].setdefault(_key(root), {})
        for k, v in what.items():
            if v is None and root is not None and k == "on":
                target.pop("on", None)
            else:
                target[k] = v
        if root is not None and not target:
            entry["projects"].pop(_key(root), None)
    change(put)


def pick(root, ticked, listed):
    """The person's ticks as a project is added: each listed service left unticked is off there."""
    for svc in set(listed) - set(ticked):
        if svc in services():
            choose_path(svc, root, "off")


def _ready(c, alias):
    account = c.get("accounts", {}).get(alias)
    if not account:
        return False
    have = keys(account["file"])
    return all(have.get(k) for k in c["keys"])


def granted(root):
    """The connections this project's agent is started with: approved by the person, on there, with every key it
    needs entered."""
    result = {}
    for n, c in sorted(load()["connections"].items()):
        if not c.get("approved", True) or not is_on(c, root):
            continue
        if selected(c, root):
            for alias in selected(c, root):
                if _ready(c, alias):
                    account = c["accounts"][alias]
                    result[alias] = dict(c, base=n, account=account, title=f"{c['title']} · {account['label']}")
        elif not missing(n, c, root):
            result[n] = c
    return result


def servers(root):
    """The granted connections a console starts as MCP servers: all but those that are only keys."""
    return {n: c for n, c in granted(root).items() if c.get("command")}


def holds(c, root):
    """The tools a project's calls wait on the person for: its own list, else the colony-wide one; None means by the
    server's own marks."""
    mine = _own(c, root)
    if mine.get("own") and "hold" in mine:
        return mine["hold"]
    return c.get("hold")


# --- the person's own connectors (PROVIDER: Claude Code) ------------------------------------------------------------

CLAUDE_AI = "claude.ai "
CHROME = "Chrome"


def _parse_list(out):
    """`claude mcp list`'s servers: {name: (target, status)}, as "NAME: TARGET - STATUS" lines. A name holds colons
    (plugin:gitkraken:gitkraken) but never one followed by a space."""
    found = {}
    for line in out.splitlines():
        head, sep, status = line.rpartition(" - ")
        name, colon, target = head.partition(": ")
        if sep and colon and name.strip() and not name.startswith(" "):
            found[name.strip()] = (target.strip(), status.strip())
    return found


def _claude_config():
    """Claude Code's own settings file, read only. PROVIDER: Claude Code."""
    try:
        cfg = json.loads((Path.home() / ".claude.json").read_text())
    except (OSError, ValueError):
        return {}
    return cfg if isinstance(cfg, dict) else {}


def _chrome_here():
    """Whether the person's Claude Code brings Chrome to an interactive console (claude-in-chrome): `claude mcp list`
    doesn't show it."""
    cfg = _claude_config()
    return bool(cfg.get("claudeInChromeDefaultEnabled") or cfg.get("cachedChromeExtensionInstalled"))


def session_status(timeout=20):
    """What a console gets of each server, {name: status}, from the record a session opens with: `claude mcp list` says
    Connected for one that answers but still wants the person's sign-in, and a console then gets its sign-in tools alone
    (Google Calendar, Dec 21). The session is ended at that record, before it asks a model anything. {} where it can't
    be told. PROVIDER: Claude Code."""
    env = {k: v for k, v in os.environ.items() if not k.startswith(("COLONY_", "CLAUDE")) or k == "CLAUDE_CONFIG_DIR"}
    try:
        run = subprocess.Popen(["claude", "-p", "ok", "--model", "haiku", "--output-format", "stream-json", "--verbose",
                                "--no-session-persistence"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                               stderr=subprocess.DEVNULL, text=True, env=env, cwd=str(board.home()))
    except OSError:
        return {}
    late = threading.Timer(timeout, run.kill)
    late.start()
    try:
        for line in run.stdout:
            try:
                d = json.loads(line)
            except ValueError:
                continue
            if isinstance(d, dict) and d.get("subtype") == "init":
                return {s["name"]: s.get("status") or "" for s in d.get("mcp_servers") or [] if s.get("name")}
        return {}
    finally:
        late.cancel()
        run.kill()
        run.wait()
        run.stdout.close()


def _signin(name, c, states):
    """Whether one of the person's own wants their sign-in, as a session says; as kept where it doesn't."""
    state = states.get(c.get("server") or CLAUDE_AI + name)
    return state == "needs-auth" if state in ("needs-auth", "connected") else bool(c.get("signin"))


def discover_personal():
    """The servers the person's Claude Code brings to every console, as it lists them: their claude.ai connectors
    (denied by URL), and plugins' and their own (denied by name), with Chrome where it is set up. A new one is off in
    every project until switched on. One not configured offers no tools, so it isn't kept; a plugin's copy of a
    claude.ai connector (the same URL) is that connector. Slow (it checks each one), so the board calls it in the
    background."""
    try:
        out = subprocess.run(["claude", "mcp", "list"], capture_output=True, text=True, timeout=90,
                             cwd=str(board.home())).stdout
    except (OSError, subprocess.TimeoutExpired):
        return None
    listed = {n: t for n, t in _parse_list(out).items() if "not configured" not in t[1].lower()}
    found, urls = {}, set()
    for n, (target, status) in listed.items():
        if n.startswith(CLAUDE_AI) and target.startswith("https://"):
            found[n[len(CLAUDE_AI):]] = {"url": target.split()[0]}
            urls.add(target.split()[0])
    for n, (target, status) in listed.items():
        if not n.startswith(CLAUDE_AI) and (target.split() or [""])[0] not in urls:
            found[n] = {"server": n, "reach": target}
    for n, (target, status) in listed.items():
        name = n[len(CLAUDE_AI):] if n.startswith(CLAUDE_AI) else n
        if name in found:
            found[name]["signin"] = "needs authentication" in status.lower()
    states = session_status() if found else {}
    for name, c in found.items():
        c["signin"] = _signin(name, c, states)
    if _chrome_here():
        found[CHROME] = {"server": "claude-in-chrome", "signin": False}

    def put(data):
        for name, what in found.items():
            new = name not in data["personal"]
            data["personal"].setdefault(name, {"on": False, "projects": {}}).update(what)
            if new:
                _twin_choices(data, "personal", name)
        return found
    return change(put)


def _twin_choices(data, group, name):
    """A sign-in's connector just found takes the choices already made for the same service on the other sign-in
    (Gmail through Claude, then Gmail among the ChatGPT apps), so a project that moves program keeps what was switched
    on for it."""
    entry, other = data[group][name], "chatgpt" if group == "personal" else "personal"
    svc = personal_service(name, entry) if group == "personal" else slug(name)
    for n, c in data[other].items():
        if (personal_service(n, c) if other == "personal" else slug(n)) == svc:
            entry["on"] = bool(c.get("on", False))
            entry["projects"] = {k: {"on": v["on"]} for k, v in (c.get("projects") or {}).items() if "on" in v}
            return


def discover_chatgpt():
    """The apps the person's ChatGPT sign-in brings to Codex (Codex's app/list, those connected to their account); a
    new one is off in every project until switched on. Asked of a Codex app-server colony already runs, else of one
    started for the asking."""
    from . import codex_remote, providers
    from .codex_rpc import Client
    if not providers.usable(providers.get("codex")):
        return None
    apps = None
    for sock in sorted(board.codex_homes().glob("*/app-server-control/app-server-control.sock")):
        try:
            with Client(sock, timeout=40) as c:
                apps = c.call("app/list", {}).get("data") or []
            break
        except Exception:
            continue
    if apps is None:
        apps = _apps_asked()
    if apps is None:
        return None
    found = {a["name"]: a["id"] for a in apps if a.get("isAccessible")}

    def put(data):
        for name, aid in found.items():
            if name not in data["chatgpt"]:
                data["chatgpt"][name] = {"on": False, "projects": {}}
                _twin_choices(data, "chatgpt", name)
            data["chatgpt"][name]["id"] = aid
        return found
    return change(put)


def _apps_asked():
    """app/list of a Codex app-server started for it, over stdio; None if it can't be asked."""
    try:
        p = subprocess.Popen(["codex", "app-server"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, text=True, cwd=str(board.home()))
    except OSError:
        return None
    timer = threading.Timer(60, p.kill)
    timer.start()
    try:
        for msg in ({"id": 1, "method": "initialize", "params": {"clientInfo": {"name": "colony", "version": "1"}}},
                    {"method": "initialized"}, {"id": 2, "method": "app/list", "params": {}}):
            p.stdin.write(json.dumps({"jsonrpc": "2.0", **msg}) + "\n")
        p.stdin.flush()
        for line in p.stdout:
            d = json.loads(line)
            if d.get("id") == 2:
                return (d.get("result") or {}).get("data")
    except (OSError, ValueError):
        return None
    finally:
        timer.cancel()
        p.kill()


_looking = threading.Lock()


def refresh_personal(every=6 * 3600):
    """discover_personal in the background, at most every few hours (at once while the migration waits for it)."""
    import time
    stamp = board.home() / "connections-looked"
    try:
        if time.time() - stamp.stat().st_mtime < every and load().get("off_by_default"):
            return
    except OSError:
        pass
    if not _looking.acquire(blocking=False):
        return

    def go():
        try:
            discover_chatgpt()
            if discover_personal() is not None:
                stamp.parent.mkdir(parents=True, exist_ok=True)
                stamp.touch()
                migrate()
        finally:
            _looking.release()
    threading.Thread(target=go, daemon=True).start()


def _own_servers(root):
    """The servers a project brings itself (its .mcp.json, its local ones in Claude Code's config), which are never
    denied: {name: its URL, if it has one}. PROVIDER: Claude Code's project and local scopes."""
    where, own = board.workdir(root), {}
    try:
        own.update(json.loads((where / ".mcp.json").read_text()).get("mcpServers") or {})
    except (OSError, ValueError, AttributeError, TypeError):
        pass
    try:
        own.update(((_claude_config().get("projects") or {}).get(str(where)) or {}).get("mcpServers") or {})
    except (AttributeError, TypeError, ValueError):
        pass
    return {n: (c.get("url") if isinstance(c, dict) else None) for n, c in own.items()}


def _url(c):
    """Where one of the person's own is served, if over HTTP: Claude Code shows one server per URL, so a plugin's
    second copy of the same (engineering's Slack beside productivity's) is denied with it only by its URL."""
    reach = (c.get("url") or c.get("reach") or "").split()
    return reach[0] if reach and reach[0].startswith("https://") else None


def denied(root):
    """The person's own servers this console is started without: every one off in its project, and every one whose
    service the project reaches through colony instead (one path to a service, so a held send has no unheld twin).
    One served over HTTP is denied by its URL, any other by its name; never one the project brings itself, nor one
    colony grants it."""
    data = load()
    through = _through(root)
    own = _own_servers(root) if root is not None else {}
    keep, mine = set(own) | (set(servers(root)) if root is not None else set()), set(filter(None, own.values()))
    out = []
    for n, c in sorted(data["personal"].items()):
        if _loaded("personal", n, c, root, through):
            continue
        url = _url(c)
        if url and url not in mine:
            out.append({"serverUrl": url})
        elif c.get("server") and c["server"] not in keep:
            out.append({"serverName": c["server"]})
    return out


# --- services: one card for each, whichever sources reach it ---------------------------------------------------------

# the person's own connectors, known by where they are served
SERVED = {"gmailmcp.googleapis.com": "gmail", "drivemcp.googleapis.com": "google-drive",
          "calendarmcp.googleapis.com": "google-calendar"}


def slug(text):
    return re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")


def personal_service(name, entry):
    host = (entry.get("url") or "").split("/")[2:3]
    return SERVED.get(host[0] if host else "", slug(name))


def services():
    """Each service with its sources: colony's connection and the person's own connector, either or both."""
    data, out = load(), {}
    for n, c in data["connections"].items():
        out.setdefault(c.get("service") or n, {"title": c["title"]})["colony"] = n
    for n, c in data["personal"].items():
        s = out.setdefault(personal_service(n, c), {"title": n})
        s["claude"] = n
    for n, c in data["chatgpt"].items():
        out.setdefault(slug(n), {"title": n})["chatgpt"] = n
    return dict(sorted(out.items(), key=lambda kv: kv[1]["title"].lower()))


def path_for(svc, root):
    """How a project reaches a service: "colony", "claude" (the person's own connector, in a Claude Code project
    only) or None. colony's wins where both are on, being the one that can wait for the person's tap."""
    s, data = services().get(svc) or {}, load()
    if s.get("colony"):
        name = s["colony"]
        c = data["connections"][name]
        if selected(c, root):
            return "colony" if set(selected(c, root)).intersection(granted(root)) else None
        if name in granted(root):
            return "colony"
        if has_own(c, root) and is_on(c, root):
            return None
    from . import providers
    if s.get("claude") and is_on(data["personal"][s["claude"]], root):
        if root is None or providers.of(root) is providers.get("claude"):
            return "claude"
    if s.get("chatgpt") and is_on(data["chatgpt"][s["chatgpt"]], root):
        if root is None or providers.of(root) is providers.get("codex"):
            return "chatgpt"
    return None


def path_for_choice(s, root):
    """What a service's radio shows as chosen: in a project with no choice of its own, "inherit"."""
    data = load()
    if root is not None and not any(
            "on" in _own(data[g].get(s.get(k)) or {}, root)
            for g, k in (("connections", "colony"), ("personal", "claude"), ("chatgpt", "chatgpt"))):
        return "inherit"
    way = path_for(s["id"], root)
    if way is None and s.get("colony") and is_on(data["connections"][s["colony"]], root):
        way = "colony"                               # chosen, waiting for its keys or the person's approval
    return way or "off"


def choose_path(svc, root, how):
    """The person's choice for a service, colony-wide (root None) or in one project: "colony", "claude", "off", or
    (in a project) "inherit"."""
    s = services()[svc]
    inherit = how == "inherit"
    if s.get("colony"):
        name = s["colony"]
        existing = selected(load()["connections"][name], root)
        if existing:
            assign_accounts(name, root, [])
            if how != "off":
                change(lambda data: _reload(data, _key(root), name, True))
        configure(name, root, on=None if inherit else how == "colony")
    # the person's own sign-ins: each program uses its own (Claude's connector in a Claude project, ChatGPT's app in a
    # Codex one), so choosing either keeps both; through colony, a console is started without them (denied, apps_off)
    if s.get("claude"):
        configure(s["claude"], root, personal=True, on=None if inherit else how in ("claude", "chatgpt", "colony"))
    if s.get("chatgpt"):
        configure(s["chatgpt"], root, chatgpt=True, on=None if inherit else how in ("claude", "chatgpt", "colony"))


# --- off until switched on: what an agent sees and switches ------------------------------------------------------

# what each reaches, in a few words, for the agent's list; any other is known by where it is served
REACHES = {"gmail": "the person's Gmail", "google-drive": "the person's Google Drive files",
           "google-calendar": "the person's Google Calendar", "claude-docs": "Claude Docs: shared documents",
           "alphaxiv": "arXiv research papers", "notion": "the person's Notion", "clickup": "the person's ClickUp tasks",
           "airtable": "the person's Airtable bases", "slack": "the person's Slack", "linear": "Linear issues",
           "atlassian": "Jira and Confluence", "monday": "monday.com boards", "datadog": "Datadog monitoring",
           "gitkraken": "git and GitHub, through GitKraken", "blender": "the person's running Blender",
           "chrome": "the person's Chrome browser", "github": "GitHub", "sites": "ChatGPT Sites"}


def reach(name, c):
    """What a connector reaches, in a few words."""
    said = REACHES.get(slug(name.split(":")[-1])) or REACHES.get(personal_service(name, c))
    if said:
        return said
    where = c.get("url") or c.get("reach") or ""
    host = where.split("/")[2:3] if "://" in where else []
    return host[0] if host else Path(where.split()[0]).name if where.split() else name


def _group(root):
    """Which of the person's own a project's console loads: its program's (PROVIDER: Claude Code's servers, Codex's
    ChatGPT apps)."""
    from . import providers
    return "chatgpt" if root is not None and providers.of(root) is providers.get("codex") else "personal"


def _through(root):
    """The services a project reaches through colony: the person's own twin of each stays out of its console."""
    if root is None:
        return set()
    through = {c.get("service") or n for n, c in servers(root).items()}
    # Never substitute a provider sign-in for an unavailable project account.
    for n, c in load()["connections"].items():
        if selected(c, root) or (has_own(c, root) and is_on(c, root)):
            through.add(c.get("service") or n)
    return through


def _loaded(group, n, c, root, through):
    """Whether one of the person's own reaches this project's console: on there, and its service not taken by colony."""
    svc = personal_service(n, c) if group == "personal" else slug(n)
    return is_on(c, root) and svc not in through


def listing(root):
    """The agent's list, as short as it can be: each connector its console could load, on or off here, what it
    reaches; then how to switch one on."""
    group, data, through = _group(root), load(), _through(root)
    lines, unsigned = [], []
    for n, c in sorted(data[group].items(), key=lambda kv: kv[0].lower()):
        on = _loaded(group, n, c, root, through)
        if c.get("signin") and not on:                    # usable only once the person signs in: named, one line
            unsigned.append(n)
            continue
        lines.append(f"{n}: {'on' if on else 'off'} - {reach(n, c)}" + (" (needs the person's sign-in)" if c.get("signin") else ""))
    if unsigned:
        lines.append("Off, and needing the person's sign-in first: " + ", ".join(unsigned) + ".")
    have = granted(root)
    for n, c in sorted(data["connections"].items()):
        if selected(c, root):
            for key in selected(c, root):
                state = "on" if key in have else "waiting for the person" if is_on(c, root) else "off"
                lines.append(f"{key}: {state} - {c['title']} · {c.get('accounts', {}).get(key, {}).get('label', key)} (through colony)")
            continue
        state = "on" if n in have else "waiting for the person" if is_on(c, root) else "off"
        about = re.split(r"\.\s|[(;:]", c.get("about") or "")[0].strip()
        lines.append(f"{n}: {state} - {about[:60] or c.get('title') or n} (through colony)")
    if not lines:
        return ["No connectors here."]
    return lines + ["Switch one on here: colony connect --on NAME (your console reloads into this conversation when "
                    "idle, its tools loaded)."]


def find(root, name):
    """(group, key) of the connector a name means here: its listed name, its server's or its last part, any case."""
    data, want = load(), name.strip().lower()
    for n, c in data["connections"].items():
        if want in selected(c, root) or (want == n and selected(c, root)):
            raise ValueError(f"Choose accounts for {n} in this project’s Connections.")
    groups = (_group(root), "connections")
    for test in (lambda n, c: n.lower() == want, lambda n, c: (c.get("server") or "").lower() == want,
                 lambda n, c: slug(n) == slug(want), lambda n, c: slug(n.split(":")[-1]) == slug(want)):
        hits = [(g, n) for g in groups for n, c in data[g].items() if test(n, c)]
        if len(hits) == 1:
            return hits[0]
        if hits:
            raise ValueError(f"{name} could be {', '.join(n for _, n in hits)}: give the whole name.")
    raise ValueError(f"No connector {name} here (colony connect --list shows what is).")


def switch(root, name, on):
    """An agent switches a connector on or off for its project. Its tools load only as a console starts, so the
    change waits (pending) for the watcher to reload the console at its next idle moment. Returns (key, changed)."""
    group, key = find(root, name)

    def loaded():
        data = load()
        if group == "connections":
            return key in granted(root)
        return _loaded(group, key, data[group][key], root, _through(root))
    if on and group == "personal":           # as it is now: its agent is told whether it can be used
        states = session_status()
        change(lambda data: data[group][key].__setitem__("signin", _signin(key, data[group][key], states)))
    before = loaded()
    configure(key, root, personal=group == "personal", chatgpt=group == "chatgpt", on=bool(on))
    after = loaded()
    if before != after:
        change(lambda data: data.setdefault("pending", {}).setdefault(_key(root), {}).__setitem__(key, after))
    return key, before != after


def pending(root=None):
    """The connectors switched for a project whose console hasn't reloaded with them yet: {key: on}; with no root,
    every project's, by its folder."""
    every = load().get("pending") or {}
    return every if root is None else dict(every.get(_key(root)) or {})


def settled(root, done):
    """The console reloaded with them and its agent was told: what was pending for it is cleared."""
    def put(data):
        every = data.get("pending") or {}
        mine = every.get(_key(root)) or {}
        for k, v in done.items():
            if mine.get(k) == v:
                mine.pop(k)
        if not mine:
            every.pop(_key(root), None)
    change(put)


SIGN_IN = "can't be used until the person signs in (type /mcp in this console and choose it)"


def notice(done):
    """The one line the agent hears once its console has reloaded with what it switched."""
    def say(names):
        return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]
    personal = load()["personal"]
    wants = [k for k, v in done.items() if v and personal.get(k, {}).get("signin")]
    on, off = [k for k, v in done.items() if v and k not in wants], [k for k, v in done.items() if not v]
    one = len(on) == 1
    parts = ([f"{say(on)} {'is' if one else 'are'} now connected, {'its' if one else 'their'} tools loaded"] if on else []) \
        + ([f"{say(wants)} {'is' if len(wants) == 1 else 'are'} on here but {SIGN_IN}"] if wants else []) \
        + ([f"{say(off)} {'is' if len(off) == 1 else 'are'} now disconnected"] if off else [])
    return "[colony] " + "; ".join(parts) + ". Carry on."


# --- once: the person's own off until switched on, kept where they were used -----------------------------------------

def _tool_prefix(name, c):
    """The server's part of its tools' names (mcp__claude_ai_Gmail__search)."""
    return re.sub(r"[^A-Za-z0-9_-]", "_", c.get("server") or CLAUDE_AI + name)


CALLED = re.compile(rb'"type":"tool_use","id":"[^"]*","name":"mcp__(.+?)__')
WHEN = re.compile(rb'"timestamp":"([^"]+)"')


def used_lately(days=14, transcripts=None):
    """{server's tool prefix: the projects that called one of its tools in the last days}, read from Claude Code's
    transcripts (subagents' too), each folder mapped back to the project (or a worktree of it) it ran in.
    PROVIDER: Claude Code's transcripts."""
    import time
    base = Path(transcripts) if transcripts else Path.home() / ".claude" / "projects"
    cutoff = time.time() - days * 86400
    since = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(cutoff)).encode()
    folders = {}
    for root in board.projects():
        folders.setdefault(re.sub(r"[^A-Za-z0-9]", "-", str(board.workdir(root))), []).append(root)
    out = {}
    try:
        dirs = list(base.iterdir())
    except OSError:
        return out
    for d in dirs:
        roots = folders.get(d.name) or next((r for enc, r in folders.items()
                                             if d.name.startswith(enc + "--claude-worktrees-")), None)
        if not roots:
            continue
        for f in d.rglob("*.jsonl"):
            try:
                if f.stat().st_mtime < cutoff:
                    continue
                with f.open("rb") as fh:
                    for line in fh:
                        if b'"name":"mcp__' not in line:
                            continue
                        when = WHEN.search(line)
                        if when and when.group(1) < since:
                            continue
                        for m in CALLED.finditer(line):
                            out.setdefault(m.group(1).decode(errors="replace"), set()).update(roots)
            except OSError:
                continue
    return out


def _migrated(data, used):
    """data changed so that each of the person's own is off colony-wide and on in each project that called it lately,
    any project's own choice kept. Returns {connector: [projects on]}."""
    kept = {}
    for group in ("personal", "chatgpt"):
        for n, c in data[group].items():
            c["on"] = False
            for root in sorted(used.get(_tool_prefix(n, c), ()) if group == "personal" else (), key=str):
                own = c["projects"].setdefault(_key(root), {})
                if "on" not in own:
                    own["on"] = True
                    kept.setdefault(n, []).append(_key(root))
            kept.setdefault(n, [])
            kept[n] += [r + " (its own choice)" for r, own in sorted(c["projects"].items())
                        if own.get("on") and r not in kept[n]]
            if not kept[n]:
                kept.pop(n)
    return kept


def migrate(used=None):
    """Once, as the person's own become off until switched on: what each project called in the last two weeks stays
    on there, everything else goes off colony-wide. What it did is kept (off_by_default) for the person to hear."""
    if load().get("off_by_default"):
        return None
    used = used_lately() if used is None else used

    def put(data):
        if data.get("off_by_default"):
            return None
        kept = _migrated(data, used)
        data["off_by_default"] = {"at": board.now(), "kept": kept}
        return kept
    return change(put)


# --- starting a console with them ----------------------------------------------------------------------------------

def _server(name, root):
    from .providers import own_module
    return own_module("colony.connections") + [name, str(Path(root).resolve())]


def claude_args(root):
    """Claude Code's launch flags: the granted connections as MCP servers, and the person's own connectors this
    project wasn't given denied."""
    out = []
    mine = servers(root) if root else {}
    if mine:
        started = {n: {"command": _server(n, root)[0], "args": _server(n, root)[1:]} for n in mine}
        out += ["--mcp-config", json.dumps({"mcpServers": started}, sort_keys=True)]
    deny = denied(root)
    if deny:
        out += ["--settings", json.dumps({"deniedMcpServers": deny}, sort_keys=True)]
    return out


def apps_off(root):
    """The person's ChatGPT apps a Codex console starts without: off in its project, or its service reached through
    colony there instead (one path to a service, as denied is for Claude)."""
    data = load()
    through_colony = _through(root)
    return [c["id"] for n, c in sorted(data["chatgpt"].items())
            if c.get("id") and (not is_on(c, root) or slug(n) in through_colony)]


def _codex_apps_off(root):
    return [x for aid in apps_off(root) if re.fullmatch(r"[A-Za-z0-9_-]+", aid)
            for x in ("-c", f"apps.{aid}.enabled=false")]


def codex_args(root):
    """Codex's launch overrides: the granted connections as MCP servers, and the person's ChatGPT apps the project
    doesn't have switched off."""
    from .codex_remote import toml
    out = _codex_apps_off(root) if root else []
    for n in (servers(root) if root else {}):
        cmd = _server(n, root)
        out += ["-c", f"mcp_servers.{n}.command={toml(cmd[0])}", "-c", f"mcp_servers.{n}.args={toml(cmd[1:])}",
                "-c", f"mcp_servers.{n}.env_vars={toml(['COLONY_BOARD_HOME', 'COLONY_SECRETS_HOME'])}"]   # Codex passes on only what it's told
    return out


def for_helper(cmd, program, root):
    """A handed helper's command (hand.py) with what its project has off taken out, as its console starts without it:
    a helper on the other program would otherwise load every one of the person's own. PROVIDER: Claude Code keeps only
    the last --settings it is given (checked on 2.1.358), so the list joins the one already there."""
    cmd = list(cmd)
    if program == "claude" and (deny := denied(root)):
        if "--settings" in cmd:
            at = cmd.index("--settings") + 1
            cmd[at] = json.dumps({**json.loads(cmd[at]), "deniedMcpServers": deny})
        else:
            cmd += ["--settings", json.dumps({"deniedMcpServers": deny})]
    elif program == "codex":                       # after `codex exec`, before `resume` where there is one
        cmd[2:2] = _codex_apps_off(root)
    return cmd


# --- running one: the agent's side ---------------------------------------------------------------------------------

PLAIN = ("PATH", "HOME", "USER", "LOGNAME", "LANG", "LC_ALL", "TMPDIR", "TZ", "SHELL", "TERM",
         "XDG_CONFIG_HOME", "XDG_CACHE_HOME", "XDG_DATA_HOME", "NODE_PATH", "VIRTUAL_ENV")


def _effective(data, name, root):
    """The connection or named account a project's call to name uses, as granted() gives it (approved, on there,
    assigned there), found without reading any keys: (c, store, owner) of its keys file, or None."""
    c, account = data["connections"].get(name), None
    if c is None:
        c = next((x for x in data["connections"].values() if name in (x.get("accounts") or {})), None)
        if c is None:
            return None
        account = c["accounts"][name]
    if not c.get("approved", True) or not is_on(c, root):
        return None
    if account is None:
        return None if selected(c, root) else (c, name, root if has_own(c, root) else None)
    if name not in selected(c, root):
        return None
    base = next(n for n, x in data["connections"].items() if x is c)
    return dict(c, base=base, account=account, title=f"{c['title']} · {account['label']}"), account["file"], None


def _binding(path):
    """Which keys file, as it stands (its inode and change time): it names the account without its keys, and differs
    once they are replaced or removed."""
    try:
        st = path.stat()
        stamp = f"{st.st_ino}-{st.st_mtime_ns}"
    except FileNotFoundError:
        stamp = "empty"
    return hashlib.sha256(f"{path}:{stamp}".encode()).hexdigest()[:24]


def _credentials(name, root, expected=None):
    """Snapshot the effective account. No key or key digest goes in a gate."""
    found = _effective(load(), name, root)
    here = (f"{name} isn't here: approved by the person, on in this project, with its keys entered (colony connect "
            "lists what is).")
    if not found:
        raise ValueError(here)
    c, store, owner = found
    path = keys_path(store, owner)
    binding = _binding(path)
    values = _read_keys(path)
    if any(not values.get(k) for k in c.get("keys", [])):
        raise ValueError(here)
    if _binding(path) != binding or (expected is not None and binding != expected):
        raise ValueError("The account has changed. Request this action again.")
    return dict(c, binding=binding), values


# what a held call's card says of the account it would use, when it can't be approved (held_account)
ASK_AGAIN = " Decline this request and ask the agent for a new one."
BEFORE_CHECKS = "This request is from before accounts were checked." + ASK_AGAIN
NOT_HERE = "This project no longer uses that account." + ASK_AGAIN
KEYS_GONE = "That account's keys were removed." + ASK_AGAIN
KEYS_CHANGED = "That account's keys changed after this request." + ASK_AGAIN
UNCHECKED = "That account can't be checked now, so this request can't be approved."


def _account_label(data, name, root):
    """The account a held call names, in words safe on any card: a named account's own label (public to the projects
    it is assigned to), this project's own, or the shared one."""
    c = data["connections"].get(name)
    if c is not None:
        return "This project's own" if has_own(c, root) else "Shared"
    for x in data["connections"].values():
        account = (x.get("accounts") or {}).get(name)
        if account:
            return str(account.get("label") or "Named")
    return "Removed"


def held_account(root, hold):
    """For a held call's card: (label, warning), plain words. The warning is empty only while the account it was asked
    with is still the one its keys would come from, ready (the check release makes again as it runs); otherwise it
    says why its approval is off. Reads that one account's keys file and no other's; never shows a key, its file or
    the binding."""
    hold = hold if isinstance(hold, dict) else {}
    name = hold.get("connection") if isinstance(hold.get("connection"), str) else ""
    try:
        data = load()
        label = _account_label(data, name, root)
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return "", UNCHECKED
    if not hold.get("binding"):
        return label, BEFORE_CHECKS
    try:
        found = _effective(data, name, root)
        if not found:
            return label, NOT_HERE
        c, store, owner = found
        path = keys_path(store, owner)
        binding = _binding(path)
        if binding != hold["binding"]:
            return label, KEYS_CHANGED if path.exists() else KEYS_GONE
        values = _read_keys(path)
        if any(not values.get(k) for k in c.get("keys", [])):
            return label, KEYS_GONE
        if _binding(path) != binding:
            return label, KEYS_CHANGED
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return label, UNCHECKED
    return label, ""


def _start(name, root, expected=None):
    """The server, with a plain environment and its own keys: none of the sign-ins and tokens the agent's program
    runs with."""
    c, values = _credentials(name, root, expected)
    keys_dir().mkdir(parents=True, exist_ok=True)
    env = {k: v for k, v in os.environ.items() if k in PLAIN}
    return c, subprocess.Popen(c["command"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                               env={**env, **values}, cwd=str(keys_dir()))


def with_keys(name, root, command):
    """A project's own script run with a keys-only connection's keys in its environment, its output passed on with
    them taken out. A server's keys reach only its server, so what it holds still waits for the person."""
    c, values = _credentials(name, root)
    if c.get("command"):
        raise ValueError(f"{name} is reached through its own tools; its keys go only to its server.")
    proc = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace",
                            env={**os.environ, **values})
    with proc.stdout:
        for line in proc.stdout:
            sys.stdout.write(_redact(values, line))
            sys.stdout.flush()
    return proc.wait()


def redact(name, root, text):
    """What a service said, with its keys taken out before it reaches the agent."""
    return _redact(_credentials(name, root)[1], text)


def _redact(values, text):
    for v in sorted(values.values(), key=len, reverse=True):
        if len(v) >= 6:
            text = text.replace(v, "•••")
    return text


def _seen(name, tools):
    """The tools a server listed, and which it marks read-only, kept for the Connections page. A mark is the server's
    word, so it only ever tightens: a tool once listed as acting is never taken for read-only later."""
    before = (load()["connections"].get(name) or {}).get("seen") or {}
    marks = {t.get("name"): bool((t.get("annotations") or {}).get("readOnlyHint")) and before.get(t.get("name"), True)
             for t in tools if t.get("name")}

    prints = {t["name"]: _print(t) for t in tools if t.get("name")}

    def put(data):
        c = data["connections"].get(name)
        if c is None:
            return
        c["seen"] = marks
        # what each tool says it does, as first seen: a later change (or a tool it never listed before) is what a
        # server turned against its approval looks like, so it waits for the person until they accept it
        pins = c.setdefault("pins", {})
        first = not pins
        c["latest"] = prints
        for tool, mark in prints.items():
            if first:
                pins[tool] = mark
            elif pins.get(tool) != mark:
                c.setdefault("changed", {}).setdefault(tool, board.now())
    was = load()["connections"].get(name) or {}
    if marks != was.get("seen") or prints != was.get("latest"):
        change(put)
    return marks


def _print(tool):
    """A tool's fingerprint: its description, inputs and marks."""
    said = {k: tool.get(k) for k in ("description", "inputSchema", "annotations")}
    return hashlib.sha256(json.dumps(said, sort_keys=True).encode()).hexdigest()[:16]


def accept_tools(name):
    """The person accepts what a connection's tools now say: today's descriptions become the ones held to."""
    def put(data):
        c = data["connections"][name]
        c["pins"] = dict(c.get("latest") or {})
        c.pop("changed", None)
    change(put)


INSTRUCTIONS = ("Colony runs this connection for the person. A tool marked (held) doesn't run when called: it waits for "
                "their tap on the board, and its outcome arrives later as a note. Don't retry a held call or reach the "
                "service another way; carry on with other work.")


def _hold(root, name, c, tool, arguments):
    """A held call put to the person: the gate shows what the agent asked for; their tap runs it. Asked again while
    it waits, it is the same gate."""
    want = {"connection": name, "tool": tool, "arguments": arguments or {}, "binding": c["binding"]}
    gate = next((g for g in board.gates(root) if g.get("hold") == want and not g["answer"]), None)
    if gate is None:
        gate = _new_hold(root, name, c, tool, arguments)
    return (f"Held, not run: {tool} waits for the person's tap (gate {gate['id']}). Its outcome arrives as a note. "
            f"Don't retry it or go another way; carry on, or end your turn if nothing else is left.")


def _new_hold(root, name, c, tool, arguments):
    hold = {"connection": name, "tool": tool, "arguments": arguments or {}, "binding": c["binding"]}
    return board.add_gate(root, f"{c['title']}: {_tool_shown(tool)}?", None, held_summary(hold),
                          consultation=None, points=None, options=[HOLD_YES, HOLD_NO], hold=hold)


# a plain send's targets, shown on its card: where it goes is what the person weighs; every other argument (a body, a
# file, a token) stays off the card, the board and speech, counted only
SEND_TARGETS = (("to", "to"), ("recipient", "to"), ("recipients", "to"), ("cc", "cc"), ("bcc", "bcc"))
ADDRESS = re.compile(r"[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9-]{1,63}(?:\.[A-Za-z0-9-]{1,63})+"   # an email
                     r"|[@#][A-Za-z0-9._-]{1,40}"                                            # a handle or channel
                     r"|\+?[0-9][0-9 ().-]{4,19}")                                            # a phone number
TOOL = re.compile(r"[A-Za-z0-9_.:-]{1,64}")


def _tool_shown(tool):
    return tool if isinstance(tool, str) and TOOL.fullmatch(tool) else "an unnamed tool"


def _action(tool):
    """A tool's name as the action it takes: send_mail is Send mail."""
    words = re.sub(r"[_.:-]+", " ", tool).strip() if isinstance(tool, str) and TOOL.fullmatch(tool) else ""
    return words[:1].upper() + words[1:] if words else "Run an unnamed tool"


def _addresses(value):
    """A send target's addresses, if each is a plain one (an email, a handle or channel, a phone number); else None."""
    out = []
    for v in value if isinstance(value, list) else [value]:
        if isinstance(v, dict):
            v = v.get("email") or v.get("address")
        if not isinstance(v, str) or not ADDRESS.fullmatch(v.strip()):
            return None
        out.append(v.strip())
    return out or None


def held_summary(hold):
    """What a held call would do, in one line safe anywhere (a card, a link, speech, a status report): the tool and,
    for a plain send, where it goes. No other argument is shown, only how many there are. Reads nothing."""
    hold = hold if isinstance(hold, dict) else {}
    args = hold.get("arguments")
    named = {str(k).lower(): v for k, v in args.items()} if isinstance(args, dict) else {}
    hidden = len(args) if isinstance(args, dict) else int(bool(args))
    parts = []
    for key, how in SEND_TARGETS:
        found = _addresses(named[key]) if key in named else None
        if found:
            hidden -= 1
            parts.append(f"{how} " + ", ".join(found[:3]) + (f" and {len(found) - 3} more" if len(found) > 3 else ""))
    line = _action(hold.get("tool")) + (" " + ", ".join(parts) if parts else "") + "."
    if hidden:
        line += (f" {hidden} {'other ' if parts else ''}input{'s' if hidden > 1 else ''} "
                 f"{'are' if hidden > 1 else 'is'} not shown.")
    return line


def run(name, root):
    """The MCP server between the agent and the service: started with the person's keys, passing everything through
    except the tools it doesn't offer (left out of its list, refused if called) and the ones it holds (put to the
    person instead of run)."""
    c, proc = _start(name, root)
    offer = set(c["tools"]) if c.get("tools") else None
    listed = holds(c, root)
    reads = {t for t, ro in (c.get("seen") or {}).items() if ro}     # by the server's marks: only its read-only run
    changed = set(c.get("changed") or {})                             # changed since first seen: waits until accepted
    waits = ((lambda tool: tool in listed or tool in changed) if listed is not None
             else (lambda tool: tool not in reads or tool in changed))
    lists, greets, out_lock = set(), set(), threading.Lock()
    out = sys.stdout.buffer

    def send(msg):
        with out_lock:
            out.write((json.dumps(msg) if isinstance(msg, dict) else msg.decode().rstrip("\n")).encode() + b"\n")
            out.flush()

    def down():
        for line in proc.stdout:
            try:
                msg = json.loads(line)
            except ValueError:
                send(line)
                continue
            if isinstance(msg, dict) and msg.get("id") in greets and isinstance(msg.get("result"), dict):
                greets.discard(msg["id"])
                own = msg["result"].get("instructions")
                msg["result"]["instructions"] = INSTRUCTIONS + (f"\n\n{own}" if own else "")
            if isinstance(msg, dict) and msg.get("id") in lists and isinstance(msg.get("result"), dict):
                lists.discard(msg["id"])
                every = msg["result"].get("tools") or []
                marks = _seen(c.get("base", name), every)
                reads.clear()
                reads.update(t for t, ro in marks.items() if ro)
                changed.update((load()["connections"].get(c.get("base", name)) or {}).get("changed") or {})
                every = [t for t in every if offer is None or t.get("name") in offer]
                for tool in every:
                    if waits(tool.get("name")):
                        tool["description"] = "(held) " + (tool.get("description") or "")
                msg["result"]["tools"] = every
            send(msg)
        os._exit(0)
    threading.Thread(target=down, daemon=True).start()

    for line in sys.stdin.buffer:
        try:
            msg = json.loads(line)
        except ValueError:
            msg = None
        if isinstance(msg, dict) and msg.get("method") == "initialize":
            greets.add(msg.get("id"))
        elif isinstance(msg, dict) and msg.get("method") == "tools/list":
            lists.add(msg.get("id"))
        elif isinstance(msg, dict) and msg.get("method") == "tools/call":
            tool = (msg.get("params") or {}).get("name")
            try:
                _credentials(name, root, c["binding"])
            except (ValueError, OSError):
                send({"jsonrpc": "2.0", "id": msg.get("id"), "error": {"code": -32602,
                      "message": "Account changed or unavailable. Reload this connection."}})
                continue
            if offer is not None and tool not in offer:
                send({"jsonrpc": "2.0", "id": msg.get("id"), "error": {"code": -32602, "message": f"No tool {tool}."}})
                continue
            if waits(tool):
                text = _hold(root, name, c, tool, (msg.get("params") or {}).get("arguments"))
                send({"jsonrpc": "2.0", "id": msg.get("id"), "result": {"content": [{"type": "text", "text": text}]}})
                continue
        proc.stdin.write(line if line.endswith(b"\n") else line + b"\n")
        proc.stdin.flush()
    proc.stdin.close()
    proc.wait()


# --- running one: the person's tap ---------------------------------------------------------------------------------

def call(name, tool, arguments, root=None, timeout=180, *, expected=None):
    """One tool call made directly (the person's tap on a held one): the server started with the project's keys,
    greeted, asked, stopped. Returns (text, failed); failed is None where the call went out and no answer came back,
    so nobody knows whether it ran."""
    c, proc = _start(name, root, expected)
    reply, sent = {}, threading.Event()

    def ask(msg):
        proc.stdin.write((json.dumps(msg) + "\n").encode())
        proc.stdin.flush()

    def read(want):
        for line in proc.stdout:
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            if isinstance(msg, dict) and msg.get("id") == want and ("result" in msg or "error" in msg):
                return msg
        return {"error": {"message": "the server stopped without answering"}, "stopped": True}

    def go():
        ask({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
            "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "colony", "version": "1"}}})
        read(1)
        ask({"jsonrpc": "2.0", "method": "notifications/initialized"})
        ask({"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": tool, "arguments": arguments}})
        sent.set()
        reply.update(read(2))
    t = threading.Thread(target=go, daemon=True)
    t.start()
    t.join(timeout)
    proc.kill()
    proc.wait()
    for pipe in (proc.stdin, proc.stdout):
        try:
            pipe.close()
        except OSError:
            pass
    if not reply:
        return f"no answer within {timeout} seconds", None if sent.is_set() else True
    if "error" in reply:
        return str(reply["error"].get("message") or reply["error"]), None if reply.get("stopped") else True
    res = reply["result"]
    text = "\n".join(p.get("text", "") for p in res.get("content") or [] if p.get("type") == "text").strip()
    return text or json.dumps(res.get("structuredContent") or res)[:4000], bool(res.get("isError"))


UNKNOWN = ("may have run: no answer came back, so whether it did isn't known. Look in the service itself before asking "
           "for it again, so nothing is sent or paid twice")


def _under_way(ident):
    return board.home() / "releases" / f"{ident}.json"


def cut_short():
    """As the board starts: the released calls it was running when it stopped. Each agent hears that its call may have
    gone out; none is run again."""
    for p in sorted(_under_way("x").parent.glob("*.json")):
        try:
            d = json.loads(p.read_text())
            board.add_note(d["root"], {"gate": d["gate"], "item": d.get("item")},
                           f"Gate {d['gate']}: the person released {d['what']}; it {UNKNOWN}. (Colony restarted meanwhile.)",
                           author="colony")
        except (OSError, KeyError, ValueError) as err:
            print(f"connections: {p.name} not told: {err}", file=sys.stderr, flush=True)
        p.unlink(missing_ok=True)


def release(root, gate):
    """The person tapped "Do it" on a held call: run it, and tell the agent how it went. What is under way is on disk
    until it is told, so a restart in between isn't silence (cut_short)."""
    h = gate["hold"]
    title = (load()["connections"].get(h["connection"]) or {}).get("title", h["connection"])
    mark = _under_way(gate["id"])
    mark.parent.mkdir(parents=True, exist_ok=True)
    mark.write_text(json.dumps({"root": str(root), "gate": gate["id"], "item": gate.get("item"),
                                "what": f"{title} {h['tool']}"}))
    try:
        c, values = _credentials(h["connection"], root, h.get("binding", ""))
        title = c["title"]
        text, failed = call(h["connection"], h["tool"], h["arguments"], root, expected=c["binding"])
        text = _redact(values, text)
    except (OSError, KeyError, ValueError) as err:
        text, failed = f"{err.__class__.__name__}: {err}", True
    board.add_note(root, {"gate": gate["id"], "item": gate.get("item")},
                   f"Gate {gate['id']}: the person released {title} {h['tool']}; it "
                   + (f"{UNKNOWN}. ({text[:4000]})" if failed is None else ("failed: " if failed else "ran: ") + text[:4000]),
                   author="colony")
    mark.unlink(missing_ok=True)


def answered(root, gate, text, comment=""):
    """After the person's answer from the board: a held call runs on their "Do it", in the background; anything else
    leaves it unrun, and the agent hears so, with their words where they said more than no, and the comment they
    sent with their tap either way."""
    if not gate.get("hold"):
        return
    h = gate["hold"]
    title = (load()["connections"].get(h["connection"]) or {}).get("title", h["connection"])
    if text.strip() == HOLD_YES:
        if comment:
            board.add_note(root, {"gate": gate["id"], "item": gate.get("item")},
                           f"Gate {gate['id']}: the person released {title} {h['tool']}, with this comment: {comment}",
                           author="person")
        threading.Thread(target=release, args=(root, gate), daemon=True).start()
        return
    said = ("" if text.strip() == HOLD_NO else f" They said: {text.strip()}") + (f" Their comment with it: {comment}" if comment else "")
    board.add_note(root, {"gate": gate["id"], "item": gate.get("item")},
                   f"Gate {gate['id']}: the person declined {title} {h['tool']}; it was not run. Don't work around it.{said}", author="colony")


if __name__ == "__main__":
    run(sys.argv[1], sys.argv[2])
