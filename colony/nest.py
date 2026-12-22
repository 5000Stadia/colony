"""Nests: projects that share a purpose share a nest, as an ant colony spreads over several nests.

A nest is a label several projects carry (one nest per project) and, optionally, a shared vision in the person's
words: the why its projects build toward together, which each member's own vision serves. Each member knows its
nestmates and that shared vision; a project outside the nest sees none of it. Much lighter than a shared project:
no shared roadmap. A member may coordinate priorities for named outcomes. Kept in nests.json in colony's home, keyed by project path, so a
project closed and reopened (colony track) is still in its nest.

A nest can have one flagship (R246): the member that holds its whole with the person. Its posture is in what it hears
at each session start (POSTURE); its nestmates hear who it is (MATES). It gathers and relays; it decides nothing that
is the person's.
"""
import hashlib
import json
import re
import secrets
import time
from contextlib import contextmanager
from pathlib import Path

from . import board


def _path():
    return board.home() / "nests.json"


@contextmanager
def _locked():
    """One change to nests.json at a time: two tellings can't both pass the once-only check."""
    import fcntl
    board.home().mkdir(parents=True, exist_ok=True)
    with (board.home() / "nests.lock").open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield


POSTURE = ("As its flagship, this project holds the nest's whole with the person: the shared vision, and the nest's "
           "chart (each member's next finished version tied to what the nest's next real-world step needs). It builds no "
           "member's part. Leave local work to its builder. Weigh changes to shared outcomes. Where a "
           "decision touches more than one member, it brings the person one card for all of them. It gathers and relays; "
           "what is the person's to decide stays theirs.")
MATES = ("{flagship} is its flagship: it holds the nest's shared vision and chart with the person. Where there is a "
         "chart, this project's next finished version is what the nest's next landfall needs of it. Work directly on local tasks. "
         "Use the closest responsible lead for shared decisions. Avoid duplicate questions to the person.")


def nests():
    """{name: {"members": [path, ...], "vision": text, "history": [...], "flagship": path}}"""
    try:
        return json.loads(_path().read_text())
    except (OSError, ValueError):
        return {}


def _save(data):
    board.home().mkdir(parents=True, exist_ok=True)
    tmp = _path().with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2))
    tmp.replace(_path())


def _keeps(n):
    """A nest stays while it has projects, a shared vision or standards: what the person gave it isn't lost."""
    return bool(n.get("members") or n.get("vision") or n.get("standards"))


def _selves(root):
    """A project's own path, and, for an agent sharing another project's folder (a new lead's own entry), that
    project's: the nest knows it by the project's (Nov 24: a new lead read that its project was in no nest)."""
    from . import lead
    key = str(Path(root).resolve())
    g = lead.read_group(key)
    return [key] + ([g['canonical']] if g and g['canonical'] != key else [])


def nest_of(root):
    """The name of the nest this project is in, or None."""
    data = nests()
    for key in _selves(root):
        name = next((name for name, n in data.items() if key in n.get("members", [])), None)
        if name:
            return name
    return None


def flagship(name):
    """The nest's flagship, as a path, or None."""
    f = nests().get(name, {}).get("flagship")
    return Path(f) if f else None


def is_flagship(root):
    name = nest_of(root)
    f = nests().get(name, {}).get("flagship") if name else None
    return bool(f) and f in _selves(root)


def set_flagship(name, root):
    """Mark a member its nest's flagship: one per nest, so marking another moves it. It hears its posture, and its
    nestmates hear who leads. False where it already was."""
    key = str(Path(root).resolve())
    with _locked():
        data = nests()
        if name not in data:
            raise ValueError(f"No nest named {name}.")
        if key not in data[name].get("members", []):
            raise ValueError(f"{Path(root).name} is not in the {name} nest: colony nest {name} {Path(root).name} first.")
        if data[name].get("flagship") == key:
            return False
        data[name]["flagship"] = key
        _save(data)
    board.add_note(root, None, f"This project is now the {name} nest's flagship. {POSTURE}", author="colony", quiet=True)
    for m in nestmates(root):
        if m.is_dir():
            board.add_note(m, None, f"In the {name} nest, " + MATES.format(flagship=Path(root).name), author="colony",
                           quiet=True)
    return True


def leadership_lines(n):
    lines = []
    for row in n.get("leadership", []):
        lead = Path(row["lead"]).name
        members = ", ".join(Path(p).name for p in row["projects"])
        if row.get("direction"):
            lines.append(f"{lead} guides {members} · {row['scope']} (ongoing)")
        else:
            lines.append(f"{lead} coordinates {members} on {row['scope']}")
    return lines


def _role(n, key):
    lines = []
    leads = [r for r in n.get("leadership", []) if r["lead"] == key]
    follows = [r for r in n.get("leadership", []) if key in r["projects"]]
    for r in leads:
        members = ", ".join(Path(p).name for p in r["projects"])
        lines.append(f"You guide {members} on {r['scope']}." if r.get("direction") else
                     f"You coordinate {members} on {r['scope']}.")
    for r in follows:
        lead = Path(r["lead"]).name
        lines.append(f"{lead} guides you on {r['scope']}." if r.get("direction") else
                     f"{lead} coordinates {r['scope']}.")
    if any(r.get("direction") for r in leads + follows):
        lines.append("Ongoing guidance lets the lead shape the vision and set priorities within the named purpose "
                     "until withdrawn. The project chooses methods, owns its findings and may challenge the lead "
                     "directly with the person.")
    if any(not r.get("direction") for r in leads + follows):
        lines.append("Coordination covers only shared priorities until delivery. The lead then ends that scope "
                     'with `colony nest NAME --finish "scope"`.')
    if leads:
        lines.append("Use `colony nest --overview` to judge what people can now do at the promised quality. "
                     "Trust one builder per outcome. Intervene only where the wider view helps, counting your own cost.")
    if follows:
        lines.append("Before adding work that changes another project or a shared commitment, use "
                     "`colony send NAME --next-turn` for information or `--ask` if their input could change the decision. "
                     "Keep local items local.")
    if lines:
        lines.append("Work directly. No extra planning, reports or sign-off. Builders own technical choices and quality. "
                     "Resolve disagreements using evidence. Bring consequential tradeoffs and changes of purpose "
                     "to the person. Their word always prevails.")
    return " ".join(lines)


