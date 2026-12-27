"""The Inbox (R160): what waits on the person, one item at a time, in an order that is built in.

It reads the one definition of what waits (board.waiting_items, as the moments the person answers) and keeps only
what the person does to the stack, in each project's .board/inbox.jsonl: an item put at the bottom (Skip for now), one
hidden until a time (Hide until), and when an item with no time of its own was first seen.

The order: an item with a deadline leads once inside its window (the day before, unless its agent said longer), the
nearest deadline first; then the rest, the one that has waited longest first. Skip for now orders an item as if it had
just arrived; a deadline brings it back to the top within the hour, so nothing is missed at the bottom of the stack.
There is no urgent flag and no choice of sort: the order is the same for everyone who looks.

It comes in two parts (R188, the person's idea, Nov 24): Needs you, what holds a project until they answer (a decision,
a question, a choice in a console, a version to review), and Ready to try, finished work waiting for their OK alone,
which holds nothing. It opens on Needs you; each part keeps the order above and its own place. A third part, From
colony (R200, the person's idea, Nov 26), holds what colony itself asks, outside any project's cards; and a project's
chip shows its cards alone (the same day: to flip quickly to the project they're answering).
"""
import re
import time
import urllib.parse
from datetime import datetime
from pathlib import Path

from . import board, hours, pictures

RISE = 86400                 # a deadline leads the stack from this long before it, unless its gate says longer
BACK = 3600                  # a deadline item put at the bottom is back on top this soon, sooner as the deadline nears
SOONEST = 600


def clock():
    return board.epoch(board.now())


def stamp(ts):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts))


def moment(text, end=False):
    """A date or time an agent or the person wrote, as a timestamp on this machine's clock: HH:MM (today, or tomorrow
    once past), a local date-time (2026-11-13T16:00, or with a space), or a date alone (its start; its end for a
    deadline)."""
    from . import wakes
    text = str(text or "").strip()
    m = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", text)
    if m:
        y, mo, d = map(int, m.groups())
        try:
            return time.mktime((y, mo, d, 23 if end else 0, 59 if end else 0, 0, 0, 0, -1))
        except (ValueError, OverflowError):
            raise ValueError(f"{text} isn't a date: write it as 2026-11-13.")
    return wakes.moment(text, now=clock())


def window(text):
    """How long before its deadline an item leads the stack: 2h, 3d, 7d; a day when not said."""
    from . import wakes
    return wakes.duration(text) if text else RISE


def state(root):
    """What the person did to the stack in one project: {key: when put last}, {key: set aside until}, {key: first
    seen}."""
    last, later, seen = {}, {}, {}
    for ev in board.read(root, "inbox.jsonl"):
        k = ev.get("key")
        if ev["type"] == "last":
            last[k] = board.epoch(ev["at"])
        elif ev["type"] == "later":
            later[k] = board.epoch(ev["until"])
        elif ev["type"] == "back":
            later.pop(k, None)
        elif ev["type"] == "seen":
            seen.setdefault(k, board.epoch(ev["at"]))
    return last, later, seen


def away(root):
    """What the person set aside until a time that has not come: {key: until}. board.waiting_items leaves these out,
    so every view agrees: off the list until then, back by itself."""
    if not (Path(root) / ".board" / "inbox.jsonl").exists():
        return {}
    now = clock()
    return {k: until for k, until in state(root)[1].items() if until > now}


def put_last(root, keys):
    """Skip for now: the item goes behind the others and comes round again. Nothing is answered or hidden."""
    for key in keys:
        board.append(root, "inbox.jsonl", {"type": "last", "key": key, "at": board.now()})


def until(text):
    """When Hide until ends: hours from now ("2h"), "tomorrow" or "week" (as the person's day begins), a date (as that
    day begins), or a date and time on this machine's clock."""
    text = str(text or "").strip().lower()
    now = clock()
    if text in ("", "tomorrow"):
        return hours.next_day(now)
    if text == "week":
        return hours.next_day(now + 6 * 86400)
    if re.fullmatch(r"[1-9]\d?h", text):
        return now + int(text[:-1]) * 3600
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}[t ]\d{2}:\d{2}(:\d{2})?", text):
        try:
            at = time.mktime(datetime.fromisoformat(text.upper()).timetuple())
        except (ValueError, OverflowError):
            raise ValueError("That isn't a date and time.")
        if at <= now:
            raise ValueError("That time has passed: pick one still to come.")
        return at
    at = hours.next_day(moment(text) - 1)
    if at <= now:
        raise ValueError("Pick a day after today.")
    return at


def put_later(root, keys, text):
    """Hide until: the item is off the person's list everywhere until the time they chose, then back by itself. Its agent
    hears quietly, on its next turn, so it neither waits on an answer meanwhile nor asks again."""
    at = until(text)
    waiting = {w["key"]: w for w in board.waiting_items(root)}
    for key in keys:
        if key in waiting:
            board.append(root, "inbox.jsonl", {"type": "later", "key": key, "until": stamp(at), "at": board.now()})
    said = [waiting[k]["summary"] for k in keys if k in waiting]
    if said:
        gate = next((waiting[k]["gate"]["id"] for k in keys if k in waiting and waiting[k]["kind"] == "gate"), None)
        board.add_note(root, {"gate": gate} if gate else None,
                       f"The person set this aside until {time.strftime('%a %b %-d, %-I:%M %p', time.localtime(at))}: "
                       f"{board.short(said[0], 200)} It is off their list until then and comes back by itself: don't ask it "
                       "again meanwhile, and carry on with what doesn't depend on it.", author="colony", quiet=True)
    return at


