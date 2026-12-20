"""Shape hints: where a plan may have drifted from how its work behaves, read from the plan and its history, by rule.

No model reads anything, and each hint is a plain fact: a milestone written as a sequence that keeps being reordered,
finished work left under Later, an item marked in progress far longer than this project's usual, a measure that
failed or moved away from its target. Shown on the Roadmap tab; when a milestone finishes, the agent hears the open ones once, quietly. A hint the
agent judges and keeps (colony hint keep KEY "why") is not raised again, its reasoning kept beside it, until the
vision changes: the shape that served one vision may not serve the next.
"""
import statistics
import subprocess
import time
from functools import lru_cache
from pathlib import Path

from . import board, jsonfiles

REORDERS = 3                 # a sequence's items reordered this often in the last month: perhaps a menu
LATER_DONE = 3               # finished items left under Later
STUCK_TIMES = 3              # in progress this many times longer than the project's usual item
STUCK_FLOOR = 3 * 86400      # and at least three days


def git(root, *args):
    r = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True)
    return r.stdout if r.returncode == 0 else ""


@lru_cache(maxsize=128)
def _milestone_orders(text):
    """Historical order depends only on the committed text."""
    road = board._roadmap(text, None, order_only=True)
    return {m["id"]: tuple(i["id"] for i in m["items"]) for m in road["milestones"]}


def reorders(root, days=30):
    """How often each milestone's items changed order (among those present before and after) in the last month."""
    from . import lead
    path = lead.plan_path(root)
    rel = str(path.relative_to(root)) if path.is_relative_to(root) else "ROADMAP.md"
    commits = git(root, "log", f"--since={days} days ago", "-n", "60", "--format=%h", "--", rel).split()
    before = {}
    out = {}
    for c in reversed(commits):
        after = _milestone_orders(git(root, "show", f"{c}:{rel}"))
        for mid, ids in after.items():
            was = before.get(mid)
            if not was or was == ids:
                continue
            old_ids, new_ids = set(was), set(ids)
            common = [i for i in was if i in new_ids]
            if common and common != [i for i in ids if i in old_ids]:
                out[mid] = out.get(mid, 0) + 1
        before = after
    return out


_cache = {}