def leadership(name, scopes, leader=None, projects=(), *, direction=False):
    """One parent per project. Only explicit delegation grants ongoing direction."""
    scopes = list(dict.fromkeys(s.strip() for s in scopes))
    if not scopes or not all(scopes):
        raise ValueError("Name each shared outcome.")
    with _locked():
        data = nests()
        if name not in data:
            raise ValueError(f"No nest named {name}.")
        n = data[name]
        old = n.get("leadership", [])
        rows = [row for row in old if row["scope"] not in scopes]
        if leader is None:
            if len(old) - len(rows) != len(scopes):
                raise ValueError("Name an active leadership scope exactly as listed by colony nest.")
        else:
            lead = str(Path(leader).resolve())
            members = sorted(set(str(Path(p).resolve()) for p in projects))
            if not members or not {lead, *members} <= set(n["members"]):
                raise ValueError("Choose a coordinator and projects in this nest.")
            assigned = {r["scope"]: r for r in old}
            for scope in scopes:
                row = dict(lead=lead, projects=members, scope=scope)
                if direction:
                    row["direction"] = True
                if assigned.setdefault(scope, row) != row:
                    raise ValueError("That scope already exists. Finish it before changing who leads it.")
            rows = list(assigned.values())
            if rows == old:
                return False
            parents = {}
            for row in rows:
                for child in row["projects"]:
                    if parents.setdefault(child, row["lead"]) != row["lead"]:
                        raise ValueError("A project already has a different coordinator.")
            for child in parents:
                seen = set()
                while child in parents:
                    if child in seen:
                        raise ValueError("A project cannot lead itself, even indirectly.")
                    seen.add(child)
                    child = parents[child]
        before = {p: _role(n, p) for p in n["members"]}
        n["leadership"] = rows
        _save(data)
        _role_changes(name, n, before)
    return True


def _role_changes(name, n, before):
    for key, prior in before.items():
        role = _role(n, key)
        if role != prior and Path(key).is_dir():
            board.add_note(Path(key), None, f"{name} leadership now. " + (role or "Your scoped assignment has ended."),
                           author="colony", low=True)


def _coordinators(root):
    n = nests().get(nest_of(root), {})
    keys = _selves(root)
    return n, [r for r in n.get("leadership", []) if any(p in keys for p in r["projects"])]


def stalled(root):
    """One note per stall at a live idle prompt: to the project's lead, or to the project itself where it has none.
    The person isn't told. Of the first four stalls their Inbox showed (Dec 20-22), three were waits with an owner."""
    from . import carryon, context, lead, mail, outbox, progress, vision, wakes, work
    if progress.under_way(root) or wakes.waiting(root) or lead.info(root)["lead"] != str(root.resolve()):
        return
    accepted = carryon.accepted_handoff(root)
    held = []
    ready, ordered = carryon.roadmap_work(root, held=held)
    if not held or ready or (accepted and ordered):
        return
    project = lead.plan_root(root)
    # Ignore commits, edits to wording, unrelated messages and a second scope for the same lead.
    key = [str(project), accepted, sorted(i["id"] for i in held)]
    ident = "n" + hashlib.sha256(json.dumps(key).encode()).hexdigest()[:16]
    n, rows = _coordinators(root)
    parent = rows[0]["lead"] if rows else n.get("flagship")
    target = Path(lead.info(parent)["lead"]) if parent and parent not in _selves(root) else root
    if not target.is_dir():
        target = root
    if any(note["id"] == ident for note in board._notes_view(target)):
        return
    current = work.of(root)
    if (current.busy or current.items or progress.reviews(root) or context.refreshing(root)
            or any(not g.get("answer") for g in board.gates(root))
            or board.waiting_items(root, shelved=True) or not carryon.wanted(root, waits=[], notify_lead=True)):
        return
    # A pending turn can settle the hold. A message deliberately left for the next
    # turn cannot start one, so it must not hide the stall. Never commission a reader.
    if outbox.waiting(root) or any(not n["delivered_at"] and not n.get("quiet") and not vision.is_update(n)
                                   for n in board.open_notes(root)):
        return
    letters = [m for m in mail.read_inbox(root) if not m["delivered_at"] and not m.get("quiet")]
    if letters:
        known = mail.verdicts(root)
        if any(known.get(m["id"], {}).get("wake", True) for m in letters):
            return
    if context.quiet_mark(root) and any(context.quiet_waiting(root)):
        return
    # Give the lead a short excerpt from the most recently started work.
    times = board.item_times(root)
    held.sort(key=lambda i: times.get(i["id"], {}).get("at") or 0, reverse=True)
    examples = []
    for item in held[:2]:
        text = item["text"] + " " + item["desc"]
        mark = board.still_held(text)
        why = text[mark.start():] if mark else board.hold_line(text, board.item_details(root, item["id"]))
        why = re.split(r"\)\s+\(", why, maxsplit=1)[0].strip(" ().")
        examples.append(item["id"] + " " + board.short(board.plain(why), 160))
    after = f" after {accepted[0]}" if accepted else ""
    if target == root:
        ask = ("If each wait has an owner and something that will bring you back, leave it alone. Otherwise try "
               "another safe way, ask whoever can act, or set a wake. ")
    else:
        scope = ", ".join(r["scope"] for r in rows) or "the shared plan"
        ask = (f"Check {scope} against `colony nest --overview` and the current plan. "
               "If the wait has an owner and a way to resume, leave it alone. Otherwise identify who can "
               "act and what will bring the builder back. Coordinate only within your scope. ")
    board.add_note(target, None,
                   f"{project.name} is idle{after}. No ready step, scheduled wake or visible decision. "
                   f"Started items on hold · {len(held)}. From the plan · " + " · ".join(examples) + ". " + ask +
                   "Preserve all safety stops and approvals. The person hasn't been told. Put it to them only where "
                   "it takes their decision, or where nobody here can clear it. No routine check-ins.",
                   author="colony", kind="leadership", ident=ident)