def bring_back(root, keys):
    for key in keys:
        board.append(root, "inbox.jsonl", {"type": "back", "key": key, "at": board.now()})


def day(ts):
    """A day as the person reads it: today's and tomorrow's by name, another's with its date."""
    now, t = time.localtime(clock()), time.localtime(ts)
    if (t.tm_year, t.tm_yday) == (now.tm_year, now.tm_yday):
        return "today " + hours.at_clock(ts)
    return time.strftime("%a %b %-d, %-I:%M %p", t)


def waited(since, now):
    secs = max(0, now - since)
    if secs < 3600:
        return "under an hour"
    if secs < 2 * 86400:
        return f"{round(secs / 3600)} hour{'s' * (round(secs / 3600) != 1)}"
    return f"{round(secs / 86400)} days"


def _since(root, w, seen, told, now):
    """When one waiting item became the person's; one with no time of its own, when the Inbox first saw it."""
    if w["kind"] == "gate":
        return board.due_since(root, w["gate"])
    if w["kind"] == "ask":
        return board.epoch(w["ask"]["at"])
    if w["kind"] == "verify" and told.get(w["item"]["id"], {}).get("at"):
        return board.epoch(told[w["item"]["id"]]["at"])
    if w["key"] not in seen:
        board.append(root, "inbox.jsonl", {"type": "seen", "key": w["key"], "at": board.now()})
        seen[w["key"]] = now
    return seen[w["key"]]


def rank(x, now):
    """Where an entry stands: (0, its deadline) once inside its window, else (1, when it joined the back of the
    stack)."""
    by, last = x["by"], x["last"]
    if by is not None and now >= by - x["rise"]:
        if not last or now >= last + min(BACK, max(SOONEST, (by - last) / 2)):
            return (0, by)
    return (1, max(x["since"], last))


PARTS = {"needs": "Needs you", "try": "Ready to try", "colony": "From colony"}
BADGES = {"needs": " gate", "try": " try", "colony": " own"}


def stack(reg=None, part=None, *, waiting=None):
    """Every moment waiting on the person, across the projects that are running, in the Inbox's order; of one part
    (needs, try), given one."""
    reg = reg or board.registry()
    now, out = clock(), []
    for pid, p, _ in board.arranged(board.projects(reg)):
        if not p.exists() or board.paused(p):
            continue
        if waiting is None:
            groups = board.cards(p)                      # the counts count these too
        else:
            gone = away(p)
            rows = board.waiting_items(p, shelved=True)
            waiting[p] = (rows, gone)
            groups = board.cards_of(board.moments_of([w for w in rows if w["key"] not in gone]))
        if not groups:
            continue
        last, _, seen = state(p)
        told = board.ready_notes(p)
        for group in groups:
            if part and board.trying(group) != (part == "try"):
                continue
            gate = group[0]["gate"] if group[0]["kind"] == "gate" else {}
            out.append({"pid": pid, "root": p, "group": group, "keys": [w["key"] for w in group],
                        "since": min(_since(p, w, seen, told, now) for w in group),
                        "last": max((last.get(w["key"], 0) for w in group), default=0),
                        "by": board.epoch(gate["by"]) if gate.get("by") else None, "rise": gate.get("rise") or RISE})
    out.sort(key=lambda x: rank(x, now))
    return out


def dated_gates(root):
    return [g for g in board.gates(root) if not g["answer"] and g.get("not_yet")]


def set_aside(reg=None, *, waiting=None):
    """What is off the list until a date, soonest back first: what the person hid, and a gate its agent dated from a
    day to come. [(project, what, until, keys the person can bring back)]"""
    reg = reg or board.registry()
    now, out = clock(), []
    for pid, p, _ in board.arranged(board.projects(reg)):
        if not p.exists() or board.paused(p):
            continue
        rows, gone = waiting.get(p, ([], {})) if waiting is not None else ([], away(p))
        if gone:
            if waiting is None:
                rows = board.waiting_items(p, shelved=True)
            every = {w["key"]: w for w in rows}
            for key, at in gone.items():
                if key in every:
                    out.append((pid, p, every[key]["summary"], at, key))
        for g in dated_gates(p):
            out.append((pid, p, "has a question for a day to come: " + g["question"], board.epoch(g["not_yet"]), ""))
    return sorted(out, key=lambda x: x[3])


def glance_title(w):
    if w["kind"] == "gate":
        return w["gate"]["question"]
    if w["kind"] == "checkpoint":
        return w["checkpoint"]["outcome"]
    if w["kind"] == "verify":
        return w["item"]["what"]
    if w["kind"] == "ask":
        return w["ask"].get("question") or w["ask"]["text"]
    if w["kind"] == "choice":
        return (w["question"] or ["Choice in the console"])[-1]
    return "Review an unsent draft" if w.get("draft") else "Open the console"


