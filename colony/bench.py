"""Benchmark cards: what the evidence says about each model the board can run, at each effort level.

Scores are researched once, when a model joins colony (the agent that adds it to providers.py does the check),
and kept on this machine as append-only records: one score, its source, the benchmark and its version, the
effort it was measured at, and the date. Cards and rankings are derived from those records, relative to the
lineup the board has now, so adding a model reranks the rest without re-pulling anyone's data.

Two or three respected overall scores carry the ranking (Artificial Analysis' Intelligence Index, LMArena, Epoch
AI's Capabilities Index): each is put on one scale across the lineup (0 the lowest entry measured there, 100 the
highest) within its own source, benchmark and version, and the scales are averaged. Vendor numbers are shown,
labelled, and never averaged in. Each effort level is its own entry; nothing is blended, and a gap stays a gap.

A record, one JSON object per line for `colony bench import FILE`:
  {"model": "claude-opus-5-5", "effort": "high" (or null when the source names none), "source": "Artificial Analysis",
   "kind": "independent" | "vendor", "benchmark": its own name, "version": as the source states it (or null),
   "domain": overall|coding|agentic|reasoning|math|long-context|instructions|preference|cost|latency,
   "value": a number as the source states it, "unit": points|elo|%|usd|s|tokens/s, "date": "YYYY-MM-DD",
   "url": where it was found, "note": anything a reader needs (the source's own name for the variant)}
"""
import json
import os
import re
from pathlib import Path

from . import board

EFFORTS = ("none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra")
DOMAINS = ("overall", "coding", "agentic", "reasoning", "math", "long-context", "instructions", "preference")
MEASURES = ("cost", "latency")                 # recorded as the source states them, never converted
KEYS = ("model", "effort", "source", "kind", "benchmark", "version", "domain", "value", "unit", "date", "url", "note")
INDEX = "intelligence index"                # the overall benchmark whose cost and time per task price every entry
# The tiers a project's helpers run at, chosen on one early, general score: Artificial Analysis' Intelligence
# Index, in its own points. A new model gets it first and it covers every domain roughly enough; domains stay on
# the Models page as information and play no part in the choice (the person's call). Chores and rote are the
# person's split of simple work: chores takes minor discernment and has a goal, rote is mechanical and takes value.
TIERS = ("routine", "step-up", "chores", "rote")


def path():
    return board.home() / "bench" / "records.jsonl"


def records():
    """Researched records, and the latest Artificial Analysis snapshot read as records."""
    p = path()
    kept = [json.loads(l) for l in p.read_text().splitlines() if l.strip()] if p.exists() else []
    from . import intelligence
    return intelligence.bundled_records() + kept + api_records()


def snapshots_dir():
    return board.home() / "bench" / "artificial-analysis"


def _latest():
    snaps = sorted(snapshots_dir().glob("*.json")) if snapshots_dir().exists() else []
    if not snaps:
        return None, None
    try:
        return json.loads(snaps[-1].read_text()), snaps[-1].stem[:10]
    except (OSError, ValueError):
        return None, None


def snapshot():
    """The latest Artificial Analysis reply kept on this machine, and the day it came: ([], None) if none reads.
    Kept as {"intelligence_index_version": 5, "data": [...]}; a reply kept before Nov 2026 is the bare list."""
    data, day = _latest()
    if isinstance(data, dict):
        data = data.get("data")
    if not isinstance(data, list):
        return [], None
    return [e for e in data if isinstance(e, dict)], day


def version():
    """The Intelligence Index version the latest reply measured with ("v5"), or None when it doesn't say."""
    data, _ = _latest()
    v = data.get("intelligence_index_version") if isinstance(data, dict) else None
    return f"v{v}" if isinstance(v, (int, float, str)) and str(v).strip() else None


def api_records():
    """The latest Artificial Analysis reply, read as records for today's lineup: derived each time from what came,
    so a better reading of names applies to it at once."""
    return _api_rows([mid for _, mid, _, _ in lineup()])


def _api_rows(ids):
    snaps = sorted(snapshots_dir().glob("*.json")) if snapshots_dir().exists() else []
    # the same snapshot read for the same models gives the same records: read again only when either changes
    key = (str(snaps[-1]), snaps[-1].stat().st_mtime, tuple(ids)) if snaps else None
    if key and key in _api:
        return list(_api[key])
    data, date = snapshot()
    rows = records_from(data, ids, date, version())[0] if data else []
    if key:
        if len(_api) > 8:
            _api.clear()
        _api[key] = rows
    return list(rows)


_api = {}


def token_price(model):
    """A model's price per 1M input and output tokens from the latest Artificial Analysis reply, or None: what
    costs a run for a program that doesn't report its cost."""
    data, _ = snapshot()
    for e in data:
        pr = e.get("pricing") or {}
        if match(model, e) is not None and pr.get("price_1m_input_tokens") is not None and pr.get("price_1m_output_tokens") is not None:
            return (pr["price_1m_input_tokens"], pr["price_1m_output_tokens"])
    return None