def milestone_glance(root, road, closed):
    """Use the existing close event. One quiet glance for the direct coordinator, across all its scopes."""
    from . import lead, reckoning
    _, rows = _coordinators(root)
    if not rows:
        return
    milestones = [m for m in road["milestones"] if not reckoning._later(m)]
    finished = [f"{m['id']} · {m['title']}" for m in milestones if m["id"] in closed]
    if not finished:
        return
    target = Path(lead.info(rows[0]["lead"])["lead"])
    if not target.is_dir():
        return
    remaining = [i for m in milestones for i in m["items"] if i["state"] != "done"]
    active = next((i for i in remaining if i["state"] == "doing" and not i.get("held")), None)
    now = f" In progress · {active['id']} {board.plain(active['text'])[:100]}." if active else ""
    waiting = sum(bool(i.get("held")) for i in remaining)
    scopes = ", ".join(r["scope"] for r in rows)
    board.add_note(target, None, f"{lead.plan_root(root).name} finished {', '.join(finished)}. "
                   f"{len(remaining)} items still open, {waiting} on hold.{now} "
                   f"Check {scopes} at a glance against the promised result. Use existing evidence "
                   "(`colony nest --overview`). "
                   "If on track, leave it there. No new review or progress request.",
                   author="colony", quiet=True, kind="leadership")


def _outlook(root, road, snapshot):
    """Short excerpts and observations already on file. Never run a measure for a glance."""
    from . import measures, reckoning
    goal = road["goal"] or ""
    criterion = re.search(r"(?im)^[#* ]*how we['’]ll know\b[^\n:.]*(?:[:.]|$)\**\s*", goal)
    proof = goal[criterion.end():].strip() if criterion else ""
    if goal:
        excerpt = re.split(r"\n(?:\s*\n|[-*#] |\d+\. )", proof or goal, maxsplit=1)[0]
        label = "How we'll know" if proof else "Vision"
        yield f"  {label} · " + board.short(excerpt.lstrip("- "), 400)
    for m in measures.summary(root)[:3]:
        last = m["last"]
        value = "no current reading"
        if last and all(last.get(k) == m[k] for k in ("how", "what")) and last["value"] is not None:
            value = measures.fmt(last["value"]) + " on " + last["at"][:10]
        target = f" · target {measures.fmt(m['target'])}" if m["target"] is not None else ""
        yield f"  {m['name']} · {value}{target}"
    for m in road["milestones"]:
        if reckoning._later(m) or not any(i["state"] == "doing" and not i.get("held") for i in m["items"]):
            continue
        label = board.short(f"{m['id']} {m['title']}", 85)
        trend = ""
        saved = snapshot.get("milestones", {}).get(m["id"])
        if saved and saved["title"] == m["title"] and saved["open"][1] is not None:
            day = time.strftime("%Y-%m-%d", time.localtime(snapshot["at"]))
            trend = f" · open items in week ending {day} · {saved['open'][1]} → {saved['open'][0]}"
        yield f"  {label}{trend}"