def glance(reg=None, *, waiting=None):
    """Each running project's version at a glance, for the Overview (R258), in board order: what of it waits in the
    person's boxes (Needs you, Ready to try, set aside) and, on the version's lead, what is held, building and done.
    (It began as an outline at the top of the Inbox, R257; the person had it taken out, Dec 10: when a card was
    answered, the next one came up under it, and the top of the Inbox is for the next card.)"""
    from . import lead, progress
    out = []
    for pid, root, _ in board.arranged(board.projects(reg)):
        if not root.exists() or board.paused(root):
            continue
        project = {"pid": pid, "name": board.name_of(root), "versions": [], "groups": {}}
        if waiting is None:
            gone = away(root)
            rows = board.waiting_items(root, shelved=True)
        else:
            rows, gone = waiting.get(root, ([], {}))
        dated = dated_gates(root)
        shared = lead.read_group(root)
        current = progress.current(root) if shared else None
        versions = {v["id"]: v for v in ([current] if current else []) + (progress.reviews(root) if shared else [])}
        buckets = {ident: {} for ident in versions}
        membership = {item: ident for ident, v in versions.items() for item in v["items"]}
        # A newer current version takes precedence if it includes an item from an older review.
        if current:
            membership.update(dict.fromkeys(current["items"], current["id"]))
        plan = board.items(board.roadmap(root)) if rows or versions else {}
        cards = board.cards_of(board.moments_of([w for w in rows if w["key"] not in gone]))
        statuses = {w["key"]: "try" if board.trying(card) else "needs" for card in cards for w in card}
        future = [{"key": f"gate:{g['id']}", "kind": "gate", "gate": g} for g in dated]
        aside = {**gone, **{w["key"]: board.epoch(w["gate"]["not_yet"]) for w in future}}
        for w in [*rows, *future]:
            kind = w["kind"]
            iid = (w["gate"].get("item") if kind == "gate" else w["item"]["id"] if kind == "verify" else None)
            version = w["checkpoint"]["id"] if kind == "checkpoint" else membership.get(iid)
            groups = buckets.get(version, project["groups"])
            # a version to review sits under its own outcome already: the row names the act, not the outcome again; a
            # decision by its own question, as several can hang on one item (Backbone's 13, Dec 10, all read as the
            # item's one title)
            title = (glance_title(w) if kind == "gate" else plan[iid]["text"] if iid in plan else
                     "Review this version" if kind == "checkpoint" and version in buckets else glance_title(w))
            # an item's title to its first clause; a question whole as far as it goes ("42 of 42: put …" kept only "42 of 42")
            label = (board.short(board.plain(title), 64) if kind in ("gate", "ask") else
                     board.lead_clause(board.plain(title), 40))
            status = statuses.get(w["key"], "try" if kind == "verify" else "needs")
            row = {"id": iid, "key": w["key"], "kind": kind, "title": label}
            if w["key"] in aside:
                row.update(until=aside[w["key"]], status=status)
                status = "aside"
            groups.setdefault(status, []).append(row)
        owns_plan = shared and shared["lead"] == str(root.resolve())
        if owns_plan:
            held = progress.held_items(root)
            for ident, version in versions.items():
                for iid in version["items"]:
                    item = plan.get(iid)
                    if not item:
                        continue
                    state = item["state"]
                    version_hold = state == "verify" and iid in held
                    status = ("held" if item.get("held") or version_hold else
                              "building" if state in ("todo", "doing") else "done" if state == "done" else None)
                    if status:
                        row = {"id": iid, "title": board.lead_clause(board.plain(item["text"]), 40)}
                        if status == "held":
                            row["version_hold"] = version_hold
                        buckets[ident].setdefault(status, []).append(row)
        project["versions"] = [{"id": ident, "outcome": v["outcome"], "state": v["state"], "groups": buckets[ident]}
                               for ident, v in versions.items()
                               if buckets[ident] or (owns_plan and current and ident == current["id"])]
        if project["groups"] or project["versions"]:
            groups = [project["groups"], *(v["groups"] for v in project["versions"])]
            project["counts"] = {
                "needs": sum(not board.trying(card) for card in cards),
                "try": sum(board.trying(card) for card in cards),
                **{s: len({row["id"] for group in groups for row in group.get(s, [])})
                   for s in ("held", "building", "done")},
            }
            project["current"] = current if current and (owns_plan or buckets[current["id"]]) else None
            out.append(project)
    return out


KIND = {"gate": "a decision", "ask": "a question", "checkpoint": "a version to review", "choice": "a choice in its console",
        "screen": "its console", "verify": "ready for your OK"}


def shown_for(pid, root, iid):
    """What the project put in its showcase for this item, newest first, each one tap away: the report or the demo
    made for the person is on the card, not somewhere to go and find."""
    from . import opener, showcase
    out = []
    for x in showcase.versions(root):
        if x.get("item") != iid or not x.get("link"):
            continue
        got = opener.entry_link(pid, root, x)
        if got:
            out.append(f"<a class='open' href='{board.e(got[0])}'{opener.NEW_TAB if got[1] else ''}>"
                       f"Open: {board.e(x['title'])}</a>")
    return "".join(out[:3])


