"""Local discovery index. Registry data can suggest a candidate, never a grant.

Only fetch the public index, never a URL from a listing. Match a hosted
endpoint to its publisher's DNS namespace. This alone cannot establish that
the publisher represents the service claimed in a title.
"""
from datetime import datetime, timezone
import json
import re
import threading
import urllib.parse
import urllib.request

from . import board
from .hosted_guides import BY_LISTING, GUIDES

REGISTRY = "https://registry.modelcontextprotocol.io/v0.1/servers"
OFFICIAL = "io.modelcontextprotocol.registry/official"
_refresh = threading.Lock()


def path():
    return board.home() / "hosted-directory.json"


def load(dest=None):
    try:
        return json.loads((dest or path()).read_text())
    except (OSError, ValueError):
        return {"entries": {}}


def candidate(server):
    """Keep just the observed host, version and an exact guide match, never remote instructions."""
    namespace, _, service = server["name"].lower().partition("/")
    if (namespace.startswith(("io.github.", "com.gitlab.")) or "." not in namespace
            or not re.fullmatch(r"[a-z][a-z0-9-]*(?:\.[a-z0-9][a-z0-9-]*)+", namespace)
            or not re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,99}", service)):
        return None
    domain = ".".join(reversed(namespace.split(".")))
    title = BY_LISTING.get(server["name"])
    version = server.get("version", "")
    if not isinstance(version, str) or not re.fullmatch(r"[0-9a-zA-Z._+-]{1,64}", version):
        version = ""
    evidence = None
    for remote in server.get("remotes") or []:
        if remote.get("type") != "streamable-http":
            continue
        try:
            url = urllib.parse.urlsplit(remote["url"])
        except (ValueError, KeyError):
            continue
        if (url.scheme == "https" and re.fullmatch(r"[a-z0-9.-]+", url.netloc.lower())
                and (url.hostname == domain or url.hostname.endswith("." + domain))):
            if evidence is None:
                evidence = dict(host=url.hostname, version=version)
            if title and remote["url"] == GUIDES[title].endpoint:
                evidence.update(host=url.hostname, endpoint=remote["url"])
                break
    if evidence:
        return domain, evidence


def page(params):
    request = urllib.request.Request(REGISTRY + "?" + urllib.parse.urlencode(params),
                                     headers={"User-Agent": "colony-connection-directory"})
    with urllib.request.urlopen(request, timeout=25) as response:
        raw = response.read(8_000_001)
    if len(raw) > 8_000_000:
        raise ValueError("Unexpected registry page size.")
    return json.loads(raw)


def refresh(fetch=page, dest=None):
    """Advance the watermark only after every page. An interrupted pass leaves the old index intact."""
    dest = dest or path()
    before = load(dest)
    started = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    params = {"version": "latest", "limit": 100}
    if before.get("since") and "evidence" in before:
        params["updated_since"] = before["since"]
    # Rebuild an older domain-only index once. Keep it available until the last page.
    entries = before["entries"] if "updated_since" in params else {}
    evidence = before.get("evidence", {}) if "updated_since" in params else {}
    seen = set()
    while True:
        batch = fetch(dict(params))
        for record in batch["servers"]:
            server = record["server"]
            name = server["name"].lower()
            status = record["_meta"][OFFICIAL]["status"]
            match = candidate(server) if status == "active" else None
            if match:
                entries[name], evidence[name] = match
            else:
                entries.pop(name, None)
                evidence.pop(name, None)
        cursor = batch["metadata"].get("nextCursor")
        if not cursor:
            break
        if cursor in seen or len(seen) > 5000:
            raise ValueError("The registry did not finish paging.")
        seen.add(cursor)
        params["cursor"] = cursor
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(".tmp")
    tmp.write_text(json.dumps(dict(since=started, entries=entries, evidence=evidence), sort_keys=True))
    tmp.replace(dest)
    return len(entries)


def start():
    """Run apart from the watcher's daily updates, including when the model feed is off."""
    dest = path()
    def update():
        try:
            refresh(dest=dest)
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            pass  # leave the previous copy and retry from its watermark on the next pass
        finally:
            _refresh.release()
    if _refresh.acquire(blocking=False):
        threading.Thread(target=update, daemon=True).start()
