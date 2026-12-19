"""Consulting at a decision costly to change: two fresh consultants from different model families, on a brief in the
person's own words, then (only if the person accepted a change) one checking round. At most two rounds a decision.

The recipe, from the holodeck pilot and two rounds on the rule itself (design/consult-log.md): any second pass beats
a first draft; a second model family adds what one misses; a checking round pays most consistently; reading is the
expensive part, so the asking agent, who knows the ground, writes the digest of sourced facts and the consultants
think from it and check at the source only what their answer turns on. The task is bounded (a few points, a few
hundred words), so a consultant takes what it takes: no caps or budgets, whose cutting a sound answer short would
cost more than they save (the person's call). Every round is logged with its cost, and later with what was adopted.
"""
import json
import secrets
from pathlib import Path

from . import board, providers

ROUND1 = ("What hasn't been considered whose absence would make this worse, or what fundamentally better approach "
          "exists? At most four points, each with why it matters here and what it protects. Only points that would "
          "fundamentally change or improve how this is approached: what gets built or dropped, the order, the "
          "structure, which risk is guarded, how the result is judged. Rewording, renaming or reorganising never "
          "count. If nothing would, say so plainly. At most 500 words.")
ROUND2 = ("Below is the revised approach, after round one's accepted points. Check it for problems those changes "
          "introduced: something that would fail, conflict with what exists, cost far more than intended, or miss what "
          "the person asked. At most three, each with how you'd check it. Not new ideas. If it's sound, say so. At "
          "most 350 words.")


def answered(x):
    """A consultant's answer that is a view: text, and no failure in its place."""
    return bool((x.get("text") or "").strip()) and not x.get("error")


def records(root):
    out = {}
    for e in board.read(root, "consults.jsonl"):
        # an attempt no consultant answered (a network outage, a project's report, 2026-11-19) was no round
        if e["type"] == "consult" and any(answered(x) for x in e.get("answers", [])):
            out[e["id"]] = dict(e, adopted=None)
        elif e["type"] == "adopted" and e["of"] in out:
            out[e["of"]]["adopted"] = e["points"]
            out[e["of"]]["adopted_by"] = e.get("by_agent")   # why the decision was the agent's, when it was
    # A linked gate is the human decision, including a rejection of every point.
    # Keep legacy adoption records readable, but never let them override its choices.
    # asked again with its points (the person replied on it; a project's report, 2026-11-12), the new gate is the
    # decision and the one it replaced, withdrawn, is the way there
    gates = board.gates(root)
    replaced = {g["reframes"] for g in gates if g.get("reframes") and g.get("consult")}
    for gate in gates:
        cid = gate.get("consult")
        if cid in out and gate["id"] not in replaced:
            rec = out[cid]
            rec["gate"] = gate["id"]
            choices = gate.get("point_decisions") or {}
            rec["point_decisions"] = [dict(point, decision=choices.get(point["id"]))
                                      for point in gate.get("points", [])]
            rec["adopted"] = "\n".join(f"{p['id']}: {p['text']}" for p in rec["point_decisions"]
                                        if p["decision"] == "accept") or None
            rec["gate_answer"] = gate["answer"]
            rec["adopted_by"] = None                       # the gate is the person's decision
    for rec in out.values():
        if rec["round"] == 1:
            rec["checking_round"] = next((c["id"] for c in out.values()
                                          if c["decision"] == rec["decision"] and c["round"] == 2), None)
    return list(out.values())