def overview(name):
    """Existing plan records only. A hold naming another member is evidence to read, not a diagnosis."""
    from . import jobs, reckoning, tokens
    n = nests()[name]
    members = [Path(p) for p in n["members"] if Path(p).is_dir()]
    lines = leadership_lines(n)
    lines.append("What can someone now do at the promised quality? If the standard is unclear, a strong "
                 "example of the same task can clarify it without expanding scope. A number that can improve "
                 "while the result worsens is only a clue. If time or cost stands out, check for added scope, "
                 "avoidable waits or repeated work. Could a different sequence or existing evidence save time "
                 "at the same quality? Leave healthy work alone.")
    waits = {}
    snapshots = reckoning.kept()
    now = time.time()
    since = now - 14 * 86400
    usage = tokens.windows(now, by_project=True)[0]
    for root in members:
        road = board.roadmap(root)
        plan = board.items(road)
        times = board.item_times(root) or {}
        recent = [k for k, v in times.items() if k in plan and (v.get("at") or 0) >= since
                  and v["state"] in ("done", "verify")]
        added = sum(k in plan and (v.get("created") or 0) >= since for k, v in times.items())
        reopened = sum((v.get("returned_at") or 0) >= since for v in times.values())
        costs = {k: sum(sum((r.get(side) or {}).values()) for side in ("lead", "helpers"))
                 for k, r in jobs.item_uses(root).items() if k in recent}
        active = [i for i in plan.values() if i["state"] == "doing" and not i.get("held")]
        lines.append(root.name)
        lines.extend(_outlook(root, road, snapshots.get(str(root), {})))
        ready = sum(times[k]["state"] == "verify" for k in recent)
        lines.append(f"  Whole plan · 14 days · {added} added, {len(recent) - ready} finished, {ready} ready to try, "
                     f"{reopened} reopened" + (f", highest recorded estimate {max(costs, key=costs.get)} "
                     f"${max(costs.values()):.2f}" if costs else ""))
        direct = usage.get(("project", root.name), {}).get("7 d", 0)
        linked = usage.get(("overhead", root.name), {}).get("7 d", 0)
        if direct or linked:
            lines.append(f"  Recorded tokens · 7 days · {direct + linked:,} total "
                         f"({direct:,} direct + {linked:,} linked Colony overhead), including cache reads. "
                         "Shared and unattributed work excluded.")
        active.sort(key=lambda i: times.get(i["id"], {}).get("at") or now)
        for i in active[:3]:
            start = times.get(i["id"], {}).get("at")
            age = f" · marked in progress for {board.took(now - start)}" if start and start < now else ""
            lines.append(f"  Building {i['id']}{age} · {board.short(board.plain(i['text']), 100)}")
        for k in sorted(recent, key=lambda k: times[k]["at"], reverse=True)[:2]:
            lines.append(f"  {board.LABEL[times[k]['state']]} {k} · {board.short(board.plain(plan[k]['text']), 100)}")
        for iid, item in plan.items():
            if not item.get("held"):
                continue
            text = item["text"] + " " + item["desc"]
            match = board.still_held(text)
            reason = (text[match.end():] if match else board.hold_line(text, board.item_details(root, iid)))
            reason = reason.strip(" :.")[:220]
            for peer in members:
                if peer != root and re.search(rf"(?<!\w){re.escape(peer.name)}(?!\w)", reason, re.I):
                    pair = tuple(sorted((root.name, peer.name)))
                    waits.setdefault(pair, {})[f"{root.name} {iid}"] = reason
    return lines, waits


def wait_lines(groups):
    evidence = {ref: why for group in groups for ref, why in group.items()}
    return [f"{ref} · on hold · {why}" for ref, why in evidence.items()]


def review(root):
    """A single existing plan reader can see the wider picture. Do not start a review for this."""
    name = nest_of(root)
    n = nests().get(name, {})
    members = n.get("members", [])
    if len(members) < 2 or (n.get("flagship") or members[0]) not in _selves(root):
        return ""
    lines, waits = overview(name)
    repeated = [group for group in waits.values() if len(group) >= 2]
    if not repeated and not n.get("leadership"):
        return ""
    lines.insert(0, f"## {name} · shared outcomes and the cost of coordinating them")
    if repeated:
        lines.extend(wait_lines(repeated)[:9])
        lines.append("Holds can be appropriate. Only if two different items above show a shared scheduling problem "
                     "with a concrete loss, including delay caused by leadership itself, one of your two questions "
                     "may go to the person's Inbox. Propose a limited change or removal, never an extra review. "
                     "Skip existing trials and ordinary dependencies. Use one plain line exactly in this format "
                     "with actual references from one pair: Leadership | Project R1 | Project R2 | Should ...? | "
                     "observed impact and expected benefit | risk. Otherwise omit the line.")
    return "\n".join(lines)


def suggest(root, brief, answer):
    """The architect supplies judgement. Recheck live evidence, and never ask twice on the same evidence."""
    line = next((s for s in answer.splitlines() if s.startswith("Leadership | ")), "")
    if not line:
        return
    fields = [s.strip() for s in line.split("|")]
    if len(fields) != 6 or not all(fields):
        return
    _, a, b, question, impact, risk = fields
    if a == b or not question.endswith("?"):
        return
    name = nest_of(root)
    if not name or f"## {name} · shared outcomes and the cost of coordinating them" not in brief:
        return
    n = nests().get(name, {})
    if not n.get("members") or (n.get("flagship") or n["members"][0]) not in _selves(root):
        return
    group = next((g for g in overview(name)[1].values() if a in g and b in g), None)
    if not group or any(f"{ref} · on hold · {group[ref]}" not in brief.splitlines() for ref in (a, b)):
        return
    prefix = f"{name} leadership · "
    with _locked():
        for gate in board.gates(root):
            why = gate.get("why", "")
            if gate["question"] == question or (why.startswith(prefix) and (
                    not gate["answer"] or {a, b} & set(why.splitlines()[0].split(" · ")))):
                return
        yes, no = "Try this change", "Keep current roles"
        return board.add_gate(root, question, why=f"{prefix}{a} · {b}\n{impact}", options=[yes, no],
                              recommended=yes, sides={yes: {"against": risk}, no: {"for": "No change to ownership."}})


def _unflag(n, key):
    if n.get("leadership"):
        before = {p: _role(n, p) for p in [key, *n["members"]]}
        n["leadership"] = [r for r in n["leadership"] if key != r["lead"] and key not in r["projects"]]
        _role_changes("Nest", n, before)
    if n.get("flagship") == key:
        n.pop("flagship")


def nestmates(root):
    """The other projects in this project's nest, as paths."""
    name, keys = nest_of(root), _selves(root)
    return [Path(p) for p in nests().get(name, {}).get("members", []) if p not in keys] if name else []


