"""A project's Workspace on the board (R379): the Clipboard (what is in play) and the Library (what is kept), one tab
with a switch; what was shown, the one Archive for both, and what is new to see in the Inbox. The Clipboard's own
rules are clipboard.py's, the Library's pins.py's: here is how they look, and what a tap on them does.

The Clipboard side is one fragment, made again after every act and whenever the agent changes something; the page's
script (static/workspace-page.js) keeps what is open and what is typed through it.
"""
import hashlib
import re
from functools import lru_cache
from importlib.resources import files
from pathlib import Path

from . import board, clipboard, pictures, pins, showcase
from .clipboard import LIMITS

VIEWS = ("workspace", "library", "showcase", "archive")     # all under the one tab
SEEN_FOR = 14 * 86400                                       # a showing older than this is no longer news in the Inbox
e = board.e

ICONS = {
    "clipboard": "<rect x='5' y='5' width='14' height='16' rx='2'/><path d='M9 3h6v4H9zM9 12h6m-6 4h4'/>",
    "library": "<path d='M4 4v16m5 0V4m5 16V4m2 1 5 14'/>",
    "add": "<path d='M12 5v14M5 12h14'/>",
    "file": "<path d='M6 3h8l4 4v14H6zM14 3v4h4M9 12h6m-6 4h6'/>",
    "said": "<path d='M4 5h16v11H10l-4 4v-4H4z'/>",
    "needs": "<path d='M20.5 11.5a8.5 8.5 0 0 1-12.4 7.55L3.5 20.5l1.45-4.6A8.5 8.5 0 1 1 20.5 11.5z'/><path d='M9.8 9.3a2.3 2.3 0 1 1 3.2 2.2c-.7.3-1 .8-1 1.5m0 2.6v.1'/>",
    "go": "<path d='m9 5 7 7-7 7'/>",
    "back": "<path d='m15 5-7 7 7 7'/>",
    "edit": "<path d='m4 20 1-5L16 4l4 4L9 19z'/>",
    "idea": "<path d='M9 18h6m-5 3h4M12 3a6 6 0 0 0-3.5 10.9c.5.4.5 1 .5 1.6h6c0-.6 0-1.2.5-1.6A6 6 0 0 0 12 3z'/>",
    "hidden": "<path d='M3 3l18 18M10 6.2A10 10 0 0 1 21 12a14 14 0 0 1-2.6 3.3M6.5 7.7A14 14 0 0 0 3 12a10 10 0 0 0 12.5 5.3'/>",
    "archive": "<path d='M4 8h16v12H4zM3 4h18v4H3zM10 12h4'/>",
    "shown": "<rect x='3' y='4' width='18' height='16' rx='2'/><path d='m4 17 5-5 4 4 3-3 4 4'/>",
    "pin": "<path d='M9 3h6l-1 6 4 4H6l4-4zM12 13v8'/>",
    "link": "<path d='M10 14a4 4 0 0 0 6 0l3-3a4 4 0 0 0-6-6l-1 1M14 10a4 4 0 0 0-6 0l-3 3a4 4 0 0 0 6 6l1-1'/>",
    "whole": "<path d='M14 4h6v6m0-6-9 9M10 5H5v14h14v-5'/>",
    "shut": "<path d='M6 6l12 12M18 6 6 18'/>",
}


def icon(name, size=18):
    return (f"<svg class='wsi' viewBox='0 0 24 24' width='{size}' height='{size}' fill='none' stroke='currentColor' stroke-width='1.8' "
            f"stroke-linecap='round' stroke-linejoin='round' aria-hidden='true'>{ICONS[name]}</svg>")


@lru_cache(maxsize=1)
def version():
    return hashlib.sha256(files("colony").joinpath("static", "workspace-page.js").read_bytes()).hexdigest()[:12]


# ---------------------------------------------------------------- the tab, and the switch under it

def listed(root):
    """What the project has on its clipboard, or None where the file can't be read: a page still opens then."""
    try:
        return clipboard.load(root)
    except ValueError:
        return None


