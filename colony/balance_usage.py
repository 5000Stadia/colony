"""Estimate slider costs for one recorded mix of lead and helper turns."""
import heapq
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from . import bench, board, codex_remote, hand, intelligence, jobs, providers, selection, tokens

LIMIT = 100
BALANCED = 3


@dataclass(frozen=True)
class Source:
    root: Path
    path: Path
    program: str
    role: str
    effort: str = None
    model: str = None


def _sources(roots, owners):
    """Use the job ledger's ownership and launch metadata without its outcome and roadmap lookups."""
    if not roots:
        return []
    homes = {codex_remote.home_for(root): root for root in owners}
    tiers = {k: hand.tiers(p) for k, p in providers.PROVIDERS.items()}
    files = {}
    for root in roots:
        for path, program in jobs._lead_files(root, owners):
            # A dedicated home disambiguates seats sharing one workdir.
            if program == "codex" and any(path.is_relative_to(h) and r != root for h, r in homes.items()):
                continue
            files[path] = Source(root, path, program, "main")
        starts = jobs._starts(root)
        for folder in jobs._claude_folders(root, owners):
            for path in folder.glob("*/subagents/agent-*.jsonl"):
                meta = jobs._claude_meta(path)
                recorded = starts.get(meta.get("toolUseId"), {})
                role = tiers["claude"].get(meta.get("agentType")) or recorded.get("tier") or "other"
                files[path] = Source(root, path, "claude", role, recorded.get("effort"), meta.get("model"))
        cache = jobs._load_cache(root)
        for _, job in jobs._handed_records(root):
            program = job.get("program") or "codex"
            path = jobs._handed_transcript(root, job) if program == "claude" else jobs._handed_rollout(root, job, cache)
            if path:
                files[path] = Source(root, path, program, job.get("tier") or "other", job.get("effort"), job.get("model"))
    for home, _, rollout, cwd, role, _, _, model, effort, *_ in jobs._codex_helper_threads():   # more columns may follow
        root = homes.get(home) or jobs._owner(cwd or "", owners)
        if root in roots and rollout:
            path = Path(rollout)
            files[path] = Source(root, path, "codex", tiers["codex"].get(role, "other"), effort, model)
    return files.values()


def recent(sources, limit=LIMIT):
    """Merge the latest metered turns. A file's mtime bounds when its unread turns can have ended."""
    queue, opened, sample, seen = [], [], [], set()
    for n, source in enumerate(sources):
        try:
            changed = source.path.stat().st_mtime
        except OSError:
            continue
        queue.append((-changed, n, None, source, None))
    heapq.heapify(queue)
    try:
        while queue and len(sample) < limit:
            _, n, turn, source, stream = heapq.heappop(queue)
            if turn is None:
                stream = providers.get(source.program).metered_turns(source.path, source.effort, source.model)
                opened.append(stream)
            else:
                at, ident, usages = turn
                key = source.program, ident
                if key not in seen:
                    seen.add(key)
                    sample.append((source, at, usages))
                    if len(sample) == limit:
                        break
            try:
                found = next(stream, None)
            except OSError:               # a program may rotate a transcript while Settings is reading it
                continue
            if found:
                heapq.heappush(queue, (-found[0], n, found, source, stream))
    finally:
        for stream in opened:
            stream.close()
    return sample


def _targets(reg, root, state, by_role, sample, local):
    """Resolve each seat once per stop, against the same evidence as the chart."""
    settings = reg["settings"]
    targets = {}
    for source, _, _ in sample:
        project, program, role = source.root, source.program, source.role
        key = project, program, role
        if key in targets:
            continue
        current = providers.key(providers.of(project))
        pin = selection.pin_of(project, role, family=program) if role in selection.ROLES else None
        if role not in selection.ROLES or (pin or {}).get("model") or (local and program != current):
            targets[key] = [None] * len(intelligence.POSITIONS)
            continue
        common = selection.key(program, role)
        ident = selection.key(program, role, root if local else None)
        held = state["accepted"].get(ident) or state["accepted"].get(common)
        blocked = state["blocked"].get(ident, [])
        picks = []
        for level in range(len(intelligence.POSITIONS)):
            pick = selection.recommended(program, role, level, by_role, blocked, held=held)
            if not pick or (settings["model_adoption"] == "ask" and pick["model"] not in state["approved"]):
                pick = held
            picks.append((pick["model"], pick.get("effort")) if pick else None)
        targets[key] = picks
    return targets


def compare(sample, targets, task_costs):
    counts, priced = Counter(), []
    for source, _, usages in sample:
        costs = {}
        for (model, effort), usage in usages.items():
            counts[source.role, source.program, model, effort] += 1
            costs[model, effort] = tokens.price(source.program, model, usage, missing=None)
        if all(cost is not None for cost in costs.values()):
            priced.append((source, usages, costs))

    def estimate(level):
        total, fixed_tokens = 0.0, 0
        for source, usages, costs in priced:
            pick = targets[source.root, source.program, source.role][level]
            fallback = False
            for pair, cost in costs.items():
                if not pick or pick == pair:
                    total += cost
                    continue
                old = task_costs.get((source.program, *pair))
                new = task_costs.get((source.program, *pick))
                if old and new:
                    total += cost * (new / old)
                else:
                    # Older transcripts can lack effort. Reprice the recorded tokens where a benchmark ratio is absent.
                    replacement = tokens.price(source.program, pick[0], usages[pair], missing=None)
                    if replacement is None:
                        return None, None
                    total += replacement
                    fallback = True
            fixed_tokens += fallback
        return (total if priced else None), fixed_tokens

    estimates = [estimate(level) for level in range(len(intelligence.POSITIONS))]
    baseline = estimates[BALANCED][0]
    return {
        "turns": len(sample),
        "priced": len(priced),
        "span": (sample[-1][1], sample[0][1]) if sample else None,
        "actual": sum(sum(costs.values()) for _, _, costs in priced) if priced else None,
        "use": counts,
        "options": [(amount, 100 * (amount / baseline - 1) if amount is not None and baseline else None, fallback)
                    for amount, fallback in estimates],
    }


def preview(reg, root=None, program=None):
    owners = [p for p in board.projects(reg, adopt=False) if p.is_dir()]
    roots = [root] if root else [p for p in owners if "auto_balance" not in board.project_settings(p)[1]]
    sample = recent(source for source in _sources(roots, owners) if not program or source.program == program)
    entries, state = bench.standings(), selection.read()
    by_role = selection.pools(state, entries)
    task_costs = {(p["family"], p["model"], p["effort"]): p["cost"] for p in intelligence.pairs(entries)
                  if p["cost"] and p["cost"] > 0}
    scopes = ("default", "own") if root else ("default",)
    return {s: compare(sample, _targets(reg, root, state, by_role, sample, s == "own"), task_costs) for s in scopes}