def join(root, name):
    """Put a project in a nest (leaving any other), and tell it where it now belongs."""
    with _locked():
        name, key = name.strip(), str(Path(root).resolve())
        if not name:
            raise ValueError("A nest needs a name.")
        data = nests()
        if key in data.get(name, {}).get("members", []):
            return False
        for n in data.values():
            if key in n.get("members", []):
                n["members"].remove(key)
                _unflag(n, key)
        data = {k: v for k, v in data.items() if _keeps(v)}
        data.setdefault(name, {"members": [], "vision": "", "history": []})["members"].append(key)
        _save(data)
        board.add_note(root, None, f"This project is now in the {name} nest. {_about(root)}", author="colony", quiet=True)
        return True


def leave(root):
    with _locked():
        key, data = str(Path(root).resolve()), nests()
        name = nest_of(root)
        if not name:
            return None
        data[name]["members"].remove(key)
        _unflag(data[name], key)
        if not _keeps(data[name]):
            del data[name]
        _save(data)
        return name


def rename(old, new, words=""):
    """A nest's new name: its projects, shared vision, standards and history go with it, and each project hears it."""
    with _locked():
        old, new, data = old.strip(), new.strip(), nests()
        if old not in data:
            raise ValueError(f"No nest named {old}.")
        if not new:
            raise ValueError("A nest needs a name.")
        if new == old:
            return False
        if new in data:
            raise ValueError(f"There is already a nest named {new}.")
        data = {(new if k == old else k): v for k, v in data.items()}      # in place, the order of nests kept
        data[new].setdefault("renamed", []).append({"at": board.now(), "from": old, "words": words.strip()})
        _save(data)
    for m in data[new].get("members", []):
        if Path(m).is_dir():
            board.add_note(Path(m), None, f"Your nest, {old}, is now called {new}.", author="colony", quiet=True)
    return True


def set_vision(name, text, words="", context=""):
    """The nest's shared vision, agreed with the person; every member hears the change, before and after."""
    with _locked():
        data = nests()
        if name not in data:
            raise ValueError(f"No nest named {name}: put a project in it first (colony nest {name} PROJECT).")
        before, text = data[name].get("vision", ""), text.strip()
        if text == before:
            return False
        data[name]["vision"] = text
        data[name].setdefault("history", []).append({"at": board.now(), "before": before, "after": text,
                                                     "words": words.strip(), "context": context.strip()})
        _save(data)
        for p in data[name]["members"]:
            if Path(p).is_dir():
                board.add_note(Path(p), None, f"The {name} nest's shared vision, the why its projects build toward "
                               f"together, changed. Consider what it means for your own vision and the work at hand."
                               f"\nBefore:\n{before or '(none yet)'}\nAfter:\n{text}", author="colony")
        return True


def standard(name, words, source="", replaces=None):
    """A standard the person stated, kept in their words on the nest's page (projects don't carry these in their
    context). A newer statement replaces an older one."""
    with _locked():
        data = nests()
        if name not in data:
            raise ValueError(f"No nest named {name}: put a project in it first (colony nest {name} PROJECT).")
        rows = data[name].setdefault("standards", [])
        if replaces is not None:
            if not 1 <= replaces <= len(rows):
                raise ValueError(f"The {name} nest has no standard {replaces}; colony nest lists them.")
            rows.pop(replaces - 1)
        if words.strip():
            rows.append({"id": "s" + secrets.token_hex(4), "words": words.strip(), "from": source.strip(), "at": board.now(), "told": {}})
        _save(data)
        return len(rows)


def _about(root, kept=None):
    name = nest_of(root)
    mates = ", ".join(p.name for p in nestmates(root)) or "no other projects yet"
    vision = nests().get(name, {}).get("vision", "")
    shared = (f" Its shared vision, in the person's words, is the why your own vision serves:\n{vision}" if vision and
              not kept else f" Its shared vision, the why your own vision serves, is in {kept}: read it there." if vision
              else " It has no shared vision yet.")
    lead = flagship(name)
    role = (" " + POSTURE if is_flagship(root) else " " + MATES.format(flagship=lead.name) if lead else "")
    n = nests().get(name, {})
    for key in _selves(root):
        if key in n.get("members", []):
            if scope := _role(n, key):
                role += " " + scope
            break
    return f"Its nestmates: {mates} (colony projects; write to them with colony send).{role}{_register_line(root)}{shared}"


def session_text(root, kept=None):
    """What a member hears at each session start: its nest, nestmates and shared vision. Nothing outside a nest. With
    kept, where the whole session start is kept when it is too long to hand over (cli._fit): the vision there."""
    name = nest_of(root)
    return f"This project is in the {name} nest. {_about(root, kept)}" if name else ""


# ---------------------------------------------------------------- R247: the nest's register of who owns what
# One home per piece, settled before anyone builds it, is what keeps projects that share ground from building the same
# thing twice (research r32a65f16; Backbone's register caught the leads pipeline both products were building, Nov 18).
# The register is a Markdown file one member keeps (the flagship, where there is one); colony reads two things from
# its table rows: the piece's key, in backticks at the start of its Piece cell, and its home, the member its Home cell
# starts with. The rest is the keeper's prose. Items name the pieces they touch, `(piece: key)` (board.PIECE); when
# one starts on a piece the register gives another member, both projects are told, once, before it is built.