def home(root):
    """Where the Workspace tab lands: the Clipboard where it holds anything, an idea included, else the Library."""
    d = listed(root)
    return "workspace" if d is None or d["items"] else "library"


def unread(root):
    """Something new in the Library or among what was shown: the tab's mark."""
    return (board.entry_activity(root, "library", pins.announced(root))
            or board.showcase_activity(root, False)[1])


def bar(root, view):
    side = "clipboard" if view == "workspace" else "library" if view in ("library", "showcase") else ""
    url = board.project_url(root)
    new = "<span class='tabmark' role='img' aria-label='New in Library'></span>" if side != "library" and unread(root) else ""
    tab = lambda name, label, v, mark="": (f"<a href='{url}&amp;view={v}'{' aria-current=page' if side == name else ''}>{icon(name)}"
                                          f"<span>{label}</span>{mark}</a>")
    add = (f"<button type='button' class='wsadd' data-add aria-expanded='false' aria-controls='clipadd'>{icon('add')}Add</button>" if side == "clipboard"
           else f"<a class='wsadd' href='/pins/add?{board.project_query(root)}'>{icon('add')}Add</a>" if view == "library" else "")
    return (f"<div class='wsbar'><div class='wsswitch' role='group' aria-label='Workspace'>{tab('clipboard', 'Clipboard', 'workspace')}"
            f"{tab('library', 'Library', 'library', new)}</div>{add}</div>")


def foot(root):
    n = len(archived(root))
    return f"<p class='wsfoot'><a href='{board.project_url(root)}&amp;view=archive'>{icon('archive')}Archive <span class='wsn'>{n}</span></a></p>" if n else ""


def find(label):
    return f"<input type='search' class='wsfind' placeholder='{label}' aria-label='{label}' autocomplete='off'>"


NO_MATCH = "<p class='muted wsnone' hidden>Nothing here matches.</p>"


def script(root, side=False):
    """The page's script, and on the Clipboard side what keeps it current."""
    start = f"colonyWorkspace(document.querySelector('.wspace')"
    if side:
        start += f", '/clip?{board.project_query(root)}', keepCurrent"
    return (f"<script src='/static/workspace-page.js?v={version()}'></script>"
            f"<script>{board.KEEP_CURRENT if side else ''}{start});</script>")


def page(pid, root, view, *, q="", lib="", new_entries=()):
    """The whole of one view, under the project's header."""
    if view == "archive":
        body, split = archive_html(pid, root), False
    elif view == "showcase":
        body = (f"<p class='wsback'><a href='{board.project_url(root)}&amp;view=library'>{icon('back')}Library</a></p>"
                + board.showcase_html(pid, root, new_entries=new_entries))
        split = False
    elif view == "library":
        body, split = (library_head(root) + board.library_html(pid, root, q, new_entries=new_entries, lib=lib) + library_found(root)
                       + foot(root)), True
    else:
        body, split = add_form(pid) + f"<div id='clipside'>{side_html(pid, root)}</div>", True
    pane = (f"<section class='wspane' aria-label='Open file'><div class='wsopen'>"
            f"<div class='wspanehead'><b></b><a class='wswhole' target='_blank' rel='noopener'>{icon('whole')}Open it whole</a>"
            f"<button type='button' class='wsshut quiet' aria-label='Close the file' title='Close'>{icon('shut')}</button></div>"
            "<iframe title='The open file'></iframe></div></section>") if split else ""
    return (f"<div class='wspace{' split' if split else ''}' data-view='{view}' data-project='{e(Path(root).name)}' data-name='{e(board.name_of(root))}'>"
            f"<div class='wslist'>{bar(root, view)}{body}</div>{pane}</div>" + script(root, view == "workspace"))


# ---------------------------------------------------------------- the Clipboard side