def gate_points(root, cid, points, item, reframes=None):
    """The agent curates existing recommendations; source numbers refer to report()'s consultants. A consultation
    has one gate; the one that asks its open gate again (reframes) takes its place, its points reworded if need be.

    No model call or automatic interpretation of an answer is needed. The gate
    snapshots attribution so it stays readable without fetching model catalogs.
    """
    rec = next((r for r in records(root) if r["id"] == cid), None)
    if not rec:
        raise ValueError(f"No consultation {cid} in this project.")
    if rec["round"] != 1 or rec["decision"] != item:
        raise ValueError("Link a first-round consultation on this same item or decision.")
    if rec.get("checking_round"):
        raise ValueError("This decision has already had its checking round; keep its past gate as recorded.")
    if rec.get("gate") and (rec["gate"] != reframes or rec.get("gate_answer")):
        raise ValueError(f"Consultation {cid} already has gate {rec['gate']}." + ("" if rec.get("gate_answer") else
                         f" To ask that one again with its points, add --reframes {rec['gate']}."))
    if not isinstance(points, list) or not points:
        raise ValueError("Provide a nonempty JSON list of consultant points.")
    result = []
    for i, point in enumerate(points, 1):
        if not isinstance(point, dict) or not isinstance(point.get("text"), str) or not point["text"].strip():
            raise ValueError("Each point needs its recommendation as text.")
        numbers = point.get("consultants")
        if (not isinstance(numbers, list) or not numbers
                or any(type(n) is not int or not 1 <= n <= len(rec["answers"]) for n in numbers)
                or len(set(numbers)) != len(numbers)):
            raise ValueError("Each point needs valid, distinct consultant numbers from the report.")
        sources = []
        for number in numbers:
            answer = rec["answers"][number - 1]
            if not answered(answer):
                raise ValueError("A failed or empty consultant answer cannot be a point's source.")
            sources.append(dict(consultant=number, provider=answer["provider"],
                                model=answer["model"], effort=answer["effort"]))
        # its own short report (R186): the card is all the person reads before deciding each point
        said = {k: point[k].strip() for k in ("means", "against", "because") if isinstance(point.get(k), str) and point[k].strip()}
        if point.get("take") is not None:
            if point["take"] not in ("accept", "reject"):
                raise ValueError("A point's take is your own recommendation on it: \"accept\" or \"reject\".")
            said["take"] = point["take"]
        if said.get("because") and not said.get("take"):
            raise ValueError("A point's because says why you would accept or reject it: give its take too.")
        result.append(dict(id=f"P{i}", text=point["text"].strip(), sources=sources, **said))
    return result


def pick(key):
    """The consultant for one family: the person's own choice in Settings if they made one, else auto()."""
    from . import selection
    value = selection.consultant(key)
    return value['model'], value['effort'], value['why']


def auto(key):
    """The family's accepted Auto consultant, including any pending adoption hold."""
    from . import selection
    value = selection.consultant(key, automatic=True)
    return value['model'], value['effort'], value['why']


def ask(key, text, model, effort, root, *, tools=True):
    """One fresh consultant's answer from a family's program: {"text", "cost", "usage", "error"}. A program that
    doesn't report its cost is priced from the benchmark data (unknown: no cost shown)."""
    from . import bench, tokens
    p = providers.get(key, strict=True)
    folder = board.workdir(Path(root))       # the files it may read: a project sharing another's folder reads that one
    options = {} if tools else {"tools": False}
    if not p.reports_cost:
        options["price"] = bench.token_price(model)
    with tokens.for_project(root):
        return p.consult(text, model, effort, folder, **options)


def own_limit(answer):
    """The model's own limit a failed answer met ("Fable"), where its message names the consultant's model; else None."""
    from . import usage
    name = usage.limit_name(answer.get("error") or "")
    return name if name and usage.matches(name, answer["model"]) else None


def past_spent(answer, text, root):
    """A consultant stopped by its model's own limit (Nov 24: Fable's, with Opus there to ask): that model is kept as
    spent, so Auto picks again everywhere (usage.mark_spent), and the family's pick now is asked in its place, once.
    The answer as it stands otherwise."""
    import time
    from . import usage
    name = own_limit(answer)
    if answered(answer) or not name:
        return answer
    clock = time.time()
    usage.mark_spent(answer["provider"], name, usage.lifts(answer["error"], clock), clock)
    usage.repick()
    model, effort, why = pick(answer["provider"])
    if model == answer["model"]:
        return answer
    return dict(ask(answer["provider"], text, model, effort, root), provider=answer["provider"], model=model,
                effort=effort, why=why, instead_of=dict(model=answer["model"], error=answer["error"]))