REGISTER = ("The nest's register of who owns what is {path}, kept by {keeper}. Before you start an item on a piece in "
            "it, read its row. Tag each item with the pieces it touches, `(piece: key)` after its text, by the key in "
            "backticks that starts each row. A piece with no row goes to {keeper} before anyone builds it.")
KEEPS = ("You keep the nest's register of who owns what, {path}; your nestmates read it and tag their items by its "
         "keys. Each row's Piece cell starts with its key in backticks, and its Home cell with the member that owns it, "
         "or with Each, Both or Split, naming the members it is shared by (each hears when another starts there), or "
         "Open where it isn't decided. You alone edit it.")
SEEN_PIECES = "piece-seen.json"     # in the starter's .board: {"states": {item: state}, "told": {item: when}}


def register_path(name):
    """The nest's register, as a path, or None."""
    f = nests().get(name, {}).get("register") if name else None
    return Path(f) if f else None


def _keeper(name):
    lead = flagship(name)
    return lead.name if lead else "the nest's members together"


def set_register(name, path):
    """Record where the nest's register is; its keeper and members hear it. False where it already was."""
    path = Path(path).expanduser().resolve()
    if not path.is_file():
        raise ValueError(f"No file at {path}.")
    with _locked():
        data = nests()
        if name not in data:
            raise ValueError(f"No nest named {name}.")
        if data[name].get("register") == str(path):
            return False
        data[name]["register"] = str(path)
        _save(data)
    keeper = flagship(name)
    for m in data[name].get("members", []):
        if Path(m).is_dir():
            text = (KEEPS.format(path=path) if keeper and str(keeper) == m
                    else REGISTER.format(path=path, keeper=_keeper(name)))
            board.add_note(Path(m), None, f"In the {name} nest: {text}", author="colony", quiet=True)
    return True


def _register_line(root):
    name = nest_of(root)
    path = register_path(name)
    if not path:
        return ""
    return " " + (KEEPS.format(path=path) if is_flagship(root) else REGISTER.format(path=path, keeper=_keeper(name)))


def key_of(text):
    """A piece's key as compared: case and spacing aside."""
    return re.sub(r"[\s_]+", "-", text.strip().lower())


_ROWS = {}                                  # (path, mtime, members) -> rows: the register read once while it stands


def _plain(text):
    return re.sub(r"\s+", " ", re.sub(r"[*_`]", "", text)).strip()


def register(name):
    """The register's rows, {key: {"key", "piece", "home" (a member's path, or None where shared), "line",
    "parties" (on a shared row, the members its Home cell names), "open" (its Home cell starts Open: not decided)}},
    in its order; {} where the nest has none or it can't be read."""
    path = register_path(name)
    if not path:
        return {}
    try:
        stamp = path.stat().st_mtime
        members = tuple(nests().get(name, {}).get("members", []))
        got = _ROWS.get((str(path), stamp, members))
        if got is not None:
            return got
        lines = path.read_text().splitlines()
    except OSError:
        return {}
    from .project_names import name_of
    names = sorted(((n, m) for m in members for n in {Path(m).name, name_of(Path(m))} if n),
                   key=lambda x: -len(x[0]))                                   # the longest name first
    rows = {}
    for i, line in enumerate(lines, 1):
        if not line.lstrip().startswith("|"):
            continue
        cells = re.split(r"(?<!\\)\|", line.strip())[1:]
        if len(cells) < 2:
            continue
        k = re.match(r"\s*`([^`]+)`\s*(.*)", cells[0])
        if not k or key_of(k[1]) in rows:
            continue
        home_text = re.sub(r"^[\s*]+", "", cells[1])
        home = next((m for n, m in names if re.match(re.escape(n) + r"(?![\w-])", home_text, re.I)), None)
        parties = list(dict.fromkeys(m for n, m in names if re.search(r"(?<![\w-])" + re.escape(n) + r"(?![\w-])",
                                                                      home_text, re.I)))
        rows[key_of(k[1])] = {"key": k[1].strip(), "piece": _plain(k[2]), "home": home, "line": i,
                              "parties": [] if home else parties,           # a shared row: the members it names
                              "open": not home and bool(re.match(r"open\b", home_text, re.I))}
    _ROWS.clear()
    _ROWS[(str(path), stamp, members)] = rows
    return rows


def pieces(name):
    """Every member's tagged items, by piece: {key: [(member path, item), ...]}, the register's order first, then
    tags it has no row for."""
    rows, found = register(name), {}
    for m in nests().get(name, {}).get("members", []):
        if not Path(m).is_dir():
            continue
        try:
            road = board.roadmap(Path(m))
        except Exception:
            continue
        for it in board.items(road).values():
            for k in it.get("pieces") or ():
                found.setdefault(key_of(k), []).append((Path(m), it))
    return {**{k: found.get(k, []) for k in rows}, **{k: v for k, v in found.items() if k not in rows}}