def file_link(pid, root, x, clip=True):
    """An item's file: (address, in a tab of its own), carrying that it was opened from here; None if it left."""
    from . import opener
    link = x.get("link") or ""
    if not link:
        return None
    if re.match(r"https?://", link, re.I):
        return opener.address(pid, link), True
    rel, mark, place = link.partition("#")
    if pins.inside(root, link) and pins.inside(root, link).exists():     # a name can hold a hash itself
        rel, mark, place = link, "", ""
    got = opener._viewer(opener.link(pid, root, rel), rel)
    return (got[0] + ("&from=clip" if clip else "") + mark + place, got[1]) if got else None


def day_of(c):
    return board.on_day(c["at"]) if c.get("at") else c.get("day", "")


def said_html(root, x):
    """An item's comments, oldest first: whose each is, and when."""
    return "".join(f"<div class='clipsaid{' mine' if c['by'] == 'person' else ''}'><small>{'You' if c['by'] == 'person' else e(board.name_of(root))}"
                   f"{' · ' + e(day_of(c)) if day_of(c) else ''}</small>{e(c['text'])}</div>"
                   for c in x.get("comments") or ())


def unanswered(x):
    c = [c for c in x.get("comments") or () if not c.get("edit")]
    return bool(c) and c[-1]["by"] == "person"


def sends(first="Save"):
    return (f"<div class='cliprow'><button class='p'>{first}</button><button name='now' value='1'>{first} and tell it now</button></div>")


def form(pid, x, what, inside, cls=""):
    return (f"<form class='clipform{' ' + cls if cls else ''}' method='post' action='/clip'><input type='hidden' name='p' value='{pid}'>"
            f"<input type='hidden' name='id' value='{e(x['id'])}'><input type='hidden' name='what' value='{what}'>{inside}"
            "<p class='clipfault' role='alert' hidden></p></form>")


def box(name, label, value="", limit=8000, seen=False):
    """A box to write in, its label above it (seen) or in it."""
    if seen:
        return f"<label>{label}<textarea name='{name}' maxlength='{limit}'>{e(value)}</textarea></label>"
    return f"<textarea name='{name}' maxlength='{limit}' placeholder='{label}' aria-label='{label}'>{e(value)}</textarea>"


def panel(name, inside):
    return f"<div class='clippanel' data-panel='{name}' hidden>{inside}</div>"


CANCEL = "<button type='button' class='quiet' data-cancel>Cancel</button></div>"


def with_cancel(rows):
    return rows.removesuffix("</div>") + CANCEL


def question(pid, root, x, gate):
    """What the item asks, with its answers to tap; words in the box go with whichever is tapped."""
    options = list(dict.fromkeys(o for o in [gate.get("recommended"), *(gate.get("options") or ())] if o))
    report, says = board.choice_words(gate, root)               # the same taps as in the Inbox, what was weighed included
    taps = "".join(f"<button name='option' value='{e(o)}' class='choice{' rec' if o == gate.get('recommended') else ''}'>"
                   + ("<span class='tag'>Recommended</span>" if o == gate.get("recommended") else "") + says(o) + "</button>" for o in options)
    why = gate.get("why") if gate.get("why") != x.get("line") else ""
    asks = f"<p class='clipask'>{e(gate['question'])}</p>" + (f"<p class='clipwhy'>{e(why)}</p>" if why else "")
    if changed := board.page_changed(root, gate):
        asks += f"<p class='due'>{e(changed)}</p>"
    if gate.get("hold") or gate.get("points"):      # an outside step to release, or several parts: its card checks and shows more
        return asks + f"<a class='clipfile' href='/inbox'>{icon('needs')}<span>Answer it in the Inbox</span>{icon('go', 16)}</a>"
    return (asks + form(pid, x, "answer", (f"<div class='clipopts gatechoices{' rtaps' if report else ''}'>{taps}</div>" if taps else "")
                   + box("text", "Your answer, or a question back") + f"<div class='cliprow'><button{'' if taps else ' class=p'}>Send</button></div>"))


