"""Each project's own trends (R365): a number that leaves the project's own usual far behind is put to its agent once,
gently, as something to look at.

In December 2026 two projects' test runs filled the machine for two days before anyone looked, though the pool's logs
showed it. Colony now compares, for each project and complete local day, its runs, hours waited and hours run (the
pool's logs) with the days before, and takes the slow numbers (repairs, tokens for each finished item) from the last
saved reading of the warning signs. What stands out goes in one low note, heard at the agent's next turn: it wakes no
one, and "the number is right for this work" is a full answer. A project hears at most once in seven days, and of the
same number again only when it is half as high again, or came back after seven days under its threshold.

trends.jsonl in colony's home keeps each suggestion, its answer, the same numbers 7 and 14 days later, and what stood
out but was held back; `colony friction` prints it, to judge whether the watch is worth keeping. trends.json is where
the watch stands. It runs in the watcher, at most once an hour, with no tokens."""
import json
import os
import secrets
import time
from collections import Counter
from datetime import date, timedelta
from pathlib import Path
from statistics import median

from . import board, cores, short, warning_signs
from .jsonfiles import read_dict

EVERY = 3600        # seconds between looks
RECENT = 2          # complete days whose mean is compared
BEFORE = 7          # days before them whose median is the usual
KNOWN = 5           # of those, how many must lie after the log began
TIMES = 3           # how many times the usual stands out
QUIET = 7           # days between a project's notes, and days under the threshold before a number may be told afresh
AGAIN = 1.5         # a number told is told again at this many times what it was
LATER = (7, 14)     # days after a suggestion its numbers are read again

# number: its log, the seconds a row adds (None: the runs are counted), and the floor it must pass. A run waits for the
# pool's cores (waited) and, before that, in its project's own queue (before, where it had one).
DAILY = {"runs": ("runs.jsonl", None, 200),
         "waited": ("runs.jsonl", lambda row: row["waited"] + row.get("before", 0), 20),
         "ran": ("ran.jsonl", lambda row: row["ran"], 20)}
SLOW = ("friction", "cost")         # the kinds of concern warning_signs finds
SAYS = {"runs": ("Commands run through `colony run`", "{:,.0f} a day"),
        "waited": ("Time commands waited their turn in `colony run`, added up", "{:,.1f} hours a day"),
        "ran": ("Time commands ran through `colony run`, added up", "{:,.1f} hours a day"),
        "friction": ("Repairs and corrections", "{:.2f} for each item started or finished"),
        "cost": ("Tokens for each finished item", "{:.1f}M")}

_looked = None


def path():
    return board.home() / "trends.jsonl"


def state_path():
    return board.home() / "trends.json"


# ------------------------------------------------------------------------------------------------- the numbers

def read_logs():
    """{number: (the day its log began, {(project's folder name, day): total})}, each log read once. A line that
    can't be read, or that names no project (those before Dec 9, 2026), is passed over."""
    out = {number: [None, Counter()] for number in DAILY}
    for name in {log for log, _, _ in DAILY.values()}:
        mine = {number: seconds for number, (log, seconds, _) in DAILY.items() if log == name}
        try:
            with open(cores.folder() / name, errors="replace") as f:
                for line in f:
                    try:
                        row = json.loads(line)
                        project, day = row["project"], date.fromtimestamp(row["at"])
                        add = {n: 1 if seconds is None else seconds(row) / 3600 for n, seconds in mine.items()}
                        if not project or not isinstance(project, str):
                            continue
                    except (ValueError, TypeError, KeyError, AttributeError, OverflowError, OSError):
                        continue
                    for number, much in add.items():
                        out[number][0] = min(day, out[number][0] or day)
                        out[number][1][project, day] += much
        except OSError:
            continue
    return out


def recent(log, project, day):
    """The mean of the RECENT days ending with this one, or None where the log doesn't cover them whole."""
    began, totals = log
    if began is None or day - timedelta(days=RECENT - 1) <= began:
        return None
    return sum(totals[project, day - timedelta(days=i)] for i in range(RECENT)) / RECENT


def daily(logs, project, day):
    """{number: (its value, its usual, whether it stands out)} at the end of a day; a number whose log is too young
    is left out. A project that ran nothing on most of the days before has no usual to leave: it took work up again."""
    out = {}
    before = [day - timedelta(days=RECENT + i) for i in range(BEFORE)]
    at_work = median(logs["runs"][1][project, d] for d in before) > 0
    for number, (_, _, floor) in DAILY.items():
        value = recent(logs[number], project, day)
        if value is None or sum(d > logs[number][0] for d in before) < KNOWN:
            continue
        usual = median(logs[number][1][project, d] for d in before)
        out[number] = value, usual, at_work and value > floor and value >= TIMES * usual
    return out