def cache_read(model):
    """What a model's cache read costs as a share of its input price, from the latest Artificial Analysis reply; None
    where it lists none. A new model's comes with it, so none waits on a table of names (R203)."""
    data, _ = snapshot()
    for e in data:
        pr = e.get("pricing") or {}
        hit, full = pr.get("price_1m_cache_hit_tokens"), pr.get("price_1m_input_tokens")
        if match(model, e) is not None and hit and full and 0 < hit <= full:
            return hit / full
    return None


def problems(r):
    """What's wrong with a record, if anything: every key present, a known domain and kind, a number, a URL."""
    out = [f"missing {k}" for k in KEYS if k not in r]
    if r.get("domain") not in DOMAINS + MEASURES:
        out.append(f"domain {r.get('domain')!r} is not one of {', '.join(DOMAINS + MEASURES)}")
    if r.get("kind") not in ("independent", "vendor"):
        out.append("kind is independent or vendor")
    if not isinstance(r.get("value"), (int, float)) or isinstance(r.get("value"), bool):
        out.append("value is a number")
    if not str(r.get("url") or "").startswith("http"):
        out.append("url is where the number was found")
    return out


def add(rows):
    """Append the records that are sound and not already kept. Returns (added, [(line, problems)])."""
    have = {json.dumps({k: r.get(k) for k in KEYS}, sort_keys=True) for r in records()}
    added, bad = 0, []
    path().parent.mkdir(parents=True, exist_ok=True)
    with path().open("a") as fh:
        for i, r in enumerate(rows, 1):
            wrong = problems(r)
            if wrong:
                bad.append((i, wrong))
                continue
            key = json.dumps({k: r.get(k) for k in KEYS}, sort_keys=True)
            if key in have:
                continue
            have.add(key)
            fh.write(json.dumps({k: r.get(k) for k in KEYS}, ensure_ascii=False) + "\n")
            added += 1
    return added, bad


def runnable():
    """Every model the board can run now: (provider key, model id, its name, its effort levels)."""
    from . import providers
    out = []
    for key, p in providers.PROVIDERS.items():
        if not providers.usable(p):
            continue                             # only what the person has, and has on
        for mid, label in providers.available(p):
            out.append((key, mid, label, providers.efforts_of(p, mid)))
    return out


def line(model):
    """A model's line and its version within it: gpt-6.1-sol is the Sol line at 6.1, claude-opus-5-5 the Opus line
    at 5.5 (a date suffix is no version)."""
    ps = pieces(model)
    return tuple(p for p in ps if not p.isdigit()), tuple(int(p) for p in ps if p.isdigit())


def superseded(models=None):
    """The runnable models a newer version of their own line replaces, from the same program, once Artificial
    Analysis has scored that newer version: a provider keeps offering its older models for a while, and the
    measurements of them stop (GPT-5.6 Sol beside GPT-6 Sol and GPT-6.1 Sol). They stay runnable by name; they are
    no longer weighed, read or shown."""
    models = runnable() if models is None else models
    scored = {r["model"] for r in _api_rows([mid for _, mid, _, _ in models])
              if r["domain"] == "overall" and INDEX in r["benchmark"].lower()}
    out = set()
    for k, mid, _, _ in models:
        own, version = line(mid)
        if version and any(k2 == k and line(m2)[0] == own and line(m2)[1] > version and m2 in scored
                           for k2, m2, _, _ in models):
            out.add(mid)
    return out


def lineup():
    """The models colony weighs, reads and shows: every model the board can run now, less those a newer version of
    their own line has replaced (superseded)."""
    models = runnable()
    old = superseded(models)
    return [x for x in models if x[1] not in old]


UNSTATED = "effort not stated"


def variant(r):
    """Which variant of a model a record measured: its effort level, or, where the source names none, the variant
    it does name (non-reasoning, reasoning, a thinking budget). A record whose source states neither can't be
    compared like with like: it stays on the model's card and out of every ranking."""
    if r["effort"]:
        return r["effort"]
    note = (r.get("note") or "").lower()
    if "non-reasoning" in note:
        return "non-reasoning"
    if "(reasoning)" in note:
        return "reasoning"
    if m := re.search(r"_(\d+k)\b", note):
        return f"{m.group(1).upper()} thinking"
    if m := re.search(r"; variant ([a-z-]+)$", note):
        return m.group(1)
    return UNSTATED


