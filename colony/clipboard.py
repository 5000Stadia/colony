"""The Clipboard (R379): what is in play between the person and the agent, one short list for each project that both
sides write to. An item says what and where in a line or two; its facts stay in the project's own files. The person's
direction on an item stands with it, and goes back to the agent with the item's title after a compaction (carry), so
what they asked for outlives the conversation it was said in.

One store, .board/clipboard.json, always changed whole under a lock. What the person does is in it at once and reaches
the agent as a note (act); what the agent does (colony clip) makes none. A question on an item is an ordinary gate that
opens it ("clip:C3"): its answer, wherever it was given, is folded in as the list is read (load), so nothing has to be
taken in by hand.
"""
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re

from . import board, pins

FILE = "clipboard.json"
LIMITS = {"title": 200, "line": 1_000, "direction": 600, "comment": 8_000}
CARRY = 1_400                              # UTF-8 bytes the agent gets of it after a compaction, at most
GROUPS = ("ask", "help", "open", "later", "hidden")
MARKDOWN = (".md", ".markdown")
_PAGE = re.compile(r'<script type="application/json" id="list">\n(.*?)\n</script>', re.S)


def _path(root):
    return Path(root) / ".board" / FILE


def _lock(root):
    return board.board_lock("clipboard-" + hashlib.sha256(str(Path(root).resolve()).encode()).hexdigest()[:16])


def _read(root):
    """The store as it stands on disk. One that can't be read is an error that says so, never an empty list: the next
    change would be written over it."""
    path = _path(root)
    try:
        d = json.loads(path.read_text(encoding="utf-8"))
        if d["version"] != 1 or not isinstance(d["next"], int):
            raise ValueError("a version this colony doesn't know")
        for i in d["items"] + d["closed"]:
            i["id"] + i["title"] + i.get("line", "")
    except FileNotFoundError:
        return {"version": 1, "next": 1, "note": "", "items": [], "closed": []}
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as err:
        raise ValueError(f"The clipboard's file can't be read, and nothing was changed: {path} ({err!r}). "
                         "Put it right, or bring back an earlier copy.") from err
    return d


def _peek(root):
    """The store for a page that only passes by it (a card's link, a file opened): a damaged one is as none there."""
    try:
        return _read(root)
    except ValueError:
        return {"items": [], "closed": []}


def _write(root, d):
    path = _path(root)
    path.parent.mkdir(exist_ok=True)
    tmp = path.with_name(FILE + ".tmp")            # one writer at a time, by the lock
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(d, fh, ensure_ascii=False, indent=1)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


def _fold(root, d):
    """The questions on items as the gates have them now. The person's answer is a comment of theirs, holding its gate's
    id: one they changed or took back since goes with it. A gate is an item's by the link its card opens, however it was
    asked; one from before the store (takeover) by its id on the item."""
    gates = {g["id"]: g for g in board.gates(root)}
    answered = lambda g: g["answer"] and g["answered_by"] == "person" and not g.get("cleared")
    stale = lambda c: (g := gates.get(c.get("gate"))) and not (answered(g) and g["answered_at"] == c["at"])
    for i in d["items"]:
        said = i.get("comments") or []
        ours = {i.pop("asked", None), *(c.get("gate") for c in said)}
        if any(map(stale, said)):
            i["comments"] = said = [c for c in said if not stale(c)]
        told = {c.get("gate") for c in said}
        for g in gates.values():
            if g["id"] not in ours and g.get("open") != f"clip:{i['id']}":
                continue
            if not g["answer"] and not g.get("waits_for") and not g.get("not_yet"):
                i["asked"] = g["id"]
            elif answered(g) and g["id"] not in told:
                text = g["answer"].split("\nReading:")[0] + (f"\n{g['comment']}" if g.get("comment") else "")
                i.setdefault("comments", []).append({"by": "person", "at": g["answered_at"], "text": text, "gate": g["id"]})
    return d


def load(root):
    """The clipboard as it stands, answers given anywhere folded in; empty where the project has none. Reading writes
    nothing: what was folded in is saved with the next change. ValueError for a damaged file."""
    return _fold(root, _read(root))


@contextmanager
def _change(root):
    with _lock(root):
        d = load(root)
        yield d
        _write(root, d)


def has(root):
    """Whether anything is open on it. A damaged one counts, so that its place still shows and can say what is wrong."""
    try:
        return any(i.get("asked") or not i.get("later") for i in load(root)["items"])
    except ValueError:
        return True


def _find(rows, ident):
    return next((i for i in rows if i["id"] == ident), None)


