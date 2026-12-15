"""The showcase: a project's deliverables worth seeing, lab-style, newest first.

An entry says what was made and how to see or try it: a link (a page the project serves, a URL) or a file in the
project. The agent adds one when a deliverable reaches a stage where it should be good and seeing it would tell the
person something about quality or direction; never for each small piece of a spec. The person may comment, never
must: nothing waits on them. What they say reaches the agent as a note. (Ratings, 1 to 5 stars, were dropped: in 22
entries none was ever given. The person: "Drop them". Ones stored before stay in the log, unread.) Kept in .board/showcase.jsonl; older entries are the project's history of what was
shown (holo-emitter's lab page, generalised).
"""
import re
import secrets
import urllib.parse
from pathlib import Path

from . import board, pins

FILE = "showcase.jsonl"
FRESH = 6                    # entries shown in full before the rest fold into Earlier
URL = re.compile(r"^[a-z][a-z0-9+.-]*://", re.I)


def entries(root):
    """The entries, newest first, each with its comments, oldest first."""
    out = {}
    for e in board.read(root, FILE):
        if e["type"] == "entry":
            out[e["id"]] = dict(e, comments=[])
        elif e["type"] == "comment" and e["of"] in out:
            out[e["of"]]["comments"].append({"at": e["at"], "text": e["text"]})
    return list(out.values())[::-1]             # the log is in the order they were shown: two in one second keep theirs


def get(root, sid):
    return next((x for x in entries(root) if x["id"] == sid), None)


def same(entry):
    """What makes two entries' links the same deliverable, ignoring a web address's closing slash."""
    link = entry.get("link") or ""
    if not link:
        return None
    return (link.rstrip("/") if is_url(entry) else link), entry.get("fragment", "")


def versions(root):
    """The entries as the Showcase shows them, newest first: one card per deliverable, its latest showing, with each
    earlier entry of the same link under it (its "earlier", newest first), none deleted or merged. An entry without a
    link stands alone. (P4: one atlas had been shown three times, a PDF three times, each as a card of its own.)"""
    cards, by_link = [], {}
    for x in entries(root):
        k = same(x)
        if k and k in by_link:
            by_link[k]["earlier"].append(x)
            continue
        card = dict(x, earlier=[])
        cards.append(card)
        if k:
            by_link[k] = card
    return cards


def earlier(root, entry):
    """The entries shown before `entry` with the same link: the ones a new showing folds under itself."""
    k = same(entry)
    if not k:
        return []
    all_entries = entries(root)
    for i, x in enumerate(all_entries):
        if x["id"] == entry["id"]:
            return [old for old in all_entries[i + 1:] if same(old) == k]
    return []


def from_board(root, link):
    """What a board address of this project's (/open?n=..&f=.., /pin/open?n=..&id=..) opens: its file in the project,
    or the pin's URL; None if `link` isn't one. An agent passes the address it reads on the board (Scry, Dec 12)."""
    u = urllib.parse.urlsplit(link)
    if u.scheme or u.netloc or u.path not in ("/open", "/pin/open"):
        return None
    q = urllib.parse.parse_qs(u.query)
    name, root = (q.get("n") or [""])[0], Path(root)
    if name not in (root.name, root.resolve().name):
        raise ValueError(f"{link} opens {name or 'no project'}'s file on the board: show it from that project, or give a "
                         "file in this one.")
    if u.path == "/open":
        return (q.get("f") or [""])[0]
    pin = pins.get(root, (q.get("id") or [""])[0])
    return pin["target"] if pin else ""


def add(root, title, what, try_="", link="", item=None):
    """A deliverable for the person to see. `link` is a URL, a file in the project (kept as its path in it), or the
    board's address of one."""
    title, what, link = title.strip(), what.strip(), (link or "").strip()
    if not title or not what:
        raise ValueError("An entry needs its title and what it is.")
    fragment = ""
    if not URL.match(link):
        link, marker, anchor = link.partition("#")
        fragment = marker + anchor
    opens = from_board(root, link) if link else None
    if opens is not None:
        if not opens:
            raise FileNotFoundError(link)
        link = opens
    if URL.match(link):
        if fragment and "#" not in link:
            link += fragment
        fragment = ""
    elif link or fragment:
        path = pins.inside(root, link)
        if not path or not path.is_file():
            raise FileNotFoundError(link)
        link = str(path.relative_to(Path(root).resolve()))
    entry = {"type": "entry", "id": "s" + secrets.token_hex(4), "at": board.now(), "title": title, "what": what,
             "try": try_.strip(), "link": link + fragment, **({"fragment": fragment} if fragment else {}),
             **({"item": item} if item else {})}
    board.append(root, FILE, entry)
    return entry


def comment(root, sid, text):
    """The person's comment; it reaches the agent as a message."""
    entry, text = get(root, sid), text.strip()
    if not entry or not text:
        return None
    board.append(root, FILE, {"type": "comment", "of": sid, "at": board.now(), "text": text})
    return board.add_note(root, {"showcase": sid}, f"On \"{entry['title']}\" in the showcase: {text}", author="person")


def is_url(entry):
    return bool(URL.match(entry.get("link") or ""))


def file_path(entry):
    """The stored filesystem path. A filename can itself contain a hash."""
    return entry["link"].removesuffix(entry.get("fragment", ""))


def href_fragment(entry):
    return urllib.parse.quote(entry.get("fragment", ""), safe="#%/?:@!$&'()*+,;=")


def mime(entry):
    return pins.mime({"target": file_path(entry), "kind": "file"})