def check_pieces(root):
    """Called by the watcher for each project: an item newly in progress, tagged with a piece the nest's register
    gives another member, is told to both projects once; a tag the register has no row for, to the starter."""
    root = Path(root)
    name = nest_of(root)
    path = register_path(name)
    if not path:
        return
    its = board.items(board.roadmap(root))
    now = {i: it["state"] for i, it in its.items()}
    seen = root / ".board" / SEEN_PIECES
    try:
        was = json.loads(seen.read_text())
    except (OSError, ValueError):
        board.save_json(seen, {"states": now, "told": {}})      # first look: what was before isn't news
        return
    before, told = was.get("states", {}), was.get("told", {})
    if before == now:
        return
    rows, mine, keeper = register(name), set(_selves(root)), _keeper(name)
    for iid, it in its.items():
        if not it.get("pieces") or now[iid] != "doing" or before.get(iid) == "doing" or iid in told:
            continue
        theirs, seams, unknown = {}, {}, []
        for k in it["pieces"]:
            row = rows.get(key_of(k))
            if not row or row["open"]:
                unknown.append(k)
            elif row["home"] and row["home"] not in mine:
                theirs.setdefault(row["home"], []).append(row)
            elif not row["home"]:
                for m in row["parties"]:
                    if m not in mine:
                        seams.setdefault(m, []).append(row)
        named = lambda rs: ", ".join(f"{r['piece'] or r['key']} (`{r['key']}`)" for r in rs)
        lines = [f"{Path(h).name} owns {named(rs)} by the nest's "
                 f"register ({path}). Use the agreed boundary. Only if it changes or is unclear, settle that with "
                 f"{Path(h).name} before you build." for h, rs in theirs.items()]
        lines += [f"{named(rs)} {'is' if len(rs) == 1 else 'are'} split with {Path(m).name} by the register: read "
                  f"the row{'s' if len(rs) > 1 else ''} for which side is yours. Tell {Path(m).name} only if its side "
                  "is affected and it hasn't heard already." for m, rs in seams.items()]
        if unknown:
            lines.append(f"The register has no row, or no decided home, for {', '.join(f'`{k}`' for k in unknown)}: "
                         + ("add one, with its home, before you build." if is_flagship(root) else
                            f"send {keeper} one line on the piece, so it gets a row with its home before you build."))
        if lines:
            board.add_note(root, {"item": iid}, f"{iid} ({it['text'][:120]}) is in progress, tagged with pieces of "
                           f"the {name} nest's: " + " ".join(lines), author="colony",
                           urgent=True)       # it asks for a word before the build, mid-turn as it starts
        for h, rs in theirs.items():
            if Path(h).is_dir():
                board.add_note(Path(h), None, f"{root.name} started {iid} \"{it['text'][:160]}\", on {named(rs)}"
                               + f", which the {name} nest's register gives to you ({path}). Reply only for a concrete "
                               "question or conflict with your work.", author="colony", low=True)
        for m, rs in seams.items():
            if Path(m).is_dir():
                board.add_note(Path(m), None, f"{root.name} started {iid} \"{it['text'][:160]}\", on {named(rs)}"
                               + f", which the {name} nest's register splits with you ({path}). Reply only for a concrete "
                               "question or conflict with your work.",
                               author="colony", low=True)
        told[iid] = board.now()
    board.save_json(seen, {"states": now, "told": told})


# ---------------------------------------------------------------- R185: the person's answers on nestmates' boards

SEEN = "nest-seen.json"            # in the reader's own .board: {"read": when it last read them, "told": the newest
                                   # answer it was told of, "checked": when the nestmates' records were last read}
# the verdict notes written before they carried a kind and the person's words apart (Nov 23, 2026)
_APPROVED = re.compile(r"The person approved (\S+?)(?:: (.*)|\.) Mark it done\.$", re.S)
_NOT_YET = re.compile(r"Not yet, on (\S+?)(?:: (.*?)|\.) (?:\1 is back at \[~\]|It is off their list until"
                      r"|When it's ready again, say so with colony ready\.$)", re.S)
# a reply typed in a question's own box, which leaves it open: the person's words, and often their direction
_REPLIED = re.compile(r"The person replied on \"(.*?)\" \(still open\): ", re.S)


def _seen(root):
    try:
        return json.loads((Path(root) / ".board" / SEEN).read_text())
    except (OSError, ValueError):
        return {}


def _mark(root, **changes):
    path = Path(root) / ".board" / SEEN
    path.parent.mkdir(exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({**_seen(root), **changes}))
    tmp.replace(path)


def _verdict(note):
    """The person's verdict on an item, where this note records one: (item, "approved" or "not yet", their words)."""
    if not (note.get("anchor") or {}).get("item"):
        return None
    if note.get("kind") in ("approved", "not-yet"):
        return note["anchor"]["item"], note["kind"].replace("-", " "), note.get("words", "")
    for kind, pattern in (("approved", _APPROVED), ("not yet", _NOT_YET)):
        found = pattern.match(note.get("text", ""))
        if found:
            return found.group(1), kind, (found.group(2) or "").strip()
    return None


def _reply(note):
    """A reply the person typed on a question that left it open: (the question, their words), or None."""
    if note.get("author") != "person" or not (note.get("anchor") or {}).get("gate"):
        return None
    found = _REPLIED.match(note.get("text", ""))
    if not found:
        return None
    said = note["anchor"].get("asked")
    if said is None:
        said = note["text"][found.end():].split("\nIf this answers it, record it:")[0]
    return found.group(1), said