def consultants(root=None):
    """One consultant from each of up to two families (ticked and installed), and a note if only one family is
    here: never a second model of the same family passed off as another view."""
    from . import pool, usage
    fams = [k for k, p in providers.PROVIDERS.items() if providers.usable(p) and providers.supplies(p, "consult")][:2]
    # a family whose week stands where its builds pause is not asked: past it, a view would draw the person's credits
    # where they set colony not to (usage.builds_stop), or meet the limit itself; nor one past the project's own
    # week limit for it, the person's word that nothing new starts there for it
    shut = {k: ("past this project's limit for it" if root and pool._limited(root, k) else
                "at its stop" if _stopped(usage, k) else None) for k in fams}
    room = [k for k in fams if not shut[k]]
    preferred = root and pool.worker_priority(root)
    if preferred in fams and not _stopped(usage, preferred):
        return [(preferred, *pick(preferred))], "One consultant under the temporary all-tier provider preference."
    if root and pool.workers_only(root):
        return [], "The only permitted program is unavailable for consultation."
    note = ("only one model family is available here, so one consultant" if len(fams) == 1 else
            f"{next(k for k in fams if k not in room)}'s week is {shut[next(k for k in fams if k not in room)]}, "
            "so one consultant" if len(room) == 1 and len(fams) == 2 else None)
    return [(k, *pick(k)) for k in room], note


def _stopped(usage, key):
    try:
        return usage.builds_stop(key)
    except Exception:
        return None


def brief(root, decision, question, digest, plan=None, rnd=1, choices=None):
    """The brief, assembled here rather than by the asking agent: the person's own words (the live vision or legacy goal;
    the decision's roadmap item and the person's notes on it), the agent's digest of sourced facts, the question.
    Round one leaves the agent's plan out; round two shows the revised plan to check."""
    root = Path(root).resolve()
    road = board.roadmap(root)
    item = board.items(road).get(decision)
    subject = 'vision' if road['vision'] else 'goal'
    words = [f"The project's {subject}, in the person's words: {road['goal']}"] if road["goal"] else []
    if item:
        full = board.item_full(root, item)                    # its details file, where the line is only its title
        words.append(f"The decision concerns roadmap item {decision}: {item['text']}" + (f" ({full})" if full else ""))
    for n in board.notes(root):
        if (n["anchor"] or {}).get("item") == decision and n.get("author") in ("person", "monitor"):
            words.append(f"The person's note on it: {n['text']}")
    parts = [f"You are `consultant · {root.name} · this decision only`: a fresh, independent view on a decision in "
             "someone's project. Read nothing into who asked.", "## In the person's own words", "\n".join(words) or "(none recorded)",
             f"## The decision\n{question}",
             "## The asking agent's digest of the facts, with their sources",
             f"The digest is your material. Check a fact at its source (read-only, under {root}) only when your "
             "answer turns on it and you doubt it; don't survey the project.", digest.strip()]
    if rnd == 2 and plan:
        if choices:
            parts += ["## The person's choices on the consultant points", choices]
        parts += ["## The revised approach", plan.strip(), "## Your task", ROUND2]
    else:
        parts += ["## Your task", ROUND1]
    return "\n\n".join(parts)


def run(root, decision, question, digest, plan=None, rnd=1, pool=None):
    """One round: checks the rules, asks the consultants side by side, logs it all. Returns the
    record, or raises ValueError with the reason it won't run."""
    root = Path(root)
    s = board.registry()["settings"]
    if not s["consult"]:
        raise ValueError("consulting is off (colony settings consult on)")
    mine = [r for r in records(root) if r["decision"] == decision]
    accepted = next((r for r in mine if r["round"] == 1 and r["adopted"]), None)
    if rnd == 1 and any(r["round"] == 1 for r in mine):
        raise ValueError(f"{decision} has had its first round; a second runs only after a change from it is accepted")
    if rnd == 2 and not accepted:
        raise ValueError(f"a second round for {decision} runs only once the person, or you under a rule that makes it yours, accepted a change from the first")
    if rnd == 2 and any(r["round"] == 2 for r in mine):
        raise ValueError(f"{decision} has had both its rounds")
    if rnd == 2 and not plan:
        raise ValueError("a checking round needs the revised plan")
    who, note = consultants(root)
    if not who:
        raise ValueError("no provider that can consult is installed and on")
    text = brief(root, decision, question, digest, plan, rnd,
                 choices=accepted.get("gate_answer") if rnd == 2 else None)
    import concurrent.futures as cf
    with (pool or cf.ThreadPoolExecutor)(max_workers=2) as ex:
        futs = [(k, m, e, why, ex.submit(ask, k, text, m, e, root)) for k, m, e, why in who]
        answers = [dict(f.result(), provider=k, model=m, effort=e, why=why) for k, m, e, why, f in futs]
    answers = [past_spent(a, text, root) for a in answers]
    cost = sum(a.get("cost") or 0 for a in answers)
    rec = {"type": "consult", "id": "c" + secrets.token_hex(4), "at": board.now(), "decision": decision, "round": rnd,
           "question": question.strip(), "answers": answers, "cost": round(cost, 4), "note": note}
    if rnd == 2:
        rec["checked"] = dict(consult=accepted["id"], gate=accepted.get("gate"), words=accepted["adopted"],
                              points=[p for p in accepted.get("point_decisions", []) if p["decision"] == "accept"])
    board.append(root, "consults.jsonl", rec)          # logged with its cost either way; records() counts only views
    if not any(answered(a) for a in answers):
        why = "; ".join(f"{a['model']}: {a.get('error') or 'no answer'}" for a in answers)
        raise ValueError(f"No views came back ({why}). This attempt is not a round: run the same command again once "
                         "the consultants can be reached.")
    return rec