def row(pid, root, x, group, gates):
    from . import opener
    gate = gates.get(x.get("asked"))
    n = len(x.get("comments") or ())
    got = file_link(pid, root, x)
    second = (gate["question"] if gate else x["help"] if group == "help" and isinstance(x.get("help"), str) else "")
    waits = unanswered(x)
    marks = ((f"<span class='clipm needs' title='Needs you'>{icon('needs', 16)}<span class='srh'>Needs you</span></span>" if group == "ask" else "")
             + (f"<span class='clipm' title='Has a file'>{icon('file', 16)}<span class='srh'>Has a file</span></span>" if x.get("link") else "")
             + (f"<span class='clipm{' waits' if waits else ''}' title='{'Yours is not answered yet' if waits else 'Comments'}'>{icon('said', 16)}{n}"
                f"<span class='srh'> comment{'' if n == 1 else 's'}{', yours not answered yet' if waits else ''}</span></span>" if n else ""))
    steer = x.get("direction") or ""
    direction = (f"<button type='button' class='clipdir{'' if steer else ' none'}' data-open='direction' aria-expanded='false'>"
                 + (f"<small>Your direction {icon('edit', 14)}</small><span>{e(steer)}</span>" if steer else
                    f"{icon('edit', 16)}<span>Say what you want from this</span>") + "</button>"
                 + panel("direction", form(pid, x, "direction", box("text", "Your direction", steer, LIMITS["direction"], seen=True) + with_cancel(sends()))))
    if x.get("link"):
        words = e(x.get("open") or "Open " + (x["link"] if re.match(r"https?:", x["link"]) else Path(x["link"].partition("#")[0]).name))
        file = (f"<a class='clipfile' href='{e(got[0])}'{opener.NEW_TAB if got[1] else ''}>{icon('file')}<span>{words}</span>{icon('go', 16)}</a>" if got
                else f"<p class='muted'>{e(x['link'])} is no longer in the project.</p>")
    else:
        file = ""
    talk = (question(pid, root, x, gate) if gate else
            form(pid, x, "comment", box("text", "Comment on this", limit=LIMITS["comment"]) + sends()))
    act = lambda what, label: f"<button type='button' class='quiet' data-act='{what}'>{label}</button>"
    acts = ("<div class='clipacts'><button type='button' class='quiet' data-open='edit' aria-expanded='false'>Edit</button>"
            + ("" if gate else (act("show", "Show again") if x.get("hidden") else act("hide", "Hide"))
               + (act("open", "Start it") if x.get("later") else act("later", "Make it an idea")))
            + "<button type='button' class='quiet' data-open='archive' aria-expanded='false'>Archive</button></div>")
    edit = panel("edit", form(pid, x, "edit", f"<label>Title<input name='title' maxlength='{LIMITS['title']}' value='{e(x['title'])}' required></label>"
                              + box("line", "What it says", x.get("line") or "", LIMITS["line"], seen=True) + with_cancel(sends())))
    away = panel("archive", form(pid, x, "archive", box("text", "Why? (optional)", limit=LIMITS["line"]) + with_cancel(sends("Archive"))))
    return (f"<details class='clip' id='{e(x['id'])}' data-k='{e(x['id'])}'><summary><span class='cliptitle'>{e(x['title'])}"
            + (f"<small>{e(second)}</small>" if second else "") + f"</span>{marks}<span class='cliptwist'>{icon('go', 16)}</span></summary>"
            f"<div class='clipin'>" + (f"<p class='clipline'>{e(x['line'])}</p>" if x.get("line") else "") + direction + file
            + said_html(root, x) + ("<p class='clipwaits'>Not answered yet</p>" if waits and not gate else "") + talk + acts + edit + away
            + "<div class='clipnews' role='status'></div></div></details>")