def task_curves(rows):
    """AA's fixed-task score/cost pairs, from one dated benchmark version at a time.

    Keep these researched curves even when the API supplies the ranking. API token
    prices and scores from another date/version must not be spliced into a task curve.
    """
    groups = {}
    for r in rows:
        if (not r['source'].startswith('Artificial Analysis') or r['kind'] != 'independent'
                or INDEX not in r['benchmark'].lower() or not r.get('version') or not r.get('effort')):
            continue
        metric = ('score' if r['domain'] == 'overall' and r['unit'] == 'points' else
                  'cost' if r['domain'] == 'cost' and r['unit'] == 'usd' and per(r['benchmark']) else None)
        if not metric:
            continue
        group = groups.setdefault((r['model'], r['source'], r['version'], r['date']), {})
        entry = group.setdefault(r['effort'], dict(effort=r['effort'], version=r['version'], date=r['date'], url=r['url']))
        entry[metric] = r['value']
    out = {}
    for (model, source, version, date), curve in sorted(groups.items(), key=lambda item: item[0][3]):
        # A gap is an estimate, not a measured bend across incomparable efforts.
        if len(curve) >= 3 and all('score' in e and 'cost' in e for e in curve.values()):
            out[model] = sorted(curve.values(), key=lambda e: EFFORT_ORDER.get(e['effort'], -1))
    return out


def standings(rows=None):
    """Every entry (model, effort) the records know for the lineup, with its domain scores on one scale and
    its overall score, relative to the lineup. Only independent scores are scaled and averaged."""
    rows = records() if rows is None else rows
    from . import intelligence
    pair_points = intelligence.candidates(rows, lineup())
    curves = task_curves(rows)
    models = {mid for _, mid, _, _ in lineup()}
    rows = [r for r in rows if r["model"] in models]
    if any(r["source"] == API_SOURCE for r in rows):      # one source: once it has spoken, it alone is ranked
        rows = [r for r in rows if r["source"] == API_SOURCE]
    latest = {}                                  # one value per entry and (source, benchmark, version): the newest
    for r in rows:
        k = (r["model"], variant(r), r["source"], r["benchmark"], r["version"], r["domain"])
        if k not in latest or r["date"] >= latest[k]["date"]:
            latest[k] = r
    groups = {}
    for (m, eff, src, bench, ver, dom), r in latest.items():
        if r["kind"] == "independent" and dom in DOMAINS and eff != UNSTATED:     # only like with like is scaled
            groups.setdefault((src, bench, ver, dom), []).append(r)
    entries = {}
    for (m, var, *_rest) in latest:
        entries.setdefault((m, var), {"model": m, "variant": var, "effort": var if var in EFFORTS else None,
                                      "comparable": var != UNSTATED, "scaled": {}, "raw": [], "measures": []})
    for r in latest.values():
        e = entries[(r["model"], variant(r))]
        (e["measures"] if r["domain"] in MEASURES else e["raw"]).append(r)
    for (src, bench, ver, dom), rs in groups.items():
        if len(rs) < 3:                          # "best of two" isn't a standing: shown raw, not scaled
            continue
        lo, hi = min(r["value"] for r in rs), max(r["value"] for r in rs)
        for r in rs:
            if hi > lo:                          # one entry alone has nothing to be ranked against
                s = 100 * (r["value"] - lo) / (hi - lo)
                entries[(r["model"], variant(r))]["scaled"].setdefault(dom, []).append((s, f"{src} {bench} {ver or ''}".strip()))
    for e in entries.values():
        e["task_curve"] = curves.get(e["model"], [])
        e["domains"] = {d: round(sum(s for s, _ in v) / len(v)) for d, v in e["scaled"].items()}
        # the overall standing: every headline score it has (overall indexes, and human preference), averaged
        head = e["scaled"].get("overall", []) + e["scaled"].get("preference", [])
        e["overall"] = round(sum(s for s, _ in head) / len(head)) if head else None
        e["headline"] = sorted({src for _, src in head})
        e["sources"] = sorted({src for v in e["scaled"].values() for _, src in v})
        # cost and time per task, of the benchmark the overall score rests on, so every entry is priced alike;
        # other costs (another benchmark's, a whole run's) stay in the record list, never compared
        index = lambda dom: [r for r in e["measures"] if r["domain"] == dom and r["kind"] == "independent"
                             and per(r["benchmark"]) and INDEX in r["benchmark"].lower()]
        price = [r for r in e["measures"] if r["domain"] == "cost" and r["kind"] == "independent" and pricing(r)]
        e["cost"] = (price or index("cost") or [None])[0]      # price per 1M tokens; else an older per-task cost
        e["time"] = (index("latency") or [None])[0]
        e["index"] = next((r["value"] for r in e["raw"] if r["domain"] == "overall" and r["kind"] == "independent"
                           and INDEX in r["benchmark"].lower() and r["source"].startswith("Artificial Analysis")), None)
        e["pending"] = not any(r["domain"] in ("overall", "preference") and r["kind"] == "independent" for r in e["raw"])
    for point in pair_points:
        ident = (point['model'], point['effort'])
        e = entries.setdefault(ident, dict(model=point['model'], variant=point['effort'] or 'default', effort=point['effort'],
            comparable=True, scaled={}, raw=[], measures=[], domains={}, overall=None, headline=[], sources=[],
            cost=None, time=None, index=point['score'], pending=False, task_curve=curves.get(point['model'], [])))
        e['pair'] = point
    return sorted(entries.values(), key=lambda e: (not e['comparable'], e.get('index') is None, -(e.get('index') or 0)))