def spoken(x):
    """A card as the player reads it, by its ▷, in its project's voice, all of it: whose it is, what kind of thing
    and how long it has waited, its deadline, the item it belongs to, then what the card puts to the person. As a
    reply is read: no code, a link as its words, an address as "the link", and a roadmap item's title. Left to
    the page: its buttons and links, and which consultant raised a point. A console's screen is not for the ear, so
    that card only says where."""
    p, group, w, now = x["root"], x["group"], x["group"][0], clock()
    name, wait = board.name_of(p), f"waiting {waited(x['since'], now)}"
    said = [f"{name} needs you in its console." if w["kind"] == "screen" else f"{name}, {wait}." if w["kind"] == "verify"
            else f"{name}, {KIND.get(w['kind'], w['kind'])}, {wait}."]     # a sign-off says what it is itself
    if x["by"] is not None:
        said.append(f"{'Was due' if now > x['by'] else 'Due'} {day(x['by'])}.")
    item = w["gate"].get("item") if w["kind"] == "gate" else w["item"]["id"] if w["kind"] == "verify" else None
    titles = board.item_names(p)
    if item in titles:
        said.append(f"About {item}.")
    if w["kind"] == "gate":
        said.append(board.gate_spoken(w["gate"], p))
    elif w["kind"] == "choice":
        shown = [o for o in w["options"] if not re.match(r"(?:[☐☑] )?(?:type something|chat about this)", o, re.I)]
        said += list(w["question"]) + ["The choices: " + "; ".join(shown) + "."]
    elif w["kind"] == "ask":
        said.append(w["ask"]["text"])
        q = w["ask"].get("question")
        if q and not " ".join(w["ask"]["text"].split()).rstrip(" *_").endswith(q):
            said.append(q)                                # its question, last (R199)
    elif w["kind"] == "checkpoint":
        c = w["checkpoint"]
        checked = (c.get("candidate") or {}).get("checks")
        said += [c.get("outcome") or "", f"Checked: {checked}" if checked else "",
                 f"For you to look at: {c['check']}" if c.get("check") else "",
                 (c.get("candidate") or {}).get("ask") or ""]          # what their Approve answers, last (R199)
    for it in (y["item"] for y in group if y["kind"] == "verify"):
        said.append(f"Ready for your OK: {it['what']}")
        if it.get("check"):
            said.append(f"To check: {it['check']}")
        if it.get("ask"):
            said.append(it["ask"])                        # what their Approve answers, last (R199)
    text = board.spoken_text("\n\n".join(t.strip() for t in said if t and t.strip()), p)
    return board.speak_items(board.no_addresses(text), p, titles)


def play_button(x):
    """▷ on a card: its words go to the board's player, read in the project's own voice (its pinned one, else the
    colony's), as a ▷ under a reply in Chat is."""
    from . import voice
    e, p = board.e, x["root"]
    t = "i" + board.hashlib.sha1(",".join(x["keys"]).encode()).hexdigest()[:10]
    return (f"<button type='button' class='inplay' data-p='{x['pid']}' data-name='{e(board.name_of(p))}' "
            f"data-voice='{e(board.voice_of(x['pid'], p)[0])}' data-kokoro='{1 if voice.ready() else 0}' data-t='{t}' "
            f"data-say='{e(spoken(x))}' aria-label='Read this aloud'>{board.ICONS['play']}</button>")


def holds(group):
    """What a card holds, as its heading says it: a card with a question and the tries put beside it says so, and how
    many, since each is answered in its own place (the person, Dec 12: six Approves in one card read as one)."""
    tries = sum(w["kind"] == "verify" for w in group)
    if len(group) == 1 or not tries:
        return KIND.get(group[0]["kind"], group[0]["kind"])
    ready = ("one" if tries == 1 else str(tries)) + " ready for your OK"
    return ("a question and " + ready) if tries < len(group) else ready


