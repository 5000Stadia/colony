"""Hosted connection requests. Only display state lives with the board.

The account side owns the sign-in, the approved card and all pending actions.
Until a separate keeper can enforce project identity and independent approval, the board can check setup but cannot
grant access. A local stand-in exercises the same flow in tests.
"""
from dataclasses import dataclass
from functools import lru_cache
import hashlib
import json
from pathlib import Path
import secrets
import threading

from . import board, connections, hosted_directory, hosted_research, pictures
from .hosted_guides import BY_LISTING, GUIDES


@dataclass(frozen=True)
class Card:
    title: str
    scope: str
    field: str
    read: str
    write: str
    write_fields: tuple

    @property
    def endpoint(self):
        return GUIDES[self.title].endpoint


# Only the stand-in has callable tools. A guide or a registry match cannot add one.
CARDS = {
    "linear": Card("Linear", "Issue ID", "id", "get_issue", "save_issue", ("title", "description")),
    "google-calendar": Card("Google Calendar", "Calendar ID", "calendarId", "list_events",
                            "create_event", ("summary", "startTime", "endTime")),
}

TITLES = {connections.slug(t): t for t in GUIDES}
TITLES.update(jira="Atlassian", confluence="Atlassian")


def _match(name, index):
    title = BY_LISTING.get(name)
    evidence = index.get("evidence", {}).get(name, {})
    if title and evidence.get("endpoint") == GUIDES[title].endpoint:
        return title


PAGE_SIZE = 6


@lru_cache(maxsize=1)
def _catalogue(path, stamp):
    """Search a snapshot until the watcher atomically replaces it. Never cache searches."""
    index = hosted_directory.load(path)
    rows = [(name.partition("/")[2], domain, name, _match(name, index))
            for name, domain in index["entries"].items()]
    return sorted(rows), bool(index.get("since"))


def catalogue(query, start=0):
    """Only one page of local matches reaches the phone. Keep publisher names on unreviewed results."""
    e = board.e
    path = hosted_directory.path()
    try:
        rows, available = _catalogue(path, board.file_stamp(path))
    except OSError:
        rows, available = [], False
    reviewed = [(title, g.setup) for title, g in GUIDES.items()]
    term = query.strip().lower()
    slug = connections.slug(term)
    matches = [(title, detail, title, True) for title, detail in sorted(reviewed)
               if term in title.lower() or (slug and slug in connections.slug(title)) or TITLES.get(slug) == title]
    if term:
        other = []
        for row in rows:
            title, domain, name, _ = row
            if term in (title, domain, name) or slug == title:
                matches.append(row)
            elif term in name or term in domain or (slug and slug in title):
                other.append(row)
        matches.extend(other)
    else:
        matches.extend(rows)
    total = len(matches)
    if start < 0 or start >= total:
        start = 0
    end = min(start + PAGE_SIZE, total)
    out = []
    if not available:
        out.append("<small>The registry is unavailable. Only reviewed services are shown.</small>")
    if not total:
        return "".join(out) + "<span>No match. You can still check this name for your project.</span>"
    out.append(f"<small>{start + 1}–{end} of {total:,} · Choose a service</small>")
    for title, detail, value, checked in matches[start:end]:
        badge = "Setup reviewed" if checked else "Unverified listing"
        if checked and "/" in value:
            badge = f"Matches {checked} guide"
        out.append(f"<button type='button' class='service-choice' data-service='{e(value)}'>"
                   f"<b>{e(title)}</b><small class='{'checked' if checked else 'muted'}'>{badge}</small>"
                   f"<span>{e(detail)}</span></button>")
    out.append("<div class='service-pages'>")
    for offset, label in ((start - PAGE_SIZE, "Previous"), (end, "Next")):
        if 0 <= offset < total:
            out.append(f"<button type='button' data-start='{offset}'>{label}</button>")
    return "".join(out) + "</div>"


