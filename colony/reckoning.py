"""A milestone's count (R244): its open items now and one, two and four weeks back, and what was added and finished
over the last two, for each open milestone with activity. An agent sees its plan as it stands, never its trend, so
colony counts it: once a night, in the daily check (maintenance.py), with no model, from the plan's own history in git.
The figures are kept for the roadmap page and the plan reading's brief (architect.py), as information for the
reckoning at a milestone's close. Growth alone asks nothing of anyone: some milestones are long by design (the
person's word, Dec 9, which retired the note that once went to a lead past two weeks of growth). What the count does
tell is a close: a milestone counted one night and closed the next, where the vision has yet to move to one screen."""
import json
import re
import time

from . import board

WEEK = 7 * 86400
BACK = (0, 1, 2, 4)                       # weeks back the count looks
LATER = re.compile(r"later\b", re.I)


def _later(m):
    """## Later, or a section named for after the version (## After real use: …), not one being reached."""
    numbered = re.fullmatch(r"M\d+(?:\.\d+)?", m["id"])
    return bool(LATER.match((m["title"] or "").strip()) or LATER.match(m["id"])
                or (not numbered and re.match(r"after\b", m["id"], re.I)))


def _path():
    return board.home() / "reckoning.json"


def kept():
    """{root: {at, milestones: {id: figures}}}: the last night's count."""
    try:
        got = json.loads(_path().read_text())
    except (OSError, ValueError):
        return {}
    return got if isinstance(got, dict) else {}


def figures(root):
    """The last count of this project's open milestones: {id: {title, open, added, finished}}."""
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
    """Each open milestone with activity (an item under way, or one added or finished in the last two weeks; Later and what comes
    after the version aside): {id: {title, open: [now, 1, 2 and 4 weeks back, None where it wasn't there], added,
    finished (over the last two weeks)}}."""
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
        worked = added or finished or any(i["state"] == "doing" and not i.get("held") for i in m["items"])
        if not worked:
            continue
        out[m["id"]] = {"title": m["title"], "open": opens, "added": added, "finished": finished}
    return out


def line(c):
    """A milestone's count in a few words, for the page and the brief."""
    ago = ("4 weeks ago", "2 weeks ago", "a week ago")
    o = c["open"]
    parts = [f"{ago[k]} {n}" for k, n in zip(range(3), (o[3], o[2], o[1])) if n is not None] + [f"now {o[0]}"]
    out = "Open items: " + " · ".join(parts)
    if c.get("added") is not None:
        out += f"; over two weeks {c['added']} added, {c['finished']} finished"
    return out


def _closes(root, road, was, got):
    """A milestone counted last night that has closed since (every item finished, the person's try among them), in a
    project whose vision is still past one screen: its lead is handed the move to the five parts once, then, by name.
    The when once lived only in mail, which leaves a lead's context; in a nest with a flagship the move is the nest's,
    its chart's next leg first (R243, the architect's reading of Dec 9)."""
    from . import nest, vision
    if not vision.past_screen(road["vision"]):
        return
    shut = [m for m in road["milestones"] if m["id"] in was and m["id"] not in got and m["items"]
            and all(i["state"] == "done" for i in m["items"])]
    if not shut:
        return
    names = ", ".join(f"{m['id']} ({m['title']})" if m["title"] else m["id"] for m in shut)
    text = (f"{names} closed since colony's last count: every item is finished. Your vision is not yet on one screen in "
            "the five parts (vision.md), so this close is when it moves, with the person, after their try, its result "
            "written under the milestone; then lay the next milestones as finished versions from that result. What leaves "
            "the vision keeps their words, and `colony vision --file` lists any of their quoted words it then finds nowhere.")
    name = nest.nest_of(root)
    lead = nest.flagship(name) if name else None
    if lead and nest.is_flagship(root):
        text += (f" As the {name} nest's flagship, go through the chart's next leg with the person first, with the "
                 "reckoning for every member on one card; each member's own move follows from it.")
    elif lead:
        text += (f" In the {name} nest, {lead.name}, its flagship, first goes through the chart's next leg with the "
                 "person, with the reckoning for every member on one card; your five parts and next version then come as "
                 "your own proposal, drawn from the shared vision and that leg, marked as yours until they confirm.")
    board.add_note(root, None, text, author="colony", quiet=True, kind="maintenance")


def check(now=None):
    """The daily check's element: each project's count kept. A project the person paused is left as it is."""
    now = time.time() if now is None else now
    was, out = kept(), {}
    for r in board.projects():
        if not r.exists() or board.paused(r):
            if str(r) in was:
                out[str(r)] = was[str(r)]
            continue
        try:
            road = board.roadmap(r)
            got = count(r, now, road)
        except Exception:
            continue
        try:
            _closes(r, road, (was.get(str(r)) or {}).get("milestones") or {}, got)
        except Exception:
            pass
        out[str(r)] = {"at": now, "milestones": got}
    from .codex_transfer import atomic_json
    board.home().mkdir(parents=True, exist_ok=True)
    atomic_json(_path(), out)