def card(x, back="/inbox", *, settings=None):
    """One entry as the person meets it: whose it is, how long it has waited, its deadline, everything to judge it by,
    its answers, then the two ways to put it off."""
    e, now = board.e, clock()
    pid, p, group, w = x["pid"], x["root"], x["group"], x["group"][0]
    hidden = (f"<input type='hidden' name='p' value='{pid}'><input type='hidden' name='back' value='{e(back)}'>"
              f"<input type='hidden' name='key' value='{e(','.join(x['keys']))}'>")
    due = ""
    if x["by"] is not None:
        due = (f"<span class='due{' near' if now >= x['by'] - x['rise'] else ''}'>"
               f"{'Was due' if now > x['by'] else 'Due'} {e(day(x['by']))}</span>")
    head = pictures.heading(
        p, f"<span class='muted'>{e(holds(group))} · waiting {e(waited(x['since'], now))}"
           f"{"<span class='inleft'></span>" if len(group) > 1 else ''}</span>{due}",
        board.moment_clock(group, settings) + play_button(x))
    item = w["gate"].get("item") if w["kind"] == "gate" else w["item"]["id"] if w["kind"] == "verify" else None
    extra = ""
    if item:
        it = board.items(board.roadmap(p)).get(item)
        shown = shown_for(pid, p, item)
        extra = ("<div class='inabout'>" + (f"<a href='/item?{board.project_query(p)}&id={e(item)}'>About: "
                 f"{e(board.short(board.plain(it['text']), 110))}</a>" if it else "") + shown + "</div>")
    body = board.moment_html(pid, p, group, back, label=False, fold=False, heading=False)
    # two ways to put it off, each saying what it does. Hours first, then days; the time picker shows only once asked for
    # (board.py's .inlater), filled in: an empty one is a blank grey oval on a phone, and one more thing to explain.
    local = lambda ts: time.strftime("%Y-%m-%dT%H:%M", time.localtime(ts))
    picks = "".join(f"<option value='{n}h'>{n} hour{'s' * (n != 1)} from now</option>" for n in (1, 2, 3, 4, 6, 8, 12))
    foot = (f"<div class='infoot'><form method='post' action='/inbox/last'>{hidden}"
            "<button class='quiet' title='To the bottom of the stack: it comes round again after the others'>Skip for now</button></form>"
            f"<form method='post' action='/inbox/later' class='inlater'>{hidden}"
            f"<label>Hide until <select name='until'>{picks}<option value='tomorrow' selected>tomorrow</option>"
            "<option value='week'>a week from now</option><option value='date'>a time I pick…</option></select></label>"
            f"<input type='datetime-local' name='date' aria-label='Hide until this time' "
            f"value='{local((now // 3600 + 2) * 3600)}' min='{local(now)}'>"
            "<button class='quiet' title='Off your list until then, then back by itself'>Hide</button></form></div>")
    check = ("<div class='incheckwrap'><span class='incheck' role='img' aria-label='Answer sent'>"
             "<svg viewBox='0 0 48 48' fill='none' stroke='currentColor' stroke-width='5' stroke-linecap='round' "
             "stroke-linejoin='round'><path pathLength='1' d='M8 25l10 10L40 13'/></svg></span></div>")
    return f"<div class='card incard'{pictures.tint(p)}>{head}{extra}{body}{foot}{check}</div>"


def place(text):
    """A place in the stack from the address (?at=3), counted from 1; anything else is the top."""
    try:
        return max(1, int(text or 1))
    except ValueError:
        return 1


def where(at, part="needs", only=""):
    """The address of a place in a part of the stack, of one project's cards given its folder's name (only): the top
    of Needs you is the Inbox itself."""
    q = ([("tab", part)] if part != "needs" else []) + ([("n", only)] if only else []) + ([("at", str(at))] if at > 1 else [])
    return "/inbox" + ("?" + urllib.parse.urlencode(q, quote_via=urllib.parse.quote, safe="") if q else "")


def glance_html(projects, links):
    """The Overview's tree of each project's version (R258), its rows linked to their cards and roadmap."""
    e = board.e
    labels = {"needs": "Needs you", "try": "Ready to try", "held": "Held", "aside": "Set aside",
              "building": "Building", "done": "Done"}

    def groups_html(pid, groups, version=None):
        out = []
        for status, label in labels.items():
            rows = groups.get(status, [])
            if not rows:
                continue
            titles = []
            for row in rows:
                tooltip = f" title='{e(row['id'])}'" if row["id"] else ""
                title = e(row["title"])
                if status in ("needs", "try"):
                    href = links.get((pid, row["key"]), f"/?p={pid}&view=chat")
                    titles.append(f"<li><a href='{e(href)}'{tooltip}>{title}</a></li>")
                elif status in ("held", "building"):
                    titles.append(f"<li><a href='/?p={pid}&amp;view=roadmap'{tooltip}>{title}</a></li>")
                elif status == "aside":
                    date = time.strftime("%a %b %-d", time.localtime(row["until"]))
                    titles.append(f"<li class='glance-{row['status']}'{tooltip}>{title} <span>· set aside until {e(date)}</span></li>")
                else:
                    titles.append(f"<li{tooltip}>{title}</li>")
            items = "<ul>" + "".join(titles) + "</ul>"
            if status == "done":
                ident = e(version["id"]) if version else ""
                out.append(f"<details class='glance-done' data-k='glance-done-{pid}-{ident}'>"
                           f"<summary>✓ {len(rows)} done</summary>{items}</details>")
            else:
                if status == "held" and all(row["version_hold"] for row in rows):
                    label = "Held for version review" if version and version["state"] == "review" else "Held until the version is presented"
                out.append(f"<div class='glance-group glance-{status}'><b>{label}</b>{items}</div>")
        return "".join(out)

    out = []
    for p in projects:
        pid = p["pid"]
        body = []
        for v in p["versions"]:
            outcome = board.lead_clause(board.plain(v["outcome"]), 54)
            heading = "" if len(p["versions"]) == 1 and p["current"] else f"<b>{e(outcome)}</b>"
            groups = groups_html(pid, v["groups"], v)
            if heading or groups:
                body.append(f"<div class='glance-version'>{heading}{groups}</div>")
        body.append(groups_html(pid, p["groups"]))
        out.append(f"<div class='glance-branches'>{''.join(body)}</div>" if any(body) else "")
    return "".join(out)