def item(root, ident):
    """An open item, or None."""
    return _find(load(root)["items"], ident)


def closed(root):
    """What came off it, newest first, each with when, by whom and why ("closed")."""
    return sorted(reversed(_read(root)["closed"]), key=lambda i: i["closed"]["at"], reverse=True)


def groups(d):
    """The items under where each is shown, in the order they are shown."""
    out = {k: [] for k in GROUPS}
    for i in d["items"]:
        out["ask" if i.get("asked") else "hidden" if i.get("hidden") else "later" if i.get("later")
            else "help" if i.get("help") else "open"].append(i)
    return out


# ---------------------------------------------------------------- where an item is, for links

def moved_from(root, rel):
    """Whether this file of the project is the page its clipboard was before it had a store."""
    return bool(rel) and _peek(root).get("from") == str(rel)


def place(root, given):
    """The item a card's link names: "clip:C3", or a place in the page the clipboard was before ("pin:PID#C3"), whose
    questions were asked with that address. None for any other link."""
    given = given or ""
    if given.startswith("clip:"):
        return given[5:]
    at = board.PLACE.fullmatch(given)
    page = at and _peek(root).get("from")
    kept = page and pins.get(root, at[1])
    return at[2] if kept and kept["kind"] != "url" and kept["target"] == page else None


def named(root, ident):
    """An item by its id for a link to it, one in the Archive too; None where there is none."""
    d = _peek(root)
    return _find(d["items"], ident) or _find(d["closed"], ident)


def draft_of(root, rel):
    """The item on which this file is a draft the person may change where they read it, or None."""
    return next((i for i in _peek(root)["items"] if i.get("draft") and i.get("link") == rel), None)


def item_with(root, rel):
    """The item this file is the file of: where the way back from it leads."""
    return next((i for i in _peek(root)["items"] if (i.get("link") or "").partition("#")[0] == rel), None)


# ---------------------------------------------------------------- what an item may hold

def _words(kind, text, empty=False):
    text = (text or "").strip()
    if kind in ("title", "help"):
        text = " ".join(text.split())
    if not text and not empty:
        raise ValueError(f"Write the {kind} first: it can't be empty.")
    limit = LIMITS.get(kind, 200)
    if len(text) > limit:
        raise ValueError(f"Shorten the {kind} to {limit:,} characters or fewer (it is {len(text):,}).")
    return text


def _file(root, rel):
    path = pins.inside(root, rel)
    if not path or not path.exists():
        raise ValueError(f"{rel} isn't in the project (give its path from the project's folder).")
    return path.relative_to(Path(root).resolve()).as_posix()


def _set(root, i, fields):
    """Put what is given on an item; an empty value takes the field off."""
    for k, v in fields.items():
        if k in ("title", "line", "direction", "open"):
            v = _words(k, v, empty=k != "title")
        elif k == "help":
            v = v if isinstance(v, bool) else _words(k, v, empty=True)
        elif k in ("link", "where"):
            v = _file(root, v) if v else ""
        elif k not in ("later", "hidden", "draft"):
            raise ValueError(f"An item has no {k}.")
        if v or k == "line":
            i[k] = v
        else:
            i.pop(k, None)
    if not i.get("link"):
        if fields.get("open"):
            raise ValueError("The words of a link need the file it opens.")
        i.pop("open", None)
    if i.get("draft") and Path(i.get("link") or "").suffix.lower() not in MARKDOWN:
        if fields.get("draft"):
            raise ValueError("Only an item whose file is markdown can be a draft to change where it is read.")
        i.pop("draft")


def _new(root, d, fields):
    i = {"id": f"C{d['next']}", "title": "", "line": "", "at": board.now()}
    _set(root, i, fields)
    d["next"] += 1
    return i


def _say(i, by, text, **more):
    i.setdefault("comments", []).append({"by": by, "at": board.now(), "text": text, **more})


def _tell(root, text, ident=None, now=False):
    board.add_note(root, {"clip": ident} if ident else None, text, author="person", low=not now)


def add(root, title, line="", *, by, later=False, help=False, direction="", link="", open="", draft=False, where="", tell=None):
    """A new item: the person's at the top, the agent's at the end. tell: "now" wakes the agent for one the person
    added, None leaves it for its next turn, False says nothing. The agent's own is never told to it."""
    with _change(root) as d:
        i = _new(root, d, dict(title=title, line=line, later=later, help=help, direction=direction, link=link, open=open,
                               draft=draft, where=where))
        d["items"].insert(0 if by == "person" else len(d["items"]), i)
    if by == "person" and tell is not False:
        _tell(root, f"The person added {i['id']} to the clipboard{', as an idea for later' if later else ''}: {i['title']}"
              + (f"\n{i['line']}" if i["line"] else "") + (f"\nTheir direction: {i['direction']}" if i.get("direction") else ""),
              i["id"], tell == "now")
    return i