def cached(root):
    """hints(), read again when the plan changes or an hour has passed."""
    from . import lead
    path = lead.plan_path(root)
    try:
        stat = path.stat()
        stamp = (stat.st_dev, stat.st_ino, stat.st_mtime_ns, stat.st_size)
    except (FileNotFoundError, NotADirectoryError):
        stamp = None
    key = (str(root), path, stamp, int(time.time() // 3600))
    if key not in _cache:
        _cache.clear() if len(_cache) > 64 else None
        _cache[key] = hints(root)
    return _cache[key]


def hints(root):
    """The plan's shape hints now, each a plain fact: [(key, milestone or None, text)]. The key stays the same while
    the same thing holds, so a hint the agent has settled is known again."""
    from . import measures
    road = board.roadmap(root)
    out = []
    moved = reorders(root)
    for m in road["milestones"]:
        later = "later" in (m["id"] + " " + m["title"]).lower()
        if m.get("kind", "sequence") == "sequence" and moved.get(m["id"], 0) >= REORDERS and not later:
            out.append((f"reordered:{m['id']}", m["id"], f"{m['id']}: a sequence reordered {moved[m['id']]} times this month."))
        done = sum(i["state"] == "done" for i in m["items"])
        if later and done >= LATER_DONE:
            out.append((f"later-done:{m['id']}", m["id"], f"{m['id']}{' — ' + m['title'] if m['title'] else ''}: "
                                                         f"{done} finished items."))
    times = board.item_times(root)
    worked = [r.get("worked") for r in times.values() if r.get("state") == "done" and r.get("worked")]
    usual = statistics.median(worked) if len(worked) >= 5 else None
    now = time.time()
    its = board.items(road)
    for iid, r in times.items():
        if r.get("state") != "doing" or iid not in its or not r.get("since") or its[iid].get("held"):
            continue                                  # one on hold waits by its own words (Nov 30: 13 such listed)
        took = (r.get("worked") or 0) + now - board.epoch(r["since"])
        if took > max(STUCK_FLOOR, STUCK_TIMES * (usual or 0)):
            out.append((f"long:{iid}", its[iid]["milestone"], f"{iid}: marked in progress {took / 86400:.0f} days"
                        + (f" (usual: {_span(usual)})." if usual else ".")))
    for x in measures.summary(root):
        last = x["last"]
        if last and last["value"] is None:
            out.append((f"measure:{x['name']}", x["part"], f"Measure '{x['name']}' failed last time: {(last['error'] or '')[:80]}"))
        elif x["target"] is not None and len(x["values"]) >= 2:
            before, now_ = x["values"][-2], x["values"][-1]
            if abs(now_ - x["target"]) > abs(before - x["target"]):   # it moved away from what the vision asks
                out.append((f"away:{x['name']}:{last['commit']}", x["part"], f"Measure '{x['name']}' moved away from its target: "
                            f"{measures.fmt(before)} → {measures.fmt(now_)} (target {measures.fmt(x['target'])})."))
    return out


def _span(secs):
    """A usual item's time as read: minutes under an hour (Nov 30: "usual: 0 h" for items of 13 to 65 minutes)."""
    return f"{secs / 60:.0f} min" if secs < 3600 else f"{secs / 3600:.0f} h"


def vision_mark(root, road=None):
    """Which vision a settled hint was settled under: when the vision changes, settled hints are open again."""
    import hashlib
    if road is None:
        road = board.roadmap(root)
    return hashlib.sha1(" ".join((road["vision"] or road["goal"] or "").split()).encode()).hexdigest()[:12]


def kept_at(root):
    """Where a plan's settled hints are kept: beside the plan, so every member of a shared project reads the same
    judgements and a new lead inherits them."""
    from . import lead
    return lead.plan_root(root)


def settled(root, road=None):
    """Hints the agent settled under the present vision, each with its reasoning: {key: {"why", "at"}}."""
    mark, out = vision_mark(root, road), {}
    for e in board.read(kept_at(root), "hints-kept.jsonl"):
        if e.get("vision") == mark:
            out[e["key"]] = e
    return out


def keep(root, key, why):
    """The agent's reasoned judgement that a hint's shape is right: not raised again until the vision changes."""
    board.append(kept_at(root), "hints-kept.jsonl", {"type": "keep", "key": key, "why": why.strip(), "at": board.now(),
                                            "vision": vision_mark(root)})


def open_hints(root, every=None):
    kept = settled(root)
    return [h for h in (every if every is not None else hints(root)) if h[0] not in kept]


def _advance(root, state, closed):
    """Keep one reference per plan. Compare at a milestone close, never on a release or reload."""
    from . import bench, console, intelligence, selection
    previous = state.get("reference")
    if previous and not closed:
        return
    launch = jsonfiles.read_dict(console._started_path()).get(console.session_name(root)) or {}
    stamp = launch.get("at")
    if not stamp or not (launch.get("main") or launch.get("models")):
        return
    if not closed and stamp == state.get("checked_launch"):
        return
    points = intelligence.candidates(bench.records(), bench.runnable())
    pair = launch.get("main")
    # Old consoles kept only a fingerprint. Never substitute today's Auto choice for a running model.
    current = next((p for p in points if p["family"] == launch.get("program") and p.get("version")
                    and (selection.same(p, pair) if pair else
                         launch.get("models") == console.model_fingerprint(root, p))), None)
    state["checked_launch"] = stamp
    if not current:
        return
    mark = {k: current[k] for k in ("family", "model", "effort", "score", "version")}
    if not previous:
        state["reference"] = mark
        return
    if previous["version"] != mark["version"]:
        # A new scale is not an advance. Re-score the original pair if both are still measured.
        old = next((p for p in points if p["family"] == previous["family"] and selection.same(p, previous)), None)
        if not old:
            state["reference"] = mark
            return
        previous = state["reference"] = dict(previous, score=old["score"], version=old["version"])
    if current["model"] == previous["model"]:
        if mark["score"] > previous["score"]:
            state["reference"] = mark
        return
    if current["score"] <= previous["score"] + intelligence.SPREAD:
        return
    board.add_note(root, None,
                   f"{', '.join(closed)} finished. Lead model advanced from {previous['model']} "
                   f"to {current['model']} (Intelligence Index {mark['version']}, "
                   f"{previous['score']:g} to {mark['score']:g}). At the next planning choice, reconsider the "
                   "remaining route against the vision. Could a simpler approach replace future steps, or could a "
                   "previously out-of-reach idea deliver more? Look in Later and past decisions for what was set aside "
                   "because of an old limitation. If project evidence "
                   "supports a better route, update the reversible, unstarted work within your authority and say "
                   "what changed. Otherwise keep the plan. Preserve active work, holds, quality checks and prior "
                   "decisions. Ask before changing scope, commitments or anything costly to undo.",
                   author="colony", low=True, kind="model-advance")
    state["reference"] = mark


def check(root):
    """Keep the close record with the plan. Only its current lead observes closes and receives hints."""
    from . import lead, nest, reckoning
    group = lead.read_group(root)
    if group and group["lead"] != str(Path(root).resolve()):
        return
    path = kept_at(root) / ".board" / "hints.json"
    road = board.roadmap(root)
    finished = sorted(m["id"] for m in road["milestones"] if m["items"] and all(i["state"] == "done" for i in m["items"]))
    told = jsonfiles.read_dict(path)
    new = [m for m in finished if m not in told.get("finished", finished)]
    state = dict(told, finished=finished)
    if road.get("vision"):
        closed = [m["id"] for m in road["milestones"] if m["id"] in new and not reckoning._later(m)]
        try:
            _advance(root, state, closed)
        except (OSError, KeyError, ValueError, TypeError):
            pass  # Missing model evidence must never block the ordinary milestone signals.
    if state != told:
        board.save_json(path, state)
    if not new:
        return
    nest.milestone_glance(root, road, new)
    found = open_hints(root)
    if found:
        board.add_note(root, None, f"{', '.join(new)} finished. Shape hints, read by rule from the plan (yours to judge; "
                       "skip any that don't fit, or settle one with colony hint keep KEY \"why\" and it stays quiet "
                       "until the vision changes):\n" + "\n".join(f"- {k}: {t}" for k, _, t in found),
                       author="colony", quiet=True)