def slow(root):
    """The same for the slow numbers, from the last saved reading of the warning signs; {} where it has none."""
    p = ((warning_signs.report() or {}).get("projects") or {}).get(str(root)) or {}
    over = {c["kind"] for c in p.get("concerns") or []}
    return {kind: (*p["rates"][kind], kind in over) for kind in SLOW if kind in (p.get("rates") or {})}


# ------------------------------------------------------------------------------------------------- the watch

def check(now=None):
    """The watcher's look, at most once an hour."""
    global _looked
    if os.environ.get("COLONY_TEST_FORBIDS"):       # the test suite: a watcher's look never reads the machine's logs
        return []
    now = time.time() if now is None else now
    if _looked is not None and 0 <= now - _looked < EVERY:
        return []
    _looked = now
    return tick(now)


def tick(now=None):
    """One look: what stands out is told or held back, and earlier suggestions' answers and later numbers are kept.
    Returns the rows it added to the record."""
    now = time.time() if now is None else now
    yesterday = date.fromtimestamp(now) - timedelta(days=1)
    state = read_dict(state_path())
    seen = date.fromisoformat(state["day"]) if state.get("day") else yesterday - timedelta(days=1)
    days = [yesterday - timedelta(days=i) for i in reversed(range(max(0, min(2 * QUIET, (yesterday - seen).days))))]
    logs, live, roots = read_logs(), board.projects(adopt=False), warning_signs.projects()
    kept, rows = state.setdefault("projects", {}), []

    def named(root):        # a log knows a project by its folder's name alone; an archived one starts no runs
        same = [r for r in live if r.name == root.name] or [r for r in roots if r.name == root.name]
        return same == [root]

    standing = {}
    for root in roots:
        mine = kept.setdefault(str(root), {"noted": None, "told": {}, "held": []})
        for day in days:
            numbers = {**(daily(logs, root.name, day) if named(root) else {}), **(slow(root) if day == yesterday else {})}
            for number, told in list(mine["told"].items()):
                if number in numbers:
                    told["under"] = 0 if numbers[number][2] else told["under"] + 1
                    if told["under"] >= QUIET:
                        del mine["told"][number]
        numbers = {**(daily(logs, root.name, yesterday) if named(root) else {}), **slow(root)}
        standing[root] = {n: v[:2] for n, v in numbers.items() if v[2]}
        mine["held"] = [n for n in mine["held"] if n in standing[root]]
    state["day"] = max(yesterday, seen).isoformat()
    board.save_json(state_path(), state, indent=1)          # where this can't be kept, nothing is told over and over

    for root, out in standing.items():
        mine = kept[str(root)]
        told = mine["told"]
        fresh = [(n, *v) for n, v in out.items() if n not in told or v[0] >= AGAIN * told[n]["value"]]
        if not fresh:
            continue
        fresh.sort(key=lambda x: x[1] / x[2] if x[2] else float("inf"), reverse=True)
        row = {"at": round(now), "day": yesterday.isoformat(), "project": str(root)}
        why = held(root, live, mine, now)
        if why:
            new = [x for x in fresh if x[0] not in mine["held"]]        # recorded once while it stands
            if not new:
                continue
            row = {"type": "held", **row, "why": why, "numbers": as_rows(new)}
            mine["held"] += [x[0] for x in new]
        else:
            ident = "n" + secrets.token_hex(4)
            words = note(fresh, yesterday, ident)
            try:
                board.add_note(root, None, words, author="colony", low=True, kind="trend", ident=ident)
            except Exception:                               # one project's trouble never stops the rest
                continue
            mine["noted"] = now
            for number, value, _ in fresh:
                told[number] = {"value": value, "under": 0}
            mine["held"] = [n for n in mine["held"] if n not in told]
            row = {"type": "told", "id": ident, **row, "numbers": as_rows(fresh), "note": words}
        board.save_json(state_path(), state, indent=1)
        warning_signs.append(path(), row)
        rows.append(row)
    return rows + follow(logs, yesterday, now)


def held(root, live, mine, now):
    """Why a project isn't told now, or ""."""
    if mine["noted"] is not None and now - mine["noted"] < QUIET * 86400:
        return "a note went in the last seven days"
    if root not in live:
        return "archived"
    if board.paused(root):
        return "paused"
    return "" if short.spending(root) else "no running agent"