def pricing(r):
    """Whether a cost is a price per million tokens (the same for every effort level of a model)."""
    return "per 1m tokens" in r["benchmark"].lower()


def cost_label(r):
    return "price per 1M tokens" if r and pricing(r) else "cost per task"


EFFORT_ORDER = {x: i for i, x in enumerate(EFFORTS)}


def per(benchmark):
    """Whether a cost or time is per task (what the person asked for) rather than for a whole benchmark run."""
    b = benchmark.lower()
    return "per" in b and "task" in b


def name(model):
    return next((label for _, mid, label, _ in runnable() if mid == model), model)


def entry_name(e):
    return f"{name(e['model'])} · {e['variant']}"


def card(model, entries=None):
    """What the evidence says about one model: each effort level as its own entry, its strengths and weaknesses
    against the lineup, where more effort pays, and the gaps."""
    entries = standings() if entries is None else entries
    mine = [e for e in entries if e["model"] == model]
    efforts = next((eff for _, mid, _, eff in lineup() if mid == model), [])
    measured = {e["effort"] for e in mine if e['raw']}
    out = {"model": model, "name": name(model), "entries": mine,
           "untested": [x for x in efforts if x not in measured],
           "pending": not any(e["comparable"] and not e["pending"] for e in mine), "notes": []}
    for e in mine:
        top = [d for d, s in e["domains"].items() if s >= 67 and d != "overall"]
        low = [d for d, s in e["domains"].items() if s <= 33 and d != "overall"]
        if top:
            out["notes"].append(f"{entry_name(e)}: strong in {', '.join(top)} for this lineup")
        if low:
            out["notes"].append(f"{entry_name(e)}: weak in {', '.join(low)} for this lineup")
    ranked = sorted((e for e in mine if e["overall"] is not None and e["effort"]), key=lambda e: EFFORT_ORDER.get(e["effort"], 0))
    for a, b in zip(ranked, ranked[1:]):
        gain = b["overall"] - a["overall"]
        verdict = "pays" if gain >= 10 else "little gain" if gain < 3 else "pays a little"
        if b["cost"] and a["cost"] and not pricing(b["cost"]) and a["cost"]["value"]:
            times = b["cost"]["value"] / a["cost"]["value"]
            out["notes"].append(f"{b['effort']} over {a['effort']}: {gain:+d} points for {times:.1f}× the cost: "
                                + ("costs more for little" if gain < 3 else verdict))
        else:
            out["notes"].append(f"{b['effort']} over {a['effort']}: {gain:+d} points, at the same price per token "
                                f"but more tokens a task: {verdict}")
    key = next((k for k, mid, _, _ in lineup() if mid == model), None)
    for tier, t in (tiers_for(key, entries) if key else {}).items():
        if t["model"] == model:
            out["notes"].append(f"{name(model)} at {t['effort']}: the {tier} tier")
    return out


def pending():
    """Models in the lineup whose cards wait for independent scores."""
    return [mid for _, mid, _, _ in lineup() if card(mid)["pending"]]


def lineup_changed():
    """New arrivals and those still waiting for a scoring fetch, kept separately from the notice."""
    path = board.home() / "bench" / "lineup.json"
    now = sorted(mid for _, mid, _, _ in lineup())
    saved = json.loads(path.read_text()) if path.exists() else None
    before = saved if isinstance(saved, dict) else {"models": saved, "pending": []}
    joined = [] if before["models"] is None else sorted(set(now) - set(before["models"]))
    pending = sorted(set(now) & (set(before["pending"]) | set(joined)))
    after = {"models": now, "pending": pending}
    if before != after:
        board.save_json(path, after)
    return joined, pending


def announce_chart_models(joined):
    """Run on the existing model poll, including when only benchmark data changed.
    Keep one history across efforts, temporary catalog gaps, restarts and dismissed notices.
    On upgrade, only genuine newcomers to the saved lineup can be new on the first poll.
    """
    from . import intelligence
    path = board.home() / "bench" / "charted.json"
    charted = {p["model"] for p in intelligence.chart_points(standings())}
    try:
        seen = set(json.loads(path.read_text()))
    except (OSError, ValueError, TypeError):
        seen = charted.difference(joined)
        board.save_json(path, sorted(seen))
    arrivals = charted - seen
    if arrivals:
        for notice in board.notices():
            if notice.get("kind") == "lineup" and arrivals.intersection(notice.get("models", [])):
                board.dismiss_notice(notice["id"], by="colony")
        for mid in sorted(arrivals):
            board.notice(f"{name(mid)} is now on the intelligence graph.", graph_model=mid)
        board.save_json(path, sorted(seen | charted))
    return seen | charted