def _as_kept(i):
    """Recognise an untouched item on Undo without keeping a second copy of its words."""
    return hashlib.sha256(json.dumps(i, sort_keys=True).encode()).hexdigest()


def add_many(root, rows, *, by, source=""):
    """Several at once (Keep, under a reply in Chat), each {title, line, later}, with one note for all of them."""
    if not rows:
        return []
    with _lock(root):
        d = load(root)
        made = [_new(root, d, {k: r.get(k) or ("" if k != "later" else False) for k in ("title", "line", "later")}) for r in rows]
        if by != "person":
            d["items"].extend(made)
            _write(root, d)
            return made
        _write(root, dict(d, items=made + d["items"]))
        # The note is also the receipt for Undo. If it can't be written the person can retry from the sheet.
        try:
            anchor = {"chat": source, "kept": {i["id"]: _as_kept(i) for i in made}}
            board.add_note(root, anchor, "The person kept these from Chat on the clipboard:\n"
                           + "\n".join(f"- {i['id']}{' (an idea, for later)' if i.get('later') else ''}: {i['title']}" for i in made),
                           author="person", kind="chat-keep", low=True)
        except OSError:
            _write(root, d)
            raise
    return made


def unkeep(root, ids):
    """Take back exactly one Keep. An item someone has worked on goes to the Archive with that work."""
    with _lock(root):
        notes = board.notes(root)
        note = next((n for n in reversed(notes) if n.get("kind") == "chat-keep"
                     and list(n["anchor"]["kept"]) == ids), None)
        if not note or board.undo_over(note["at"]):
            raise ValueError("That Keep can’t be undone here any more.")
        # A second tap must leave alone even an item brought back from the Archive since the first.
        if note.get("taken_back") or any((n["anchor"] or {}).get("unkept") == note["id"] for n in notes):
            return
        d = load(root)
        before = note["anchor"]["kept"]
        taken = [i for i in d["items"] if i["id"] in before]
        for i in taken:
            d["items"].remove(i)
            if _as_kept(i) != before[i["id"]]:
                _withdraw(root, i, "The person took back Keep in Chat.")
                i["closed"] = {"at": board.now(), "by": "person", "why": "Undid Keep in Chat."}
                d["closed"].append(i)
        _write(root, d)
        board.take_back_notes(root, [note["id"]], "The person took back what they kept from Chat on the clipboard: "
                              + ", ".join(ids) + ".")


# ---------------------------------------------------------------- one item changed, by either side

def _open(d, ident):
    i = _find(d["items"], ident)
    if i is None:
        raise ValueError(f"{ident} is in the Archive: bring it back first." if _find(d["closed"], ident)
                         else f"{ident} isn't on the clipboard.")
    return i


def _withdraw(root, i, why):
    if gate := i.pop("asked", None):
        try:
            board.withdraw_gate(root, gate, why)
        except (StopIteration, ValueError):
            pass                                   # answered or withdrawn since


def _close(root, ident, by, why):
    with _change(root) as d:
        i = _open(d, ident)
        _withdraw(root, i, f"Its item came off the clipboard, by the {by}.")
        d["items"].remove(i)
        i["closed"] = {"at": board.now(), "by": by, "why": why}
        d["closed"].append(i)
    return i


def _restore(root, ident):
    with _change(root) as d:
        i = _find(d["closed"], ident)
        if i is None:
            raise ValueError(f"{ident} isn't in the Archive.")
        d["closed"].remove(i)
        i.pop("closed")
        d["items"].append(i)
    return i


def _answer(root, ident, text, now):
    """What the person says to the question on an item: the gate's answer, told to the agent as one."""
    text = _words("comment", text)
    gate = _open(load(root), ident).get("asked")
    if gate:
        try:
            board.answer_gate(root, gate, text, only_open=True, low=not now)
        except ValueError:
            gate = None                            # closed since: their words are kept all the same
    with _change(root) as d:
        i = _open(d, ident)                        # an answer is folded in as the list is read
        if not gate:
            _say(i, "person", text)
    if not gate:
        _tell(root, f'On the clipboard, {ident} "{i["title"]}", the person answered a question that is no longer open:\n{text}', ident, now)
    return i