def side_html(pid, root):
    """The Clipboard: what needs the person, what they could help with, what is in progress; ideas, what they hid and
    what the agent carries, folded."""
    try:
        d = clipboard.load(root)
    except ValueError as err:                     # damaged: said in its place, and nothing written over it
        return f"<div class='card clipbroken'><p>{e(err)}</p></div>"
    name, groups = board.name_of(root), dict(clipboard.groups(d))
    gates = {g["id"]: g for g in board.gates(root)} if groups.get("ask") else {}
    out = ["<div class='clipnews top' role='status'></div>"]
    if d.get("note"):
        out.append(f"<p class='clipnote'>{e(d['note'])}</p>")
    rows = lambda key: "<div class='clipbox'>" + "".join(row(pid, root, x, key, gates) for x in groups[key]) + "</div>"
    for key, title in (("ask", "Needs you"), ("help", "You could help"), ("open", "In progress")):
        if groups.get(key):
            out.append(f"<h2 class='clipgroup{' needs' if key == 'ask' else ''}'>{title}</h2>{rows(key)}")
    fold = lambda key, label, sign, inside, n="": (f"<details class='clipfold' data-k='clip-{key}'><summary>{icon(sign)}<span>{label}</span>"
                                                  + (f"<span class='wsn'>{n}</span>" if n else "")
                                                  + f"<span class='cliptwist'>{icon('go', 16)}</span></summary>{inside}</details>")
    if not d["items"]:
        old = next((p for p in pins.pins(root) if p["kind"] == "file" and Path(p["target"]).name == "clipboard.html"), None)
        from . import opener
        got = old and opener.pin_link(pid, root, old)        # a clipboard kept as a page of its own, until it is moved here
        out.append("<div class='clipnone'><p>Nothing on the clipboard yet.</p><button type='button' class='p' data-add>Add something</button>"
                   + (f"<p><a href='{e(got[0])}'{opener.NEW_TAB if got[1] else ''}>Open the clipboard kept as a page</a></p>" if got else "") + "</div>")
    if groups.get("later"):
        out.append(fold("ideas", "Ideas", "idea", rows("later"), len(groups["later"])))
    if groups.get("hidden"):
        out.append(fold("hidden", "Hidden", "hidden", rows("hidden"), len(groups["hidden"])))
    if carried := clipboard.carry(root):
        out.append(fold("carry", f"What {e(name)} keeps in mind", "file",
                        f"<p class='muted clipcarry'>This is what it gets back when its memory is condensed.</p><pre>{e(carried)}</pre>"))
    return "".join(out) + foot(root)


def add_form(pid):
    return (f"<form class='clipform clipadd' id='clipadd' method='post' action='/clip' hidden><input type='hidden' name='p' value='{pid}'>"
            f"<input type='hidden' name='what' value='add'><label>Title<input name='title' maxlength='{LIMITS['title']}' required></label>"
            + box("text", "More about it (optional)", limit=LIMITS["line"], seen=True)
            + "<label class='cliptick'><input type='checkbox' name='later' value='1'>Just an idea</label>"
            + with_cancel(sends("Save")) + "<p class='clipfault' role='alert' hidden></p></form>")


ACTS = ("comment", "direction", "edit", "hide", "show", "later", "open", "archive", "back", "answer")


def post(root, pid, f):
    """One act of the person's on the clipboard: (status, the side made again, or why not in a plain sentence)."""
    what, ident, now = f.get("what", ""), f.get("id", ""), f.get("now") == "1"
    text = f.get("text", "").replace("\r\n", "\n").strip()
    if what != "add" and what not in ACTS:
        return 400, "No such act."
    try:
        if what == "add":
            clipboard.add(root, f.get("title", "").strip(), text, by="person", later=f.get("later") == "1", tell="now" if now else None)
        elif not next((x for x in (clipboard.closed(root) if what == "back" else clipboard.load(root)["items"]) if x["id"] == ident), None):
            return 409, "This is no longer here: it was archived, or its question closed."
        else:
            words = {"title": f.get("title", "").strip(), "line": f.get("line", "").replace("\r\n", "\n").strip()} if what == "edit" else {}
            clipboard.act(root, ident, what, text, now=now, **words)
    except ValueError as err:
        return 409, str(err)
    return 200, side_html(pid, root)


# ---------------------------------------------------------------- the Library side: what goes above and around its list