def lineup_fetch_attempted():
    """The next fetch for these models follows the daily schedule, even if this request failed."""
    path = board.home() / "bench" / "lineup.json"
    saved = json.loads(path.read_text())
    if isinstance(saved, dict) and saved["pending"]:
        board.save_json(path, {**saved, "pending": []})


# ---------------------------------------------------------------- a project's helper tiers

def plan(root):
    """A project's own choice for any tier, kept in its .board: the latest for each; a reset drops it."""
    out = {}
    for r in board.read(root, "models.jsonl"):
        if r["role"] not in TIERS:
            continue                             # roles from before the tiers are not carried over
        if r.get("model"):
            out[r["role"]] = r
        else:
            out.pop(r["role"], None)
    return out


def set_plan(root, role, model, effort, why=""):
    """A project's own choice for a tier; model None goes back to the colony default."""
    board.append(root, "models.jsonl", {"role": role, "model": model, "effort": effort or None, "why": why.strip(),
                                        "at": board.now()})


def scored(key, entries=None):
    """A provider's entries that have an Intelligence Index score, by model."""
    entries = standings() if entries is None else entries
    mine = {mid for k, mid, _, _ in lineup() if k == key}
    out = {}
    for e in entries:
        if e["model"] in mine and e["comparable"] and e["index"] is not None and e["variant"] != "non-reasoning" and e["effort"] != "ultra":
            out.setdefault(e["model"], []).append(e)
    for es in out.values():
        es.sort(key=lambda e: EFFORT_ORDER.get(e["effort"], 0))
    return out


def unmeasured(key, entries=None):
    """A provider's models with no Intelligence Index yet: shown as not yet measured, never picked."""
    have = scored(key, entries)
    return [mid for k, mid, _, _ in lineup() if k == key and mid not in have]


def tiers_for(key, entries=None):
    from . import selection
    by_role = selection.pools(selection.empty(), entries)
    balance = board.registry()['settings'].get('auto_balance', 3)
    return {role: choice for role in TIERS if (choice := selection.recommended(key, role, balance, by_role, ()))}


def role_pick(key, role, entries=None, *, balance=None, bounds=None, blocked=(), held=None):
    from . import intelligence
    entries = standings() if entries is None else entries
    if balance is None:
        balance = board.registry()['settings'].get('auto_balance', 3)
    return intelligence.pick(key, role, intelligence.pairs(entries), balance, bounds=bounds, blocked=blocked, held=held)


def effective(root):
    """The tiers a project's helpers run at: its own choice for a tier if it made one, else the colony default."""
    from . import selection
    return {t: selection.helper(root, t) for t in TIERS}


def write_helpers(root):
    """Keep a project's helper definitions at its tiers, where its program has them (see providers)."""
    from . import board as b, providers
    p = providers.of(root)
    try:
        return p.write_helpers(b.workdir(root), effective(root))
    except OSError:
        return []