def act(root, ident, what, text="", *, title=None, line=None, now=False):
    """What the person did on an item, in the store at once and told to the agent as a note, for its next turn unless
    now. Hiding is theirs alone: the agent sees the mark on the item, and is told nothing. ValueError, in a plain
    sentence, for what can't be done; then nothing was changed."""
    if what == "answer":
        return _answer(root, ident, text, now)
    if what == "archive":
        why = _words("comment", text, empty=True)
        i = _close(root, ident, "person", why)
        name = i["title"]
        said = "they took it off the clipboard" + (f":\n{why}" if why else ", without a reason")
    elif what == "back":
        i, said = _restore(root, ident), "they brought it back from the Archive"
        name = i["title"]
    else:
        with _change(root) as d:
            i, said = _open(d, ident), ""
            name = i["title"]
            if what == "comment":
                text = _words(what, text)
                _say(i, "person", text)
                said = f"the person said:\n{text}"
            elif what == "direction":
                was = i.get("direction", "")
                _set(root, i, {"direction": text})
                if i.get("direction", "") != was:
                    said = f"the person changed their direction.\nIt was: {was or '(none)'}\nIt is now: {i.get('direction') or '(none)'}"
            elif what == "edit":
                was = (i["title"], i["line"])
                _set(root, i, {k: v for k, v in (("title", title), ("line", line)) if v is not None})
                if (i["title"], i["line"]) != was:
                    _say(i, "person", f"Changed it. It said: {was[0]}: {was[1]}".rstrip(": "), edit=True)
                    said = (f"the person changed its words.\nThey were: {was[0]}" + (f"\n{was[1]}" if was[1] else "")
                            + f"\nThey are now: {i['title']}" + (f"\n{i['line']}" if i["line"] else ""))
            elif what in ("hide", "show"):
                _set(root, i, {"hidden": what == "hide"})
            elif what in ("later", "open"):
                if bool(i.get("later")) != (what == "later"):
                    _set(root, i, {"later": what == "later"})
                    said = "the person " + ("put it off: it is an idea for later now" if what == "later" else "opened this idea: it is in play now")
            else:
                raise ValueError(f"The clipboard has no act called {what}.")
    if said:
        _tell(root, f'On the clipboard, {ident} "{name}": {said}', ident, now)
    return i


def change(root, ident, **fields):
    """The agent's own change to an item's fields (colony clip set): no note."""
    with _change(root) as d:
        i = _open(d, ident)
        _set(root, i, fields)
    return i


def say(root, ident, text):
    """The agent's words under an item."""
    text = _words("comment", text)
    with _change(root) as d:
        i = _open(d, ident)
        _say(i, "agent", text)
    return i


def unask(root, ident, why):
    """The agent's question on an item, taken back."""
    if not why.strip():
        raise ValueError("Say why the question no longer applies.")
    with _change(root) as d:
        i = _open(d, ident)
        if not i.get("asked"):
            raise ValueError(f"{ident} has no open question.")
        _withdraw(root, i, why)
    return i


def off(root, ident, outcome=""):
    """An item the agent is done with, into the Archive with its outcome."""
    return _close(root, ident, "agent", _words("comment", outcome, empty=True))


def back(root, ident):
    return _restore(root, ident)


def note(root, text):
    """The agent's one sentence at the top; empty for none."""
    text = _words("line", text, empty=True)
    with _change(root) as d:
        d["note"] = text


# ---------------------------------------------------------------- what the agent carries through a compaction

def marks(i):
    """What stands on an item, for the agent, in the words of its list."""
    said = [c for c in i.get("comments") or [] if not c.get("edit")]
    return [m for m, on in (("needs the person", i.get("asked")),
                            ("they could help" + (f": {i['help']}" if isinstance(i.get("help"), str) else ""), i.get("help")),
                            ("they answered" if said and said[-1].get("gate") else "their comment unanswered", said and said[-1]["by"] == "person"),
                            ("hidden from them", i.get("hidden"))) if on]


def listed(i):
    """An item as one line of the agent's list."""
    at, m = i.get("where") or i.get("link"), marks(i)
    return f"{i['id']} {i['title']}" + (f" ({'; '.join(m)})" if m else "") + (f" > {at}" if at else "")