def in_use(root):
    """{path: the open item about it}, for the files of the project an item on the clipboard is on."""
    out = {}
    for x in (listed(root) or {"items": []})["items"]:
        for path in (x.get("link"), x.get("where")):
            if path and not x.get("later"):
                out.setdefault(path, x)
                out.setdefault(path.partition("#")[0], x)
    return out


def words_of(*parts):
    return e(" ".join(p for p in parts if p).lower())


def library_head(root):
    """The search, and the newest showing: the way to what was shown."""
    out = "<h2 class='srh'>Library</h2>" + find("Find anything kept or shown")
    if x := next(iter(showcase.entries(root)), None):
        new = board.showcase_activity(root, False)[1]
        out += (f"<a class='wsshown' href='{board.project_url(root)}&amp;view=showcase'><span class='wsthumb'>{icon('shown', 22)}</span>"
                   f"<span class='wsshownt'><b>Shown{' <i>NEW</i>' if new else ''}</b><small>{e(x['title'])}</small></span>{icon('go', 16)}</a>")
    return out


def library_found(root):
    """What the search finds beyond the list, under it: what was shown, and the Archive. Out of sight until it finds some."""
    url = board.project_url(root)
    link = lambda at, x, when: (f"<a class='wshit' data-find='{words_of(x['title'])}' href='{e(f'{url}&view={at}-' + x['id'])}'><span>{e(x['title'])}</span>"
                                f"<small>{e(board.on_day(when))}</small></a>")
    return "".join(f"<div class='wsfound' data-group hidden><h3>{title}</h3>{''.join(rows)}</div>" for title, rows in (
        ("Shown", [link("showcase#s", x, x["at"]) for x in showcase.versions(root)]),
        ("Archive", [link("archive#a", x, x["when"]) for x in archived(root)])) if rows) + NO_MATCH


def keep_form(pid, root, x, back):
    """On a showing with a link: keep it in the Library too, or that it is."""
    if not x.get("link"):
        return ""
    target = x["link"] if showcase.is_url(x) else showcase.file_path(x)
    if any(p["target"] == target for p in pins.pins(root)):
        return f"<p class='muted wskept'>{icon('library', 16)}In the Library</p>"
    if not showcase.is_url(x) and not ((path := pins.inside(root, target)) and path.is_file()):
        return ""
    return (f"<form class='wskeep' method='post' action='/pin'><input type='hidden' name='p' value='{pid}'><input type='hidden' name='target' value='{e(target)}'>"
            f"<input type='hidden' name='title' value='{e(x['title'])}'><input type='hidden' name='back' value='{e(back)}#s-{e(x['id'])}'>"
            f"<button class='quiet'>{icon('library', 16)}Keep in the Library</button></form>")


# ---------------------------------------------------------------- the Archive: one, for both sides

def archived(root):
    """What came off the clipboard and what left the Library, newest first."""
    d = listed(root) or {"closed": []}
    rows = [{"id": x["id"], "kind": "clip", "title": x["title"], "x": x, "when": x["closed"]["at"], "by": x["closed"].get("by"),
             "why": x["closed"].get("why") or ""} for x in d["closed"]]
    rows += [{"id": p["id"], "kind": "pin", "title": p["title"], "x": p, "when": p["archived"]["at"], "by": p["archived"].get("by"),
              "why": p["archived"].get("why") or ""} for p in pins.archived(root)]
    return sorted(rows, key=lambda r: r["when"], reverse=True)