def plan_text(root, kept=None):
    """The tiers as the agent is handed them at the start of each session; with kept, where the whole session start
    is kept when it is too long to hand over (cli._fit): the tiers alone, and a pointer there for how to use them."""
    from . import hand, jobs, providers
    tiers = effective(root)
    if not tiers:
        return ""
    p = providers.of(root)
    others = {}
    for need, what, key in providers.beyond(root) if hand.caught(p, root) else ():
        if providers.usable(providers.get(key)):
            others.setdefault(providers.get(key).label, []).append(f"{what} (`{need}`)")
    beyond = "".join(f"\n{label} can do what {p.label} can't here: {'; '.join(can)}. Give such a step to a helper there, "
                     "its brief on stdin: `colony hand --start chores --needs NAME`." for label, can in others.items())
    lines = [f"- {t}: {name(r['model'])} ({r['model']}) at {r['effort'] or 'its default'} effort"
             + (f", as the `{p.helper_name(t)}` helper" if p.helper_name(t) else "")
             + (" (this project's choice)" if r["own"] else "") for t, r in tiers.items()]
    if kept:
        return (f"Your helpers run at four tiers: routine, chores, rote, and step-up (one turn that diagnoses where "
                f"work struggles). How to choose, brief and place them, and to record how each turned out, opens "
                f"{kept}: read that part before you start a helper.\n" + "\n".join(lines) + beyond)
    return ("Your helpers (subagents) run at four tiers, colony's default from the benchmark cards unless this "
            "project set its own (`colony models` shows them): routine for ordinary work; chores for simple work "
            "that takes minor discernment (small edits, short clear instructions, light checks); rote for clear, "
            "mechanical tasks (copying, renaming, running a named command or test, simple lookups); step-up for one "
            "turn where the work struggles (a stall, a retry that learned nothing new, a serious defect whose cause "
            "isn't plain) or a judgement is genuinely hard: a tight brief (the failure, what was tried, the files that "
            "matter), and it diagnoses and names the next step, building nothing; the routine helper carries on from "
            "that, resumed while it is still small, so it keeps what it knows; once past about 250k tokens, its next "
            "round starts fresh from its report, branch and findings (colony turns back such a resume where it can). "
            "Fails again: one more such "
            "turn. A fault whose cause and fix are plain to whoever found it, they fix, with no step-up. Builds and "
            "reviews stay on routine; ordinary work stays yours. Helpers on a roadmap item share its running notes, "
            "which colony starts and names to each as it begins (.board/worknotes/R#.md): read them before a new "
            "round and condense them as they grow; when the item is done, colony asks you to look them over once. "
            "Costly decisions go to consultants (colony consult)."
            + (f" Each tier is a helper: {p.HELPER_CALL}." if p.helper_name("routine") else "")
            + (" Start helpers by tier by default. Colony picks the program by tier and weekly pace. "
               "A rule written about an item does not constrain that pick. If the person requires a particular "
               "program, verify placement before sending the brief. Never redirect a safety stop. "
               "Colony announces cross-program starts and delivers reports as notes. If two routine reviews "
               "are already needed for distinct reasons, start them in order with a shared unique prefix in their "
               "descriptions (Codex task names), such as r42_export_paired_review_1 and r42_export_paired_review_2. "
               "They can then run together. Colony prefers a comparable model on a different provider for the second."
               if hand.caught(p, root) else "")
            + " Once you have weighed a helper's work, say how it turned out, by the id its start or report gave: "
            "`colony job ID accepted|corrected|redone` (corrected: `--by builder|review|live|person`, who found the "
            "fault; a fault you fixed yourself is corrected, `--by review`; `--item R#` where its brief named none). Say it again if a later check finds a serious "
            "fault in that job. Unsaid, it counts as unknown; `colony jobs R#` shows what an item's helpers cost and how they turned out."
            # said again: in 54 of 126 checked jobs the word was older than the check's report (Praxis R4, Dec 22, R191)
            # R194's notes on how models did are no longer handed back here, nor asked for: in two weeks 519 were
            # written and none was seen used (the Dec 9 reading; the person's yes, gate g0510370f); --note is still taken
            + (" " + trial if (trial := jobs.trial_guidance(root)) else "")
            + "\n" + "\n".join(lines) + beyond)


# ---------------------------------------------------------------- Artificial Analysis, the one source

# Their free list (the legacy /api/v2/data/llms/models was retired on Nov 4, 2026): 200 models a page, 100 requests
# a day; each model carries its Intelligence Index and that index's cost per task.
AA_URL = "https://artificialanalysis.ai/api/v2/language/models/free"
AA_PAGES = 20                                 # a bound on pages per fetch, far above the 4 it takes
AA_STEPS = [("Create a free account at Artificial Analysis", "https://artificialanalysis.ai/login"),
            ("In its Insights Platform, generate an API key (the free API: intelligence, speed and pricing data)", None),
            ("Paste the key below and save it; colony keeps it on this machine only", None),
            ("Check it: colony makes one call and says how many models it sees", None)]


def key_path():
    return board.secrets() / "bench" / "aa-key"


def aa_key():
    try:
        return key_path().read_text().strip() or None
    except OSError:
        return None


def set_key(key):
    """Keep the person's Artificial Analysis key on this machine, readable by them alone; empty removes it."""
    p = key_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    if not key.strip():
        p.unlink(missing_ok=True)
        return
    fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(key.strip() + "\n")
    p.chmod(0o600)


def aa_get(key=None, opener=None):
    """Artificial Analysis' model data, every page of it, with the key (theirs asks us to cache it, so callers keep
    what comes back). Returns ({"intelligence_index_version", "data"}, None) or ({}, why it failed)."""
    import urllib.error
    import urllib.request
    key = key or aa_key()
    if not key:
        return {}, "no Artificial Analysis key is connected (Settings)"
    out = {"intelligence_index_version": None, "data": []}
    try:
        for page in range(1, AA_PAGES + 1):
            req = urllib.request.Request(AA_URL + (f"?page={page}" if page > 1 else ""),
                                         headers={"x-api-key": key, "User-Agent": "colony"})
            with (opener or urllib.request.urlopen)(req, timeout=30) as r:
                body = json.loads(r.read().decode())
            if not isinstance(body, dict) or not isinstance(body.get("data"), list):
                return {}, "Artificial Analysis answered in a shape colony doesn't know (colony/bench.py, aa_get)"
            out["intelligence_index_version"] = out["intelligence_index_version"] or body.get("intelligence_index_version")
            out["data"] += body["data"]
            if not (body.get("pagination") or {}).get("has_more"):
                return out, None
        return out, None
    except urllib.error.HTTPError as err:
        return {}, {401: "the key was refused (401): reconnect it in Settings", 429: "over the daily limit (429): try tomorrow",
                    410: "Artificial Analysis retired this address (410): colony/bench.py AA_URL needs its new one"}.get(
            err.code, f"Artificial Analysis answered {err.code}")
    except (OSError, ValueError) as err:
        return {}, f"couldn't reach Artificial Analysis ({err.__class__.__name__})"