def answers(root, since=None):
    """What the person answered on this project's nestmates' boards after `since` (a board time; left out: since this
    project last read them, counted from when it was first told of them): [(nestmate, [row, ...])], oldest first,
    nestmates with none left out. A row: at, kind ("answer" to a question, or a verdict on an item: "approved",
    "not yet"; or "reply", typed on a question that it left open), item, about (the question, or what was ready),
    said (their words; on a question with points, their comment, the decisions apart in `points`: [(accept or
    reject, the point's id, its wording)]). Only what is theirs: a question its agent withdrew, or one a default closed, is no answer of
    the person's; a reply on one is (Nov 23: a reply that chose no option changed what two nestmates had agreed)."""
    if since is None:
        since = _seen(root).get("read")
        if not since:
            since = board.now()
            _mark(root, read=since)
    out = []
    for mate in nestmates(root):
        rows = []
        try:
            asked = board.gates(mate)
            for g in asked:
                if g["answer"] and g["answered_by"] == "person" and g["answered_at"] >= since:
                    row = dict(at=g["answered_at"], kind="answer", item=g.get("item"), about=g["question"],
                               said=g["answer"])
                    if g.get("points") and g.get("point_decisions"):
                        # recorded as each point's wording, then their comment: here their own words come first
                        row.update(said=g["comment"], points=[(g["point_decisions"].get(p["id"], ""), p["id"], p["text"])
                                                              for p in g["points"]])
                    rows.append(row)
            # a reply its agent then recorded as the answer, in the same words, shows once: as the answer
            plain = lambda t: " ".join((t or "").split())
            recorded = {g["id"]: plain(g["answer"]) for g in asked if g["answer"] and g["answered_by"] == "person"}
            told = None
            for n in board.notes(mate):
                if n["at"] < since:                             # >=: one given in the second it was read is shown
                    continue                                    # twice, never missed
                replied = _reply(n)
                if replied and plain(replied[1]) and plain(replied[1]) in recorded.get(n["anchor"]["gate"], ""):
                    continue
                if replied:
                    rows.append(dict(at=n["at"], kind="reply", item=n["anchor"].get("item"), about=replied[0],
                                     said=replied[1]))
                    continue
                verdict = _verdict(n)
                if verdict:
                    told = board.ready_notes(mate) if told is None else told
                    rows.append(dict(at=n["at"], kind=verdict[1], item=verdict[0],
                                     about=told.get(verdict[0], {}).get("what", ""), said=verdict[2]))
        except (OSError, ValueError, KeyError, TypeError):
            continue                                 # a nestmate's record that can't be read costs no one a turn
        if rows:
            out.append((mate.name, sorted(rows, key=lambda r: r["at"])))
    return out


def _changed(root, since):
    """Whether any nestmate's record of questions or notes was written after `since` (seconds)."""
    for mate in nestmates(root):
        for name in ("gates.jsonl", "notes.jsonl"):
            try:
                if (mate / ".board" / name).stat().st_mtime >= since:
                    return True
            except OSError:
                pass
    return False


def answers_line(root, session=False):
    """One line for a project in a nest when the person has answered on a nestmate's board since it was last told, and
    at every session start while any are unread: how many, where, and the command that shows them. With it, what to
    pass to `told` once the line has reached the agent (None: nothing to record). Nothing is sent per answer (the
    person's choice, gate ge3324567): in one nest they gave about 130 in two weeks."""
    if not nest_of(root):
        return "", None
    seen, began = _seen(root), time.time()
    if not session and seen.get("checked") and not _changed(root, seen["checked"] - 2):
        return "", None                              # nothing written there since the last look
    unread = answers(root)
    latest = max((r["at"] for _, rows in unread for r in rows), default="")
    receipt = dict(checked=began, **({"told": latest} if latest else {}))
    if not unread or (not session and latest <= seen.get("told", "")):
        return "", receipt
    count = sum(len(rows) for _, rows in unread)
    where = ", ".join(f"{name} {len(rows)}" for name, rows in unread)
    return (f"Since you last read them, the person gave {count} answer{'s' * (count != 1)} on your nestmates' boards "
            f"({where}): `colony nest --answers` shows them. Read them before you act on work you share with a "
            "nestmate, or say that something of a nestmate's still waits."), receipt


def told(root, receipt):
    if receipt:
        _mark(root, **receipt)


def read_now(root, at):
    """This project has read its nestmates' answers up to `at`: the count starts again from there."""
    _mark(root, read=at, told=at)


def _line(text):
    return " ".join((text or "").split())


def _cut(text, cap):
    text = _line(text)
    return text if len(text) <= cap else text[:cap - 1].rstrip() + "…"


def _said(row):
    """What the person said in a row, whole, on one line: a nestmate acts on it, and a cut row gave no way to the
    rest (of 123 in three weeks the longest was 2,300 characters). Only the asking agent's wording is cut: on a
    question with points, their comment comes first and each point follows as its decision and its opening words."""
    said = _line(row["said"])
    if row.get("points"):
        points = "; ".join(f"{how} {ident} ({_cut(text, 160)})" for how, ident, text in row["points"])
        return f"{said} [on its points: {points}]" if said else f"on its points: {points}"
    return said


def render_answers(found):
    """The list `colony nest --answers` prints."""
    out = []
    for name, rows in found:
        out.append(f"{name} ({len(rows)})")
        for r in rows:
            when = time.strftime("%b %-d, %-I:%M %p", time.localtime(board.epoch(r["at"])))
            item = f" ({r['item']})" if r.get("item") and r["kind"] in ("answer", "reply") else ""
            if r["kind"] == "answer":
                out.append(f"- {when}, asked \"{_cut(r['about'], 200)}\"{item}: {_said(r)}")
            elif r["kind"] == "reply":
                out.append(f"- {when}, replied on \"{_cut(r['about'], 200)}\"{item} (still open): {_said(r)}")
            else:
                what = f" ({_cut(r['about'], 120)})" if r["about"] else ""
                did = f"approved {r['item']}" if r["kind"] == "approved" else f"not yet on {r['item']}"
                out.append(f"- {when}, {did}{what}" + (f": {_said(r)}" if r["said"] else ""))
        out.append("")
    return "\n".join(out).rstrip()