def carry(root, limit=CARRY):
    """What the agent gets back of it after a compaction, within limit (UTF-8 bytes): each open item on a line with the
    person's direction under it, what needs them first; then how many ideas there are, and the Library's headings. An
    item that doesn't fit is named by its id, never cut. "" where there is nothing to say."""
    items = load(root)["items"]
    here = [i for i in items if i.get("asked") or not i.get("later")]
    here.sort(key=lambda i: 0 if i.get("asked") else 2 if i.get("help") else 1)
    ideas, heads = len(items) - len(here), pins.headings(root)
    # a heading is cut to its first words: eight long ones would leave the items no room
    foot = " ".join(x for x in (
        f"Ideas: {ideas} (colony clip show --ideas)." if ideas else "",
        "Library: " + ", ".join(f"{board.short(g, 30)} {n}" for g, n in heads[:8])
        + (f", {len(heads) - 8} more" if len(heads) > 8 else "") + " (colony pins HEADING)." if heads else "") if x)

    def text(shown):
        lines = ["Your Clipboard, shared with the person (colony clip read ID for one whole; open a file only when the "
                 "work needs it):"] if here else []
        for i in shown:
            lines.append(listed(i))
            if i.get("direction"):
                said = " ".join(i["direction"].split())
                lines.append("  Their direction: " + (said if len(said) <= 200 else said[:199].rstrip() + "…"))
        left = [i["id"] for i in here if i not in shown]
        if left:
            lines.append(f"{len(left)} more: {', '.join(left[:20])}{', …' if len(left) > 20 else ''} (colony clip show)")
        return "\n".join(lines + [foot] * bool(foot))

    size = lambda t: len(t.encode())
    shown = []
    for i in here:
        if size(text(shown + [i])) <= limit:
            shown.append(i)
    got = text(shown)
    if size(got) > limit:                          # hardly any room at all: that there is a list, and how to see it
        got = f"Your Clipboard has {len(here)} open: colony clip show." if here else ""
    return got if size(got) <= limit else ""


# ---------------------------------------------------------------- from the page it was before

def takeover(root, page):
    """The list of the old clipboard page (its JSON block, changed by a tool of the project's own) as this store, once.
    Its pin goes to the archive, the file stays, and its addresses lead here from then on (place, moved_from). Returns
    the store and the paths named there that are no longer in the project, which are left out."""
    base = Path(root).resolve()
    path = pins.inside(root, page)
    if not path or not path.is_file():
        raise ValueError(f"{page} isn't a file of this project.")
    rel, block = path.relative_to(base).as_posix(), _PAGE.search(path.read_text(encoding="utf-8"))
    if not block:
        raise ValueError(f"{rel} holds no clipboard list.")
    if any(n["author"] == "page" and not n["addressed_at"] and (n["anchor"] or {}).get("page") == rel for n in board.notes(root)):
        raise ValueError(f"What the person did on {rel} isn't all recorded in it yet: take it in there first.")
    try:
        old, lost = json.loads(block[1]), []

        def moved(i):
            got = {"id": i["id"], "title": i["title"], "line": i.get("line") or "", "at": board.now()}
            got.update({k: i[k] for k in ("help", "later", "hidden", "asked", "open", "direction") if i.get(k)})
            for k in ("link", "where"):
                if i.get(k):
                    at = pins.inside(root, path.parent.relative_to(base) / i[k])
                    if at and at.exists():
                        got[k] = at.relative_to(base).as_posix()
                    else:
                        lost.append(f"{i['id']}: {i[k]}")
            if i.get("draft") and Path(got.get("link", "")).suffix.lower() in MARKDOWN:
                got["draft"] = True
            if i.get("comments"):
                got["comments"] = [dict(c, by="person" if c["by"] == "you" else "agent") for c in i["comments"]]
            return got
        items = [moved(i) for i in old["items"]]
        gone = [dict(moved(i), closed={"at": board.now(), "by": "person", "why": ""}) for i in old.get("deleted") or []]
        numbers = [int(m[1]) + 1 for i in items + gone if (m := re.fullmatch(r"C(\d+)", i["id"]))]
        d = {"version": 1, "next": max([int(str(old.get("next") or 1).lstrip("C")), *numbers]), "note": old.get("note") or "",
             "from": rel, "items": items, "closed": gone}
    except (ValueError, KeyError, TypeError, AttributeError) as err:
        raise ValueError(f"The list in {rel} can't be read ({err!r}); nothing was changed.") from err
    with _lock(root):
        if _path(root).exists():
            raise ValueError("This project has its clipboard already: colony clip show.")
        _write(root, d)
    for p in pins.pins(root):
        if p["kind"] != "url" and p["target"] == rel:
            pins.archive(root, p["id"], "Its list is the project's Clipboard now.", by="agent")
    return d, lost