def archive_html(pid, root):
    from . import opener
    rows, name, here = archived(root), board.name_of(root), f"{board.project_url(root)}&view=archive"
    out = ["<h2 class='wshead'>Archive</h2>"]
    if not rows:
        return out[0] + "<p class='muted'>Nothing archived yet.</p>"
    out.append(find("Find in the Archive") + NO_MATCH)
    for r in rows:
        x = r["x"]
        got = file_link(pid, root, x, clip=False) if r["kind"] == "clip" else opener.pin_link(pid, root, x)
        n = len(x.get("comments") or ())
        to = "/clip" if r["kind"] == "clip" else "/pin/restore"
        what = "<input type='hidden' name='what' value='back'>" if r["kind"] == "clip" else ""
        restore = (f"<form method='post' action='{to}'><input type='hidden' name='p' value='{pid}'><input type='hidden' name='id' value='{e(r['id'])}'>{what}"
                   f"<input type='hidden' name='back' value='{e(here)}'><button class='quiet'>Restore<span class='srh'> {e(r['title'])}</span></button></form>")
        file = (f"<a class='wsafile' href='{e(got[0])}'{opener.NEW_TAB if got[1] else ''}>{icon('file', 16)}"
                f"{e(x.get('open') or 'Open it')}</a>" if got else "")
        out.append(f"<div class='wsa' id='a-{e(r['id'])}' data-find='{words_of(r['title'], r['why'], x.get('line'), x.get('group'))}'><div class='wsatop'><b>{e(r['title'])}</b>{restore}</div>"
                   f"<p class='muted'>{'Clipboard' if r['kind'] == 'clip' else 'Library'} · {e(board.on_day(r['when']))} · by {e(name) if r['by'] == 'agent' else 'you'}</p>"
                   + (f"<p>{e(r['why'])}</p>" if r["why"] else "")
                   + (f"<details data-k='a-{e(r['id'])}-said'><summary>{n} comment{'' if n == 1 else 's'}</summary>{said_html(root, x)}</details>" if n else "")
                   + file + "</div>")
    return "".join(out)


# ---------------------------------------------------------------- New to see, in the Inbox

@board.newest
def _shown(path, stamp):
    """A project's showings, read once per change: the Inbox asks for every project's each few seconds."""
    return showcase.versions(path.parent.parent)


def unseen(reg):
    """[(menu position, project, its showings the person hasn't opened)], from the last two weeks, newest first."""
    records, out, since = board.today_records(board.home() / "today.json"), [], board.epoch(board.now()) - SEEN_FOR
    for i, root in enumerate(board.projects(reg)):
        path = root / ".board" / showcase.FILE
        try:
            cards = _shown(path, board.file_stamp(path))
        except (OSError, ValueError):
            continue
        ids = [y["id"] for x in cards for y in (x, *x["earlier"])]
        if len(ids) > len(cards):                       # the cursor older boards kept counts in the order shown
            at = {y["id"]: y["at"] for x in cards for y in (x, *x["earlier"])}
            ids.sort(key=at.get, reverse=True)
        seen = board.seen_entries(records.get(str(root)) or {}, "showcase", ids, legacy_cursor=True)
        new = [x for x in cards if x["id"] not in seen and board.epoch(x["at"]) >= since]
        if new:
            out.append((i, root, new))
    return sorted(out, key=lambda r: r[2][0]["at"], reverse=True)


def new_to_see(reg, back="/inbox"):
    """Under the Inbox's questions: what the projects showed that the person hasn't opened, a row each, never counted."""
    from . import opener
    rows = []
    for i, root, new in unseen(reg):
        x, more = new[0], len(new) - 1
        href, tab = opener.entry_link(i, root, x) or (f"{board.project_url(root)}&view=showcase#s-{x['id']}", False)
        rows.append(f"<div class='seerow'><a class='seenew' href='{e(href)}'{opener.NEW_TAB if tab else ''}>{pictures.mark(root)}<span><small>"
                    f"{e(board.name_of(root))} · {e(board.on_day(x['at']))}</small><b>{e(x['title'])}</b></span></a>"
                    + (f"<a class='seemore' href='{board.project_url(root)}&amp;view=showcase'>+{more} more</a>" if more else "") + "</div>")
    if not rows:
        return ""
    return (f"<section class='newsee' aria-labelledby='newsee'><div class='seehead'><h2 id='newsee'>New to see</h2>"
            f"<form method='post' action='/inbox/seen'><input type='hidden' name='back' value='{e(back)}'><button class='quiet'>Mark all seen</button></form></div>"
            + "".join(rows) + "</section>")


def mark_seen(reg):
    for _, root, _ in unseen(reg):
        board.showcase_activity(root, True)