def status():
    """Whether the key is connected and when data last came."""
    p = board.home() / "bench" / "fetched.json"
    try:
        last = json.loads(p.read_text())
    except (OSError, ValueError):
        last = {}
    return {"connected": bool(aa_key()), **last}


API_SOURCE = "Artificial Analysis (API)"
# What each field of theirs speaks to; one we don't know is left out and listed, never guessed at.
AA_FIELDS = {"artificial_analysis_intelligence_index": ("overall", "Intelligence Index", "points"),
             "artificial_analysis_coding_index": ("coding", "Coding Index", "points"),
             "artificial_analysis_math_index": ("math", "Math Index", "points"),
             "gpqa": ("reasoning", "GPQA Diamond", "fraction"), "hle": ("reasoning", "Humanity's Last Exam", "fraction"),
             "mmlu_pro": ("reasoning", "MMLU-Pro", "fraction"), "livecodebench": ("coding", "LiveCodeBench", "fraction"),
             "scicode": ("coding", "SciCode", "fraction"), "math_500": ("math", "MATH-500", "fraction"),
             "aime": ("math", "AIME", "fraction"), "aime_25": ("math", "AIME 2025", "fraction"),
             "ifbench": ("instructions", "IFBench", "fraction"), "lcr": ("long-context", "AA-LCR", "fraction"),
             "tau2": ("agentic", "τ²-Bench", "fraction"), "tau_banking": ("agentic", "τ²-Bench Banking", "fraction"),
             "terminalbench_hard": ("agentic", "Terminal-Bench Hard", "fraction"),
             "terminalbench_v2_1": ("agentic", "Terminal-Bench 2.1", "fraction")}
# Words a source adds to a model's name to say how it was run; any other word (pro, mini) is another model.
VARIANT_WORDS = set(EFFORTS) | {"reasoning", "non", "adaptive", "effort", "default", "fallback", "thinking",
                                "claude", "gpt", "openai", "anthropic"}


def pieces(name):
    """A model's name as its pieces, however it's written: GPT-5.6 Sol, gpt_5_6_sol and gpt-5-6-sol are the same;
    a date suffix (20251001) isn't part of the name."""
    return [p for p in re.split(r"[^a-z0-9]+", name.lower()) if p and not re.fullmatch(r"\d{8}", p)]


def match(model, entry):
    """The variant of this model an Artificial Analysis entry measured ("" for the model as listed), or None if
    it's another model. Every piece of the model's ID must be in the entry's slug and name, in any order (Claude
    4.5 Haiku is claude-haiku-4-5), and what's left must be words that say how it was run: an effort level,
    reasoning or not. A number left over (claude-sonnet-5 against Sonnet 5.5) or any other word (GPT-5.5 Pro)
    means another model. The effort is read from the name as well as the slug: 'GPT-6 Astra (max)'."""
    from collections import Counter
    mine = Counter(pieces(model))
    left = []
    for label in (entry.get("slug") or "", entry.get("name") or ""):
        theirs = Counter(pieces(label))
        if not label:
            continue
        if not mine or mine - theirs:
            return None
        extra = list((theirs - mine).elements())
        if any(p.isdigit() or p not in VARIANT_WORDS for p in extra):
            return None
        left += extra
    words = set(left)
    effort = next((x for x in ("xhigh", "max", "high", "medium", "low", "minimal", "ultra", "none") if x in words), None)
    if effort:
        return effort
    if "reasoning" in words:
        return "non-reasoning" if "non" in words else "reasoning"
    return ""


def claim(entry, lineup_models):
    """The lineup model an Artificial Analysis entry measured and its variant, (model, variant), or None: the most
    exact, if two could claim it."""
    hits = [(m, v) for m in lineup_models if (v := match(m, entry)) is not None]
    return min(hits, key=lambda h: len(h[1])) if hits else None


COST = "Cost per Intelligence Index task"