def tabs(part, counts, base):
    """The Inbox's parts, each with its count (R188): what needs the person glows, what is ready to try doesn't; From
    colony (R200) is there at 0 too, as its icon in the bar is (Nov 29). Each opens on every project's cards, its icon
    and colour those of the bar's link to it (R208)."""
    def tab(key):
        n = counts[key]
        return (f"<a class='intab {key}{' on' if key == part else ''}' href='{where(1, key)}'>{board.INBOX_ICONS[key]}{PARTS[key]}"
                f"<span class='badge{BADGES[key]}'{'' if n else ' hidden'}>{n}</span></a>")
    return f"<div class='intabs' data-tab='{part}' data-base='{board.e(base)}'>{''.join(tab(k) for k in PARTS)}</div>"


def handle(reg):
    """How the Inbox's address names a project (n=): by its folder's name, or by its whole path where another
    project's folder has the same name, so the two keep their own chips and cards."""
    names = [p.name for p in board.projects(reg)]
    return lambda p: p.name if names.count(p.name) < 2 else str(p)


def chips(reg, part, entries, only):
    """One project's cards at a tap (R200, the person, Nov 26): All, then each project with cards in this part, in the
    board's order and its own colour, with its count. Shown where two or more projects have some, or one is chosen."""
    e, by, key = board.e, {}, handle(reg)
    for x in entries:
        by.setdefault(key(x["root"]), [x["root"], 0])[1] += 1
    if len(by) < 2 and not only:
        return ""
    order = [p for _, p, _ in board.arranged(board.projects(reg))]
    if only and only not in by:                       # its cards all answered: still shown, chosen, at 0
        by.update({key(p): [p, 0] for p in order if key(p) == only})
    rank = {key(p): k for k, p in enumerate(order)}

    def chip(name, label, n, p=None):
        tint = board.PALETTE.get(board.colour(p)) if p else None
        style = f" style='--pc:{tint[0]};--pcd:{tint[1]}'" if tint else ""
        return (f"<a class='inchip{' on' if name == only else ''}'{style} href='{where(1, part, name)}'>"
                f"{'<i></i>' if p else ''}{e(label)}<span class='badge'>{n}</span></a>")
    return ("<div class='inchips'>" + chip("", "All", len(entries)) + "".join(
        chip(name, board.name_of(p), n, p) for name, (p, n) in sorted(by.items(), key=lambda kv: rank.get(kv[0], 1e9)))
        + "</div>")


def steps(entries, at, part="needs", only=""):
    """The count line, and the way through the stack (R172): ‹ and › one place back and on, greyed at the ends, and the
    count itself a picker of every card by its place and project. The order is the stack's; only where you stand moves."""
    e, n = board.e, len(entries)
    if n == 1:
        return "<p class='incount' data-at='1'><b>1 of 1</b> · <a href='/needs-you'>See all</a></p>"

    def arrow(to, label, glyph):
        if 1 <= to <= n:
            return f"<a class='instep' href='{where(to, part, only)}' aria-label='{label}'>{glyph}</a>"
        return f"<span class='instep off' aria-hidden='true'>{glyph}</span>"
    options = "".join(f"<option value='{k}'{' selected' if k == at else ''}>{k} of {n} · {e(board.name_of(x['root']))}</option>"
                      for k, x in enumerate(entries, 1))
    return (f"<div class='incount innav' data-at='{at}'>{arrow(at - 1, 'Previous card', '‹')}"
            f"<form method='get' action='/inbox' class='inpick'>"
            + ("<input type='hidden' name='tab' value='try'>" if part == "try" else "")
            + (f"<input type='hidden' name='n' value='{e(only)}'>" if only else "")
            + f"<select name='at' aria-label='Go to a card'>{options}</select>"
            f"<noscript><button class='quiet'>Go</button></noscript></form>"
            f"{arrow(at + 1, 'Next card', '›')}<a class='inall' href='/needs-you'>See all</a></div>")