def _listing(name, index):
    domain = index["entries"].get(name)
    if not domain:
        return "This listing is unavailable in the local index. No access granted.", None
    evidence = index.get("evidence", {}).get(name, {})
    host = evidence.get("host", domain)
    version = evidence.get("version")
    where = host + (f" · version {version}" if version else "")
    if title := _match(name, index):
        return f"Registry listing at {where} matches the address in the {title} guide.", title
    return f"Unverified listing at {where}. Ownership and sign-in still need review. No access granted.", None


def _check(service, index):
    wanted = service.lower()
    if "/" in wanted:
        return _listing(wanted, index)
    if title := TITLES.get(connections.slug(service)):
        return f"{title} · Setup reviewed", title
    matches = [name for name, domain in index["entries"].items()
               if wanted in (domain, domain.split(".")[0], name.partition("/")[2])]
    if len(matches) == 1:
        return _listing(matches[0], index)
    if matches:
        return ("Several listings match. Choose the exact listing in Connections. "
                + ", ".join(sorted(matches)[:5]) + ". No access granted."), None
    return ("No reviewed hosted connection found. " +
            ("No matching publisher in the local index." if index.get("since")
             else "The registry index is not available yet.") + " No account was connected."), None


def lookup(service, index):
    return _check(service, index)[0]


# No account provider is started in the board process.
keeper = None


def request(root, service, reason=""):
    service, reason = service.strip(), reason.strip()
    if not str(root).strip():
        raise ValueError("Choose a project on this board.")
    # A full publisher/service identifier can exceed the free-text limit.
    if (not connections.slug(service) or len(reason) > 500 or
            (len(service) > 100 and service not in hosted_directory.load()["entries"])):
        raise ValueError("Give a service name up to 100 characters and a reason up to 500 characters.")
    project = str(Path(root).resolve())
    if Path(project) not in board.projects():
        raise ValueError("Choose a project on this board.")
    def add(data):
        rows = data.setdefault("requests", {})
        for key, row in rows.items():
            if (row["project"] == project and row["service"].casefold() == service.casefold()
                    and row["reason"] == reason):
                return key
        key = secrets.token_hex(12)
        rows[key] = dict(project=project, service=service, reason=reason, state="queued")
        return key
    return connections.change(add)


def requests():
    return connections.load().get("requests", {})


def prepare():
    """Resolve locally on arrival and after a directory replacement. Never touch an approval."""
    rows = requests()
    if not rows:
        return
    path = hosted_directory.path()
    try:
        stamp = list(board.file_stamp(path))
    except OSError:
        stamp = []
    pending = {k: r for k, r in rows.items() if r["state"] == "queued" or
               (r["state"] == "result" and not r.get("scope") and r.get("snapshot") != stamp)}
    if pending:
        services = connections.services()
        index = hosted_directory.load(path)
        changes = {}
        for key, row in pending.items():
            service = row["service"]
            slug = connections.slug(service)
            existing = services.get(slug) if "/" not in service else None
            if not existing and "/" not in service and slug in CARDS and row["state"] == "queued":
                changes[key] = dict(card=slug, state="review" if keeper else "setup")
                continue
            result, guide = _check(service, index)
            if existing:
                result = (f"{existing['title']} is already listed. Check this project's "
                          "Connections for its access and sign-in settings.")
            changes[key] = dict(state="result", result=result, guide=guide, snapshot=stamp,
                                known=bool(existing or guide))

        def save(data):
            for key, fields in changes.items():
                if data.get("requests", {}).get(key) == pending[key]:
                    data["requests"][key].update(fields)
        connections.change(save)
    hosted_research.start(rows)


def inbox():
    return [(f"{board.name_of(Path(r['project']))} · {r['service']}", "/connections#request-" + key,
             ("hosted", key)) for key, r in requests().items() if r["state"] not in ("queued", "active")]


def _update(key, before, **fields):
    def save(data):
        row = data["requests"].get(key)
        if row != before:
            raise ValueError("This request changed. Open it again.")
        row.update(fields)
    connections.change(save)