def as_rows(numbers):
    return [{"number": n, "value": round(value, 3), "usual": round(usual, 3)} for n, value, usual in numbers]


def follow(logs, yesterday, now):
    """What became of each suggestion: what the agent answered, and the same numbers 7 and 14 days later."""
    log, out = warning_signs.jsonl(path()), []
    answered = {r["of"] for r in log if r["type"] == "answer"}
    later = {(r["of"], r["days"]) for r in log if r["type"] == "later"}
    for r in log:
        if r["type"] != "told":
            continue
        root, rows = Path(r["project"]), []
        if r["id"] not in answered and root.is_dir():
            said = next((n for n in board.notes(root) if n["id"] == r["id"] and n["addressed_at"]), None)
            if said:
                rows.append({"type": "answer", "of": r["id"], "at": round(now), "text": said["reply"]})
        for days in LATER:
            then = date.fromisoformat(r["day"]) + timedelta(days=days)
            if (r["id"], days) in later or then > yesterday:
                continue
            rates, numbers = slow(root), {}
            for x in r["numbers"]:
                n = x["number"]
                value = recent(logs[n], root.name, then) if n in DAILY else rates.get(n, [None])[0]
                numbers[n] = None if value is None else round(value, 3)
            rows.append({"type": "later", "of": r["id"], "at": round(now), "days": days, "numbers": numbers})
        for row in rows:
            warning_signs.append(path(), row)
        out += rows
    return out


# ------------------------------------------------------------------------------------------------- what is said

def amount(number, value):
    if value is None:
        return "no reading"
    return SAYS[number][1].format(value / 1e6 if number == "cost" else value)


def note(numbers, day, ident):
    """The one note: what changed and by how much, largest first, and the question it asks."""
    first = day - timedelta(days=RECENT - 1)
    lines = [f"- {SAYS[n][0]}: {amount(n, value)} "
             + (f"on average over {first:%b} {first.day} and {day:%b} {day.day}" if n in DAILY else "over the last four weeks")
             + (f"; the usual before that was {amount(n, usual)}." if usual else "; before that there were usually none.")
             for n, value, usual in numbers]
    return ("Something to look at when you have a moment, from the numbers colony keeps. "
            + ("This one has" if len(lines) == 1 else "These have") + " moved well above this project's own usual:\n"
            + "\n".join(lines) + "\n"
            "Would a different way of working improve the output, its quality or its efficiency here? If so, change what "
            "you think is worth changing. If not, \"the number is right for this work\" is a full answer. Nothing has to "
            f"stop for this. Either way, say which in a line: `colony noted {ident} \"what you changed, or why the "
            "number is right\"`")


def text(since):
    """The record's section of `colony friction`: suggestions made since then or heard of again since, and what was
    held back."""
    log = warning_signs.jsonl(path())
    after = {}
    for r in log:
        if "of" in r:
            after.setdefault(r["of"], []).append(r)
    told = [r for r in log if r["type"] == "told" and any(x["at"] >= since for x in [r, *after.get(r["id"], [])])]
    kept = [r for r in log if r["type"] == "held" and r["at"] >= since]
    out = [f"Trends watched since {date.fromtimestamp(since)} (separate from friction): {len(told)} suggested, "
           f"{len(kept)} held back."]

    def head(r):
        return f"  {r['day'][5:]}  {Path(r['project']).name[:18]:<18}  " + "; ".join(
            f"{SAYS[x['number']][0]}: {amount(x['number'], x['value'])}, usual {amount(x['number'], x['usual'])}"
            for x in r["numbers"])
    for r in told:
        mine = after.get(r["id"], [])
        said = next((x["text"] for x in mine if x["type"] == "answer"), None)
        out += [f"{head(r)}  [{r['id']}]", f"      answered: {said}" if said is not None else "      not answered yet"]
        out += [f"      {x['days']} days later: " + "; ".join(f"{SAYS[n][0]}: {amount(n, v)}" for n, v in x["numbers"].items())
                for x in mine if x["type"] == "later"]
    for r in kept:
        names = {x["number"] for x in r["numbers"]}
        then = next((t for t in log if t["type"] == "told" and t["project"] == r["project"] and t["at"] > r["at"]
                     and names & {x["number"] for x in t["numbers"]}), None)
        out.append(f"{head(r)}  [held back: {r['why']}" + (f"; told {then['day'][5:]}, {then['id']}" if then else "") + "]")
    return "\n".join(out)