def adopt(root, cid, points, by_agent=None):
    """Which points were accepted (the person's words, or by number): the record that opens a second round. With
    by_agent, the agent adopted them itself, and by_agent says what made the decision its own (a standing rule, an
    answer of the person's); the board shows them as the agent's, never as the person's."""
    rec = next((r for r in records(root) if r["id"] == cid), None)
    if not rec:
        raise KeyError(cid)
    if rec.get("gate"):
        raise ValueError(f"Consultation {cid} is linked to gate {rec['gate']}: the person's choices on its points there are "
                         f"its adoption (in conversation: colony gate \"their words\" --answered {rec['gate']} --accept P1 --reject P2).")
    if not points.strip():
        raise ValueError("Record a change that was accepted.")
    if by_agent is not None and not by_agent.strip():
        raise ValueError("Say what makes this decision yours (the standing rule or answer that gives it to you).")
    board.append(root, "consults.jsonl", dict({"type": "adopted", "of": cid, "at": board.now(), "points": points.strip()},
                                              **({"by_agent": by_agent.strip()} if by_agent else {})))


def report(rec):
    """A consultation as the asking agent reads it: each answer with who gave it and why they were chosen, its
    cost, and what to do next."""
    out = [f"consultation {rec['id']} on {rec['decision']}, round {rec['round']} of at most 2: ${rec['cost']:.2f}"]
    if rec.get("note"):
        out.append(f"({rec['note']})")
    for n, x in enumerate(rec["answers"], 1):
        cost = f"${x['cost']:.2f}" if x.get("cost") is not None else "cost unknown"
        out += ["", f"## Consultant {n}: {x['model']} at {x['effort']} ({cost}; {x['why']})"]
        if x.get("instead_of"):
            out.append(f"(in place of {x['instead_of']['model']}, whose own limit was spent)")
        if answered(x):
            out.append(x["text"])
        else:
            out.append(f"[failed: {x.get('error') or 'no answer'}] No view from this consultant.")
    if rec["round"] == 1:
        out += ["", "Next: if the decision is yours (a standing rule or the person's answer gives it to you), take or "
                "drop each point yourself and record what you take: colony consult --adopt "
                f"{rec['id']} \"P1: ...\" --by-agent \"what makes it yours\". If it is the person's, "
                "bring them only the points that would fundamentally change or improve the approach, "
                "a few at most, as one gate. Write a JSON list of points with text and consultants (their numbered "
                "sources above), then link it: colony gate \"...\" --item "
                f"{rec['decision']} --consult {rec['id']} --points FILE. Rewording, naming and reorganising never count. "
                "The card is all the person reads before deciding, so each point is its own short report: beside text, "
                "give means (what it would change, in plain words, with an example), against (what taking it costs or "
                "risks), take (\"accept\" or \"reject\": what you would do) and because (why). "
                "The person accepts or rejects each point; the gate records adoption automatically. In conversation, "
                "use colony gate \"their words\" --answered ID --accept P1 --reject P2, covering every point. "
                "Only an accepted change opens a second round, to check the revised approach: colony consult "
                f"{rec['decision']} \"QUESTION\" --digest FILE --plan FILE, with round one's question and digest and "
                "your revised approach in the plan file."]
    else:
        out += ["", "This decision has had both its rounds. Fix what the checks found that holds up, and go on."]
    return "\n".join(out)