def decide(key, action, ticket="", scope="", public_name=""):
    row = requests()[key]
    if action == "dismiss":
        if keeper:
            keeper.revoke(key)
        connections.change(lambda d: d["requests"].pop(key, None))
        return
    if action == "research" and row["state"] == "result" and not (
            row.get("scope") or row.get("known") or row.get("searching") or row.get("findings")):
        if not hosted_research.PUBLIC_NAME.fullmatch(public_name.strip()):
            raise ValueError("Enter just a public service name, up to 80 characters.")
        _update(key, row, searching=public_name.strip())
        return
    if not keeper or Path(row["project"]) not in board.projects():
        raise ValueError("This connection is unavailable.")
    if action == "grant" and row["state"] == "review":
        keeper.grant(key, row["project"], row["card"], scope.strip(), ticket)
        _update(key, row, state="active", scope=scope.strip())
    elif action in ("run", "decline") and row["state"] == "held" and ticket == row["ticket"]:
        try:
            keeper.finish(key, ticket, action == "run")
        except Changed:
            _update(key, row, state="review", changed=True)
            return
        _update(key, row, state="result", result="Action completed." if action == "run" else "Action declined.")
    elif action == "ack" and row["state"] == "result" and row.get("scope"):
        _update(key, row, state="active")
    else:
        raise ValueError("This action is no longer available.")


def invoke(root, key, tool, arguments):
    row = requests()[key]
    project = str(Path(root).resolve())
    if (not keeper or row["state"] != "active" or project != row["project"]
            or Path(project) not in board.projects()):
        raise ValueError("This project has no active grant for the request.")
    try:
        result, ticket = keeper.call(key, project, tool, arguments)
    except Changed:
        _update(key, row, state="review", changed=True)
        raise
    if ticket:
        _update(key, row, state="held", ticket=ticket)
        return "Waiting for your approval in From colony."
    return result


class Changed(ValueError):
    """The service changed what the person approved."""


class Keeper:
    """Account-side policy exercised with an isolated service. No secrets, tools
    or approvals are reconstructed from the board's copy of a request."""
    def __init__(self, service):
        self.service = service
        self.grants = {}
        self.pending = {}
        self.lock = threading.RLock()

    def review(self, name):
        card = CARDS[name]
        if not self.service.supports(card.endpoint):
            raise ValueError("Sign-in is unavailable.")
        tools = self.service.tools(card.endpoint)
        names = [t["name"] for t in tools]
        if not {card.read, card.write} <= set(names) or len(set(names)) != len(names):
            raise Changed("The expected tools are unavailable.")
        encoded = json.dumps([vars(card), vars(GUIDES[card.title]), sorted(tools, key=lambda t: t["name"])], sort_keys=True)
        return hashlib.sha256(encoded.encode()).hexdigest()

    def grant(self, key, project, name, scope, revision):
        if not scope or len(scope) > 200:
            raise ValueError("Choose the part this project can use.")
        with self.lock:
            if self.review(name) != revision:
                raise Changed("The tools changed. Review the connection again.")
            account = self.service.sign_in(CARDS[name].endpoint)
            if not account:
                raise ValueError("Sign-in did not finish.")
            self.revoke(key)
            self.grants[key] = (project, name, scope, revision, account)

    def revoke(self, key):
        with self.lock:
            self.grants.pop(key, None)
            self.pending.pop(key, None)

    def _checked(self, key):
        project, name, scope, revision, account = self.grants[key]
        try:
            if self.review(name) != revision:
                raise Changed("The service changed. A new approval is required.")
        except Changed:
            self.revoke(key)
            raise
        return project, CARDS[name], scope, account

    def call(self, key, project, tool, arguments):
        with self.lock:
            owner, card, scope, account = self._checked(key)
            if owner != project or not isinstance(arguments, dict) or arguments.get(card.field) != scope:
                raise ValueError("Outside this project's grant.")
            if tool == card.read and set(arguments) == {card.field}:
                return self.service.call(account, tool, arguments), None
            if (tool != card.write or set(arguments) - {card.field, *card.write_fields}
                    or len(arguments) < 2 or not all(isinstance(v, str) for v in arguments.values())):
                raise ValueError("This action is outside the reviewed card.")
            if key in self.pending:
                raise ValueError("An action already waits for your approval.")
            ticket = secrets.token_hex(16)
            self.pending[key] = (ticket, tool, dict(arguments))
            return None, ticket

    def describe(self, key, ticket):
        with self.lock:
            wanted, tool, arguments = self.pending[key]
            if wanted != ticket:
                raise ValueError("This action changed.")
            return tool, dict(arguments)

    def finish(self, key, ticket, run):
        with self.lock:
            tool, args = self.describe(key, ticket)
            if run:
                _, _, _, account = self._checked(key)
            del self.pending[key]  # consume before sending, even if the reply is lost
            if run:
                self.service.call(account, tool, args)


