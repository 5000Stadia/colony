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

from . import board, connections, hosted_directory


@dataclass(frozen=True)
class Card:
    title: str
    publisher: str
    endpoint: str
    guide: str
    setup: str
    scope: str
    field: str
    read: str
    write: str
    write_fields: tuple
    access: str


CARDS = {
    "linear": Card("Linear", "Linear", "https://mcp.linear.app/mcp", "https://linear.app/docs/mcp",
                   "Sign in with Linear", "Issue ID", "id", "get_issue", "save_issue", ("title", "description"),
                   "Read one issue. Each edit needs your approval."),
    "google-calendar": Card("Google Calendar", "Google", "https://calendarmcp.googleapis.com/mcp/v1",
                            "https://developers.google.com/workspace/calendar/api/guides/configure-mcp-server",
                            "Set up a Google Cloud client and sign in with Google", "Calendar ID", "calendarId",
                            "list_events", "create_event", ("summary", "startTime", "endTime"),
                            "List events on one calendar. Creating an event needs your approval."),
}

# Documented by the vendors, distinct from the unreviewed registry index.
# These have setup information only. No tools are granted by a listing.
SETUP = {
    "Gmail": ("gmailmcp.googleapis.com", "Google Cloud client"),
    "Google Drive": ("drivemcp.googleapis.com", "Google Cloud client"),
    "GitHub": ("api.githubcopilot.com", "GitHub App or OAuth App"),
    "Notion": ("mcp.notion.com", "Notion sign-in"),
    "Slack": ("mcp.slack.com", "registered Slack app and workspace approval"),
    "Atlassian": ("mcp.atlassian.com", "eligible Atlassian Cloud account"),
    "Stripe": ("mcp.stripe.com", "Stripe sign-in"),
    "WordPress.com": ("public-api.wordpress.com", "WordPress.com account with site tools enabled"),
    "Webflow": ("mcp.webflow.com", "Webflow sign-in"),
    "Netlify": ("mcp.netlify.com", "Netlify sign-in"),
    "Vercel": ("mcp.vercel.com", "Vercel sign-in"),
    "Cloudflare": ("mcp.cloudflare.com", "Cloudflare sign-in"),
}


PAGE_SIZE = 6


@lru_cache(maxsize=1)
def _catalogue(path, stamp):
    """Search a snapshot until the watcher atomically replaces it. Never cache searches."""
    index = hosted_directory.load(path)
    rows = [(name.partition("/")[2], domain, name, False) for name, domain in index["entries"].items()]
    return sorted(rows), bool(index.get("since"))


def catalogue(query, start=0):
    """Only one page of local matches reaches the phone. Keep publisher names on unreviewed results."""
    e = board.e
    path = hosted_directory.path()
    try:
        rows, available = _catalogue(path, board.file_stamp(path))
    except OSError:
        rows, available = [], False
    reviewed = [(c.title, c.setup) for c in CARDS.values()]
    reviewed.extend((title, f"Requires {setup}") for title, (_, setup) in SETUP.items())
    term = query.strip().lower()
    slug = connections.slug(term)
    matches = [(title, detail, title, True) for title, detail in sorted(reviewed)
               if term in title.lower() or (slug and slug in connections.slug(title))]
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
        out.append(f"<button type='button' class='service-choice' data-service='{e(value)}'>"
                   f"<b>{e(title)}</b><small class='{'checked' if checked else 'muted'}'>{badge}</small>"
                   f"<span>{e(detail)}</span></button>")
    out.append("<div class='service-pages'>")
    for offset, label in ((start - PAGE_SIZE, "Previous"), (end, "Next")):
        if 0 <= offset < total:
            out.append(f"<button type='button' data-start='{offset}'>{label}</button>")
    return "".join(out) + "</div>"


def lookup(service, index):
    wanted = service.lower()
    if "/" in wanted:
        domain = index["entries"].get(wanted)
        if domain:
            return f"Unverified listing at {domain}. Ownership and sign-in still need review. No access granted."
        return "This listing is unavailable in the local index. No access granted."
    for title, (domain, setup) in SETUP.items():
        if connections.slug(service) == connections.slug(title):
            return f"{title} offers a hosted service at {domain}. Setup requires {setup}. Access is off."
    matches = {domain for name, domain in index["entries"].items()
               if wanted in (name, domain, domain.split(".")[0], name.partition("/")[2])}
    if matches:
        return ("Registry matches by publisher domain: " + ", ".join(sorted(matches)[:5])
                + ". Ownership and sign-in still need review. No access granted.")
    return ("No reviewed hosted connection found. " +
            ("No matching publisher in the local index." if index.get("since") else "The registry index is not available yet.")
            + " No account was connected.")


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
    """The watcher resolves requests locally. Never send a project's text to a directory."""
    pending = {k: r for k, r in requests().items() if r["state"] == "queued"}
    if not pending:
        return
    services = connections.services()
    index = hosted_directory.load()
    def save(data):
        for key, row in pending.items():
            if data.get("requests", {}).get(key) != row:
                continue
            slug = connections.slug(row["service"])
            existing = services.get(slug)
            if "/" in row["service"]:
                row.update(state="result", result=lookup(row["service"], index))
            elif existing:
                row.update(state="result", result=f"{existing['title']} is already listed. Check this project's "
                           "Connections for its access and sign-in settings.")
            elif slug in CARDS:
                row.update(card=slug, state="review" if keeper else "setup")
            else:
                row.update(state="result", result=lookup(row["service"], index))
            data["requests"][key] = row
    connections.change(save)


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


def decide(key, action, ticket="", scope=""):
    row = requests()[key]
    if action == "dismiss":
        if keeper:
            keeper.revoke(key)
        connections.change(lambda d: d["requests"].pop(key, None))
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
        encoded = json.dumps([vars(card), sorted(tools, key=lambda t: t["name"])], sort_keys=True)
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


def render(key, row, back):
    e = board.e
    def button(action, title, fields="", **hidden):
        return board._conn_form("hosted", fields, back, title, request=key, action=action, **hidden)

    state = row["state"]
    card = CARDS.get(row.get("card"))
    out = [f"<div id='request-{e(key)}' class='card inown' style='overflow-wrap:anywhere'>"
           f"<b>{e(board.name_of(Path(row['project'])))} · {e(row['service'])}</b>"]
    if row["reason"]:
        out.append(f"<p>{e(row['reason'])}</p>")
    if state == "queued":
        out.append("<p>Checking setup…</p>")
    elif state == "result":
        out.append(f"<p>{e(row['result'])}</p>")
    elif card:
        out.append(f"<p>{e(card.setup)}. <a href='{e(card.guide)}'>{e(card.publisher)}’s setup guide</a></p>"
                   f"<p>Proposed access · {e(card.access)}</p>"
                   f"<details><summary>Server and tools</summary><p>{e(card.endpoint)}</p>"
                   f"<p>Read · <code>{e(card.read)}</code><br>Ask first · <code>{e(card.write)}</code></p></details>")
        if state == "setup" or not keeper:
            out.append("<p>Access is off. Hosted sign-ins need a service your agents cannot administer. "
                       "Check the machine with <code>colony doctor --hosted</code>.</p>")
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
