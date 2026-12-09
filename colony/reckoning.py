"""The reckoning's count (R244): whether a milestone's open items have grown two weeks running, the moment the roadmap
guide asks a lead to reckon with the person how far its aim now looks. An agent sees its plan as it stands, never its
trend, so colony counts it: once a night, in the daily check (maintenance.py), with no model, from the plan's own
history in git. For each open milestone being worked: its open items now and one, two and four weeks back, and what
was added and finished over the last two.

Past that line, one quiet note asks the lead for the reckoning, as a card for the person. It closes nothing, and comes
again for that milestone only after two more weeks. The figures are kept for the roadmap page and the plan reading's
brief (architect.py)."""
import json
import re
import time

from . import board

WEEK = 7 * 86400
BACK = (0, 1, 2, 4)                       # weeks back the count looks
AGAIN = 2 * WEEK                          # a milestone told once is told again only after this long
LATER = re.compile(r"later\b", re.I)


def _later(m):
    """## Later, or a section named for after the version (## After real use: …), not one being reached."""
    numbered = re.fullmatch(r"M\d+(?:\.\d+)?", m["id"])
    return bool(LATER.match((m["title"] or "").strip()) or LATER.match(m["id"])
                or (not numbered and re.match(r"after\b", m["id"], re.I)))


def _path():
    return board.home() / "reckoning.json"


def kept():
    """{root: {at, milestones: {id: figures}, told: {id: when}}}: the last night's count."""
    try:
        got = json.loads(_path().read_text())
    except (OSError, ValueError):
        return {}
    return got if isinstance(got, dict) else {}


def figures(root):
    """The last count of this project's open milestones: {id: {title, open, added, finished, grown}}."""
    return ((kept().get(str(root)) or {}).get("milestones")) or {}


def _plan_at(root, at):
    """The plan as last committed before `at`, or None where it had no commit by then."""
    sha = board.git(root, "log", "-1", f"--before=@{int(at)}", "--format=%H", "--", "ROADMAP.md").strip()
    if not sha:
        return None
    try:
        return board.roadmap(root, board.git(root, "show", f"{sha}:ROADMAP.md"))
    except Exception:
        return None


def _same(m, past):
    """The past plan's milestone that is this one: the same name, else the one sharing most of its items."""
    if past is None:
        return None
    same = next((p for p in past["milestones"] if p["id"] == m["id"]), None)
    if same is not None:
        return same
    ids = {i["id"] for i in m["items"]}
    share = lambda p: len(ids & {i["id"] for i in p["items"]})
    best = max(past["milestones"], key=share, default=None)
    return best if best is not None and share(best) else None


def count(root, now=None, road=None):
    """Each open milestone being worked (an item under way, or one finished in the last two weeks; Later and what comes
    after the version aside): {id: {title, open: [now, 1, 2 and 4 weeks back, None where it wasn't there], added,
    finished (over the last two weeks), grown: its open items grew in each of the last two weeks}}."""
    now = time.time() if now is None else now
    road = road or board.roadmap(root)
    pasts = {w: _plan_at(root, now - w * WEEK) for w in BACK if w}
    out = {}
    for m in road["milestones"]:
        if not m["items"] or all(i["state"] == "done" for i in m["items"]) or _later(m):
            continue
        then = {w: _same(m, p) for w, p in pasts.items()}
        opens = [sum(i["state"] != "done" for i in m["items"])] + [
            sum(i["state"] != "done" for i in then[w]["items"]) if then[w] else None for w in BACK if w]
        before = {i["id"]: i["state"] for i in then[2]["items"]} if then[2] else None
        added = finished = None
        if before is not None:
            added = sum(i["id"] not in before for i in m["items"])
            finished = sum(i["state"] == "done" and before.get(i["id"]) != "done" for i in m["items"])
        worked = finished or any(i["state"] == "doing" and not i.get("held") for i in m["items"])
        if not worked:
            continue
        o = opens
        grown = None not in o[:3] and o[2] > 0 and o[0] > o[1] > o[2]
        out[m["id"]] = {"title": m["title"], "open": o, "added": added, "finished": finished, "grown": grown}
    return out


def line(c):
    """A milestone's count in a few words, for the page and the brief."""
    ago = ("4 weeks ago", "2 weeks ago", "a week ago")
    o = c["open"]
    parts = [f"{ago[k]} {n}" for k, n in zip(range(3), (o[3], o[2], o[1])) if n is not None] + [f"now {o[0]}"]
    out = "Open items: " + " · ".join(parts)
    if c.get("added") is not None:
        out += f"; over two weeks {c['added']} added, {c['finished']} finished"
    return out + ("; grown two weeks running" if c.get("grown") else "")


def _name(mid, c):
    return f"{mid} — {c['title']}" if c.get("title") and mid.startswith("M") else (c.get("title") or mid)


def _tell(root, mid, c):
    """One quiet note to the project's lead; whether it went."""
    from . import mail
    text = (f"Colony's nightly count (no model): {_name(mid, c)} has grown two weeks running. {line(c)}. Your roadmap "
            "guide asks for a reckoning with the person at this point: how far its aim now looks, put to them as a card "
            "(ship what's whole and move the rest on, or take the longer road). Their word decides; this note closes "
            "nothing, and comes again for this milestone only after two more weeks.")
    try:
        mail.send(mail.address(root), text, quiet=True, by="colony")
    except Exception:
        try:
            board.add_note(root, None, text, author="colony", quiet=True, kind="maintenance")
        except Exception:
            return False
    return True


def check(now=None):
    """The daily check's element: each project's count kept, and a lead whose milestone grew two weeks running told,
    once in AGAIN. A project the person paused is left as it is."""
    now = time.time() if now is None else now
    was, out = kept(), {}
    for r in board.projects():
        if not r.exists() or board.paused(r):
            if str(r) in was:
                out[str(r)] = was[str(r)]
            continue
        try:
            got = count(r, now)
        except Exception:
            continue
        told = dict((was.get(str(r)) or {}).get("told") or {})
        for mid, c in got.items():
            if c["grown"] and now - told.get(mid, 0) >= AGAIN and _tell(r, mid, c):
                told[mid] = now
        out[str(r)] = {"at": now, "milestones": got, "told": told}
    from .codex_transfer import atomic_json
    board.home().mkdir(parents=True, exist_ok=True)
    atomic_json(_path(), out)