def panel(projects):
    e = board.e
    options = "".join(f"<option value='{e(p)}'>{e(board.name_of(p))}</option>" for p in projects)
    fields = ("<div class='service-bar'><label for='service-name'>Service</label>"
              "<button type='button' id='service-browse' aria-controls='service-results' "
              "aria-expanded='false' hidden>Browse</button></div>"
              "<input required id='service-name' name='service' autocomplete='off' maxlength='100' "
              "placeholder='Search or enter any service'>"
              "<div id='service-results' aria-live='polite' hidden></div>"
              "<label>Project <select name='project' required><option value=''>Choose a project</option>"
              + options + "</select></label>"
              "<label>What does the project need? <input name='reason' maxlength='500' "
              "placeholder='Leave out passwords and keys'></label>")
    out = ["<section class='card' id='service-check'><h2>Check a service</h2>"
           "<p>Search the local catalogue or enter a name. Checking setup grants no access. "
           "Results appear in <a href='/inbox?tab=colony'>From colony</a>.</p>",
           board._conn_form("request", fields, "/connections#requests", "Check setup") + SEARCH if projects else
           "<p>Add a project first.</p>", "</section><div id='requests'>"]
    out.extend(render(key, row, "/connections#requests") for key, row in requests().items())
    return "".join(out) + "</div>"


def _details(publisher, source, setup, reads, approvals, *, reviewed=False):
    e = board.e
    evidence = (f"<a href='{e(source)}' rel='noreferrer'>{e(publisher)}’s setup guide</a>" if reviewed
                else f"{e(publisher)} · {e(source)}")
    return (f"<p>{evidence}</p><p><b>Setup</b> · {e(setup)}<br>"
            f"<b>Possible reads</b> · {e(reads)}<br>"
            f"<b>Would need approval</b> · {e(approvals)}</p>")


def _guide(title):
    g = GUIDES[title]
    return _details(g.publisher, g.source, g.setup, g.reads, g.approvals, reviewed=True)