def html(reg, at=1, part="needs", only=""):
    """The Inbox's own part of its page: its parts, the projects' chips, the count and the way through the one shown,
    the card at that place (the top unless the person moved), and what is set aside; or what colony itself asks."""
    e = board.e
    waiting = None if part == "colony" else {}
    everything = stack(reg, waiting=waiting)
    needs = [x for x in everything if not board.trying(x["group"])]
    tries = [x for x in everything if board.trying(x["group"])]
    own = board.own_rows()
    key = handle(reg)
    selected = None
    if only and part != "colony":
        # Dec 10, 2026: registering a second shared folder broke existing ?n=shared bookmarks.
        # Accept the old name for the first project in registry order, and always accept exact paths.
        selected = next((p for p in board.projects(reg) if only in (str(p), p.name)), None)
        if selected is not None:
            only = key(selected)
    base = where(1, part, only)
    out = [board.notices_html(base), tabs(part, {"needs": len(needs), "try": len(tries), "colony": own}, base)]
    if part == "colony":                              # colony's own (R200): its third count, apart from the projects'
        cards = board.colony_cards(base)              # each with its answers in place (the person, Nov 26)
        reminders = board.notices_html(base, inbox_only=True)
        out.append(reminders)
        if cards:
            out.append("<p class='muted intry'>Colony itself asks these, apart from any project.</p>" + cards)
        elif not reminders:
            out.append("<p class='muted'>Nothing from colony waits on you.</p>")
        return "".join(out)
    pool = tries if part == "try" else needs
    out.append(chips(reg, part, pool, only))
    entries = [x for x in pool if key(x["root"]) == only] if only else pool
    named = board.name_of(selected) if selected is not None else only
    aside = [a for a in set_aside(reg, waiting=waiting) if not only or key(a[1]) == only]
    if part == "try" and entries:
        if any(x["group"][0]["kind"] == "checkpoint" for x in entries):
            out.append("<p class='muted intry'>Review builds stay fixed while projects work on other changes. "
                       "Approving a build here doesn’t publish it.</p>")
        else:
            out.append("<p class='muted intry'>Finished work waiting for your OK. Nothing waits on these: the projects go on past them.</p>")
    if entries:
        at = min(place(at), len(entries))             # past the end (the last ones answered): the last
        out.append(steps(entries, at, part, only))
        out.append(card(entries[at - 1], where(at, part, only), settings=reg["settings"]))
    elif only:
        out.append(f"<p class='muted'>Nothing from {e(named)} {'is ready to try' if part == 'try' else 'needs you'}.</p>")
    elif part == "try":
        out.append("<p class='muted'>Nothing is ready to try.</p>")
    else:
        out.append(f"<p class='muted'>{'No project needs you.' if own else 'Nothing needs you.'}"
                   + (f" <a href='{where(1, 'try')}'>{len(tries)} ready to try →</a>" if tries else "")
                   + (f" <a href='{where(1, 'colony')}'>{own} from colony →</a>" if own else "") + "</p>")
    see = ""
    if part == "needs" and not only:
        from . import workspace_page
        see = workspace_page.new_to_see(reg, base)
    if aside:
        rows = "".join(
            f"<div class='inaside'><span>{e(board.name_of(p))} {e(board.short(what, 120))} "
            f"<span class='muted'>· back {e(day(at))}</span></span>"
            + (f"<form method='post' action='/inbox/back'><input type='hidden' name='p' value='{pid}'>"
               f"<input type='hidden' name='back' value='{e(base)}'><input type='hidden' name='key' value='{e(key)}'>"
               "<button class='quiet'>Bring back</button></form>" if key else "") + "</div>"
            for pid, p, what, at, key in aside)
        out.append(f"<details class='more' data-k='inaside'><summary>{len(aside)} set aside until later</summary>{rows}</details>")
    return "".join(out) + see


# ▷ on the card: a tap reads it; on the one being read, ❚❚ holds it and ▷ goes on from where it stopped (as under a
# reply in Chat). It has no page to follow to, so the Inbox stays where it is while it is read.
PLAY = """
(() => { const box = document.getElementById('inbox'), ICON = @ICON@; if (!box) return;
  const P = () => window.colonyPlayer, of = (b) => P() && P().of(b.dataset.name, b.dataset.p);
  box.addEventListener('click', (ev) => { const b = ev.target.closest('button.inplay'); if (!b || !P()) return;
    const s = of(b);
    if (s && s.t === b.dataset.t) return P().hold(s.playing && !s.paused);
    P().read({key: b.dataset.p, name: b.dataset.name, href: '', kvoice: b.dataset.voice, kokoro: b.dataset.kokoro === '1'},
      [{t: b.dataset.t, k: b.dataset.t, at: '', text: b.dataset.say}]); });
  setInterval(() => { box.querySelectorAll('button.inplay').forEach((b) => { const s = of(b), on = s && s.playing && s.t === b.dataset.t;
    const st = !on || s.paused ? 'play' : s.loading ? 'load' : 'pause';
    if (b.dataset.on !== st) { b.dataset.on = st; b.innerHTML = ICON[st]; } }); }, 400);
})();
""".replace("@ICON@", board.json.dumps({k: board.ICONS[k] for k in ("play", "pause", "load")}))


# The picker goes to the card chosen as it is chosen; without script, its Go button does.
PICK = """
(() => { const box = document.getElementById('inbox'); if (!box) return;
  box.addEventListener('change', (ev) => { const s = ev.target.closest('.inpick select'); if (!s) return;
    const q = new URLSearchParams(new FormData(s.form));        // its part (R188) and its project's chip (R200)
    if (q.get('at') === '1') q.delete('at');
    const to = '/inbox' + (String(q) ? '?' + q : '');
    if (window.colonyNav) colonyNav.go(to); else location.href = to; });
})();
"""