def records_from(data, lineup_models, date, version=None):
    """Artificial Analysis' entries as records for the models in the lineup; which of theirs matched nothing.
    The Intelligence Index carries the version the reply names, and its cost per task comes with it."""
    rows, matched, unmatched, unknown = [], set(), [], set()
    for entry in data:
        hit = claim(entry, lineup_models)
        if not hit:
            unmatched.append(entry.get("name") or entry.get("slug"))
            continue
        m, variant = hit
        matched.add(m)
        effort = variant if variant in EFFORTS else None
        note = f"AA entry '{entry.get('name')}' ({entry.get('slug')})" + ("" if effort else f"; variant {variant or 'default'}")
        base = dict(model=m, effort=effort, source=API_SOURCE, kind="independent", version=None, date=date,
                    url="https://artificialanalysis.ai/", note=note)
        for field, value in (entry.get("evaluations") or {}).items():
            if value is None:
                continue
            if field not in AA_FIELDS:
                unknown.add(field)
                continue
            dom, bench_, unit = AA_FIELDS[field]
            rows.append(dict(base, benchmark=bench_, domain=dom, value=value, unit=unit,
                             version=version if field == "artificial_analysis_intelligence_index" else None))
        cost = ((entry.get("artificial_analysis_intelligence_index_cost") or {}).get("cost_per_task") or {}).get("total_cost")
        if cost is not None:
            rows.append(dict(base, benchmark=COST, domain="cost", value=cost, unit="usd", version=version))
        pr = entry.get("pricing") or {}
        price = pr.get("price_1m_blended_3_to_1")
        if price is None and pr.get("price_1m_input_tokens") is not None and pr.get("price_1m_output_tokens") is not None:
            price = (3 * pr["price_1m_input_tokens"] + pr["price_1m_output_tokens"]) / 4      # their 3:1 blend
        if price is not None:
            rows.append(dict(base, benchmark="Price per 1M tokens (blended 3:1)", domain="cost", value=price, unit="usd"))
        speed = entry.get("performance") or entry
        if speed.get("median_output_tokens_per_second") is not None:
            rows.append(dict(base, benchmark="Output speed", domain="latency", value=speed["median_output_tokens_per_second"], unit="tokens/s"))
        if speed.get("median_time_to_first_token_seconds") is not None:
            rows.append(dict(base, benchmark="Time to first token", domain="latency", value=speed["median_time_to_first_token_seconds"], unit="s"))
    return rows, sorted(matched), unmatched, sorted(unknown)


def market():
    """Every model the latest reply scores with a cost per task, beyond the lineup: (name, maker, index, cost),
    for the chart's look at the whole field. Nothing is weighed from it."""
    data, _ = snapshot()
    mine = [mid for _, mid, _, _ in lineup()]
    out = []
    for entry in data:
        score = (entry.get("evaluations") or {}).get("artificial_analysis_intelligence_index")
        cost = ((entry.get("artificial_analysis_intelligence_index_cost") or {}).get("cost_per_task") or {}).get("total_cost")
        if (isinstance(score, (int, float)) and isinstance(cost, (int, float)) and cost > 0
                and not claim(entry, mine)):
            out.append((str(entry.get("name") or entry.get("slug")), str((entry.get("model_creator") or {}).get("name") or ""),
                        score, cost))
    return out


def refresh(opener=None):
    """Fetch Artificial Analysis' data for the lineup and keep it; say what came, what matched, what didn't."""
    reply, err = aa_get(opener=opener)
    out = {"at": board.now(), "error": err}
    if not err:
        snap = snapshots_dir() / f"{board.now()[:19].replace(':', '')}.json"      # their reply, kept as it came
        snap.parent.mkdir(parents=True, exist_ok=True)
        snap.write_text(json.dumps(reply))
        models = [mid for _, mid, _, _ in lineup()]
        rows, matched, unmatched, unknown = records_from(reply["data"], models, board.now()[:10], version())
        out.update(models=len(reply["data"]), version=version(), matched=matched,
                   missing=[m for m in models if m not in matched], unmatched=len(unmatched), unknown_fields=unknown,
                   added=len(rows))
    # the day data last came, so a fetch that keeps failing is seen (the retired address failed silently for days)
    out["last"] = out["at"][:10] if not err else (fetched().get("last") or snapshot()[1])
    path = board.home() / "bench" / "fetched.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(out, indent=1))
    return out


def fetched():
    """The last fetch: {at, error, last (the day data last came), ...}, or {} before the first."""
    try:
        out = json.loads((board.home() / "bench" / "fetched.json").read_text())
    except (OSError, ValueError):
        return {}
    return out if isinstance(out, dict) else {}


def days_since_fetch():
    """Days since Artificial Analysis was last asked (a large number if never)."""
    try:
        at = json.loads((board.home() / "bench" / "fetched.json").read_text())["at"]
    except (OSError, ValueError, KeyError):
        return 1e9
    import datetime
    then = datetime.datetime.fromisoformat(at.replace("Z", "+00:00"))
    return (datetime.datetime.now(datetime.timezone.utc) - then).total_seconds() / 86400


def framing(key):
    """The cards' tiers for a provider, framed as theirs, in a line: for the add-project form."""
    t = tiers_for(key)
    if not t:
        return ""
    return ("Helpers from the benchmark cards (Artificial Analysis): " + "; ".join(
        f"{tier}, {name(r['model'])}" + (f" at {r['effort']}" if r["effort"] else "") for tier, r in t.items())
        + ". A project can change any of them in its settings.")