def render(key, row, back):
    e = board.e
    def button(action, title, fields="", **hidden):
        return board._conn_form("hosted", fields, back, title, request=key, action=action, **hidden)

    state = row["state"]
    card = CARDS.get(row.get("card"))
    root = Path(row["project"])
    out = [f"<div id='request-{e(key)}' class='card inown service-result'{pictures.tint(root)}>"
           + pictures.heading(root, f"<b>{e(row['service'])}</b>")]
    if row["reason"]:
        out.append(f"<p>{e(row['reason'])}</p>")
    if state == "queued":
        out.append("<p>Checking setup…</p>")
    elif state == "result":
        out.append(f"<p>{e(row['result'])}</p>")
        if row.get("guide") in GUIDES:
            out.append(_guide(row["guide"]) + "<p>Hosted access is off.</p>")
        if row.get("searching"):
            out.append(f"<p>Checking public documentation for {e(row['searching'])}…</p>")
        elif row.get("findings"):
            out.append(f"<p><b>Unverified web findings · {e(row['searched'])}</b></p>")
            out.append(_details(**row["findings"]) + "<p>No access granted.</p>")
        elif not row.get("scope") and not row.get("known"):
            if row.get("searched"):
                out.append(f"<p>Couldn’t confirm public documentation for {e(row['searched'])}.</p>")
            out.append("<p>Setup, reads and approvals are unverified. This result updates when the directory changes.</p>"
                       "<details><summary>Look up public documentation</summary>"
                       "<p>Only the public name you enter below goes to web research. "
                       "Your project and original request stay here. Leave out private details.</p>"
                       + button("research", "Research public name",
                                "<label>Public service name <input required name='public_name' maxlength='80' "
                                "autocomplete='off'></label>") + "</details>")
    elif card:
        out.append(_guide(card.title) +
                   f"<details><summary>Server and tools</summary><p>{e(card.endpoint)}</p>"
                   f"<p>Read · <code>{e(card.read)}</code><br>Ask first · <code>{e(card.write)}</code></p></details>")
        if state == "setup" or not keeper:
            out.append("<p>Access is off. Hosted sign-in isn’t available yet.</p>"
                       "<details><summary>Installation check</summary><code>colony doctor --hosted</code></details>")
        elif state == "active":
            out.append(f"<p>Connected · {e(row['scope'])}</p>")
        else:
            try:
                if state == "review":
                    if row.get("changed"):
                        out.append("<p class='warn'>The tools changed. Access stopped and any pending action was cancelled.</p>")
                    revision = keeper.review(row["card"])
                    out.append(button("grant", "Sign in and allow access",
                                      f"<label>{e(card.scope)} <input name='scope' required maxlength='200'></label>",
                                      ticket=revision))
                elif state == "held":
                    tool, args = keeper.describe(key, row["ticket"])
                    out.append(f"<p>Run {e(tool)}?</p><pre style='white-space:pre-wrap'>{e(json.dumps(args, indent=2))}</pre>")
                    out.extend(button(a, title, ticket=row["ticket"]) for a, title in (("run", "Run once"), ("decline", "Decline")))
            except (KeyError, ValueError, OSError):
                out.append("<p>Couldn’t verify this connection. Access is unavailable.</p>")
    if state == "result" and row.get("scope"):
        out.append(button("ack", "Done"))
    out.append(button("dismiss", "Disconnect" if row.get("scope") else "Dismiss"))
    return "".join(out) + "</div>"


SEARCH = """
<script>
(() => {
  const input = document.querySelector('#service-name'), results = document.querySelector('#service-results');
  const browse = document.querySelector('#service-browse');
  let revision = 0, timer;
  function reset(open) {
    clearTimeout(timer);
    revision++;
    results.replaceChildren();
    results.hidden = !open;
    browse.textContent = open ? 'Close' : 'Browse';
    browse.setAttribute('aria-expanded', String(open));
  }
  async function search(start, focus) {
    const id = revision;
    try {
      const url = '/connections/search?' + new URLSearchParams({q:input.value, start});
      const r = await fetch(url);
      if (!r.ok) throw Error();
      const body = await r.text();
      if (id !== revision) return;
      results.innerHTML = body;
      if (focus) results.querySelector('.service-choice')?.focus();
    } catch {
      if (id === revision) results.textContent = 'Search unavailable. You can still check a service by name.';
    }
  }
  browse.hidden = false;
  browse.onclick = () => {
    reset(results.hidden);
    if (!results.hidden) search(0, false);
  };
  input.oninput = () => {
    reset(!!input.value.trim());
    if (!results.hidden) timer = setTimeout(() => search(0, false), 180);
  };
  input.onkeydown = e => {
    if (e.key === 'Escape') reset(false);
  };
  results.onclick = e => {
    const button = e.target.closest('button');
    if (!button) return;
    if (button.dataset.service) {
      input.value = button.dataset.service;
      reset(true);
      const preview = document.createElement('div');
      preview.className = 'service-choice';
      preview.append(...button.childNodes);
      results.append(preview);
      input.form.elements.project.focus();
    } else {
      reset(true);
      search(button.dataset.start, true);
    }
  };
})();
</script>
"""