# The check sits beside the stack so the next card can replace this one without cutting the animation short.
ANSWER = r"""
(() => {
  const stack = document.getElementById('inbox');
  // A card holding several answers (a question and the tries put beside it) is answered part by part: each answer is
  // checked in its own place, and the card stays until its last (the person, Dec 12: a check over the whole card, then
  // the same card back with one part fewer, six times over, was disorienting).
  const PARTS = '.ready, form[action="/reply"]';
  const said = (form, button) => (form.getAttribute('action') === '/reply' ? 'Sent to its console'
    : button?.name === 'verdict' && button.value === 'not-yet' ? 'Sent back' : 'Approved')
    + ((form.querySelector('[name=text]')?.value || '').trim() ? ', with your note' : '');
  const answered = (card, part, form, button) => {
    const mark = document.createElement('p'); mark.className = 'inpartsaid'; mark.setAttribute('role', 'status');
    const tick = document.createElement('span'); tick.className = 'incheck'; tick.textContent = '✓';
    mark.append(tick, ' ' + said(form, button));
    part.classList.remove('inpartsending'); part.classList.add('inpartdone');
    if (form.id) card.querySelector(`button[form="${CSS.escape(form.id)}"]`)?.closest('.sendwith')?.remove();
    form.replaceWith(mark);
    const done = card.querySelectorAll('.inpartsaid').length, left = card.querySelectorAll('.ready:not(.inpartdone), form[action="/reply"]').length;
    const count = card.querySelector('.inleft'); if (count) count.textContent = ` · ${done} answered, ${left} left`;
  };
  window.colonyInboxAnswer = async (card, form, button, note, saved) => {
    const open = [...card.querySelectorAll(PARTS)].filter((x) => !x.classList.contains('inpartdone'));
    const part = open.length > 1 ? open.find((x) => x === form || x.contains(form)) : null;
    const check = card.querySelector('.incheckwrap');
    const release = button?.hasAttribute('data-release');
    if (part) {
      if (part.classList.contains('inpartsending')) return;
      part.classList.add('inpartsending');
    } else {
      if (card.classList.contains('inanswered')) return;
      card.classList.add('inanswered');
      document.querySelector('#inbox + .incheckwrap')?.remove();
      if (!release) stack.after(check);  // wait for account confirmation before showing success
    }

    const hidden = (name, value) => {
      const input = document.createElement('input'); input.type = 'hidden'; input.name = name; input.value = value;
      form.append(input);
    };
    // The same form can still be sent normally if the fetch fails. Its receipt covers both requests.
    hidden('card_delivery', Array.from(crypto.getRandomValues(new Uint8Array(16)), (n) => n.toString(16).padStart(2, '0')).join(''));
    if (button?.name) hidden(button.name, button.value);
    if (note) {
      const words = note.value.trim(), file = note.form.querySelector('input[type=file]');
      if (words) hidden('comment', words);
      if (file?.files.length) { form.append(file); form.enctype = 'multipart/form-data'; }
    }
    const data = new FormData(form), was = location.href;
    const words = (note ? note.value : form.querySelector('input[name=text]:not([type=hidden])')?.value || '').trim();
    const multipart = [...data.values()].some((x) => x instanceof File && x.name);
    const body = multipart ? data : new URLSearchParams([...data].filter(([, value]) => typeof value === 'string'));

    let next, ok = false;
    try {
      await saved;
      // the attribute, not form.action: a version's Approve and Request corrections are buttons named action, which
      // form.action returns in its place, and every approval went to /[object RadioNodeList] (Dec 10)
      const r = await fetch(form.getAttribute('action'), {method: 'POST', body, headers: {'X-Colony-Inbox': 'fragment'}});
      if (release && r.status === 409) {
        const box = form.closest('.gatechoices');
        box.querySelector('.hold-warning').textContent = 'The account could not be confirmed. Nothing ran.';
        button.disabled = true;
        card.classList.remove('inanswered');
        if (note) {
          const file = form.querySelector('input[type=file]');
          if (file) note.form.append(file);
        }
        form.querySelectorAll('input[name=comment], input[name=card_delivery]').forEach(el => el.remove());
        return;
      }
      ok = r.ok;
      if (!part && r.ok && r.redirected && new URL(r.url).pathname === '/inbox') {
        // Like keepCurrent, keep the container so its delegated controls still work.
        next = new DOMParser().parseFromString(await r.text(), 'text/html').getElementById('inbox');
      }
    } catch (e) {}
    if (!stack.isConnected) { check.remove(); return; }
    if (part && ok) return answered(card, part, form, button);
    if (!next) {
      HTMLFormElement.prototype.submit.call(form);
      return;
    }
    if (release) stack.after(check);
    const playing = check.getAnimations({subtree: true});
    Promise.allSettled(playing.map(a => a.finished)).then(() => check.remove());
    stack.innerHTML = next.innerHTML;
    const base = stack.querySelector('.intabs').dataset.base;
    const at = Number(stack.querySelector('.incount')?.dataset.at || 1);
    const to = at > 1 ? base + (base.includes('?') ? '&' : '?') + 'at=' + at : base;
    history.replaceState(history.state, '', to);
    window.colonyUndo(form, button, words, was);
    const scroll = () => {
      const incoming = stack.querySelector('.incard');
      if (incoming) incoming.scrollIntoView({block: 'start', behavior: 'instant'});
      else scrollTo(0, 0);
    };
    if (window.colonyReadingFollow) colonyReadingFollow.programmatic(scroll); else scroll();
  };
})();
"""


def container(html):
    return f"<div id='inbox'>{html}</div>"


def page(reg, at=1, part="needs", only=""):
    feed = "/inbox/feed" + where(1, part, only)[len("/inbox"):]
    return board.shell(reg, board.NEEDS_PAGE,
                       "<h1>Inbox</h1>" + container(html(reg, at, part, only))
                       + f"<script>{board.KEEP_CURRENT}const inboxBox = document.getElementById('inbox');"
                       f"keepCurrent(inboxBox, {board.json.dumps(feed)}, null, null, () => !!inboxBox.querySelector('.incard'));"
                       f"{PLAY}{PICK}{ANSWER}</script>")
