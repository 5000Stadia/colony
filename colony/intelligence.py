"""Goal-first Auto choices from comparable AA Intelligence Index/task-cost evidence.

The free Artificial Analysis API gives every pair it measures its Intelligence Index and that index's cost per task,
current each day, within the index version the reply names. A pair it doesn't measure (an older model's lower
settings, an effort it never runs) is no candidate: nothing is estimated or carried, and no page is read.
"""
import json
import math
import re
from pathlib import Path

LEVELS = ('none', 'minimal', 'low', 'medium', 'high', 'xhigh', 'max')
SHARES = {'main': 0.5, 'routine': 0.25, 'chores': 0}
POSITIONS = ('Intelligence +3', 'Intelligence +2', 'Intelligence +1', 'Balanced', 'Economy +1', 'Economy +2', 'Economy +3')
POLICY = 'intelligence-targets-v3'
SPREAD = 2
TOLERANCE = 1             # comparing second opinions and plan reviewers
PRICE = 'Price per 1M tokens (blended 3:1)'             # 3 input tokens to 1 output


def position(value):
    try:
        n = int(str(value))
    except (ValueError, TypeError):
        raise ValueError('Auto balance must be a whole number from 0 to 6')
    if not 0 <= n <= 6:
        raise ValueError('Auto balance must be a whole number from 0 to 6')
    return n


def records(points):
    out = []
    for p in points:
        for metric, domain, title, unit in (('score', 'overall', 'Intelligence Index', 'points'),
                                           ('cost', 'cost', 'Cost per Intelligence Index task', 'usd'),
                                           ('price', 'cost', PRICE, 'usd')):
            if p.get(metric) is not None:
                out.append(dict(model=p['model'], effort=p['effort'], source='Artificial Analysis', kind='independent',
                                benchmark=title, version=p['version'], domain=domain, value=p[metric], unit=unit,
                                date=p['date'], url=p['url'], note='Primary model-page measurement'))
    return out


def bundled_records():
    return records(json.loads(Path(__file__).with_name('data').joinpath('aa-pairs.json').read_text()))


def valid(value, metric):
    return isinstance(value, (float, int)) and not isinstance(value, bool) and math.isfinite(value) and (
        0 <= value <= 100 if metric == 'score' else value > 0)


def candidates(rows, lineup):
    """Each lineup pair's Intelligence Index and cost per task, as Artificial Analysis measured them.

    The API's rows, once it has spoken (else the records colony ships, for a board with no key yet): one source,
    its newest index version, each pair's newest measurement of that version. A pair needs its index; its cost
    comes with it, and one without (rare) stays out of every choice that weighs cost.
    """
    from .bench import API_SOURCE, COST
    models = {m: (family, levels or [None]) for family, m, _, levels in lineup}
    found = {}
    for r in rows:
        if r['model'] not in models or not r['source'].startswith('Artificial Analysis') or r['kind'] != 'independent':
            continue
        name = r['benchmark'].lower()
        metric = ('score' if r['domain'] == 'overall' and r['unit'] == 'points' and 'intelligence index' in name else
                  'cost' if r['domain'] == 'cost' and r['unit'] == 'usd' and (r['benchmark'] == COST or (
                      'intelligence index' in name and 'per' in name and 'task' in name)) else None)
        if not metric or not valid(r['value'], metric):
            continue
        effort = r.get('effort')
        if effort not in LEVELS and not (effort is None and models[r['model']][1] == [None]
                                         and '(reasoning)' in (r.get('note') or '').lower()):
            continue
        found.setdefault(r['source'] == API_SOURCE, []).append((metric, effort, r))
    chosen = found.get(True) if any(m == 'score' for m, _, _ in found.get(True, [])) else found.get(False, [])
    number = lambda v: (tuple(map(int, re.findall(r'\d+', v or ''))), v or '')
    versions = {r.get('version') for m, _, r in chosen if m == 'score'}
    if not versions:
        return []
    version = max(versions, key=number)
    newest = {}
    for metric, effort, r in chosen:
        # A cost row the reply didn't version is its index's: the API gives the two together.
        if (r.get('version') or version) != version:
            continue
        slot = newest.setdefault((r['model'], effort), {})
        if metric not in slot or (r['date'], str(r.get('note'))) > (slot[metric]['date'], str(slot[metric].get('note'))):
            slot[metric] = r
    out = []
    for model, (family, levels) in models.items():
        for effort in levels:
            point = newest.get((model, effort), {})
            if 'score' not in point:
                continue
            score, cost = point['score'], point.get('cost')
            if cost and cost['date'] != score['date']:
                cost = None                                   # never a cost from another day's measurement
            evidence = {k: dict(value=v['value'], url=v['url'], date=v['date'], source=v['source'])
                        for k, v in (('score', score), ('cost', cost)) if v}
            out.append(dict(model=model, effort=effort, family=family, score=score['value'],
                            cost=cost['value'] if cost else None, version=version,
                            evidence=dict(score=evidence['score'], cost=evidence.get('cost'))))
    return out


def pairs(entries):
    return [e['pair'] for e in entries if e.get('pair')]


def chart_points(entries):
    """The measured choices that can be plotted on the intelligence vs. cost graph."""
    return [p for p in pairs(entries) if p['cost'] is not None and p['cost'] > 0]


def best_buys(points):
    """Keep priced pairs with no strictly smarter, cheaper pair in the same set."""
    priced = [p for p in points if p['cost'] is not None and p['cost'] > 0]
    return [p for p in priced if not any(q['cost'] < p['cost'] and q['score'] > p['score'] for q in priced)]


def knee(points):
    """The score furthest above the cheapest-to-top chord on the log task-cost frontier."""
    frontier = best_buys(points)
    if not frontier:
        return None
    cheapest = min(frontier, key=lambda p: (p['cost'], -p['score']))
    top = max(frontier, key=lambda p: (p['score'], -p['cost']))
    start = math.log10(cheapest['cost'])
    width = math.log10(top['cost']) - start
    if not width:
        return top['score']
    rise = top['score'] - cheapest['score']

    def distance(p):
        chord = cheapest['score'] + rise * ((math.log10(p['cost']) - start) / width)
        return p['score'] - chord, -p['cost']

    return max(frontier, key=distance)['score']


def pick(family, role, points, balance=3, *, bounds=None, blocked=(), held=None):
    """Pick from the role's eligible points at the shared (floor, ceiling)."""
    balance = position(balance)
    mine = [p for p in points if p['family'] == family and
            {'model': p['model'], 'effort': p['effort']} not in blocked]
    priced = [p for p in mine if p['cost'] is not None and p['cost'] > 0]
    if not priced:
        return None
    floor, ceiling = bounds if bounds is not None else (knee(points), max(p['score'] for p in points))

    def cheapest(p):
        return p['cost'], -p['score'], p['model'], p['effort'] or ''

    if role == 'rote':
        chosen = min(priced, key=lambda p: (-p['score'] / p['cost'], *cheapest(p)))
        reason = 'Most Intelligence Index points per task-dollar'
        target = None
    else:
        target = ceiling
        if role in SHARES:
            span = ceiling - floor
            shift = (3 - balance) * (span / 6)
            target = min(ceiling, floor + SHARES[role] * span + shift)
        buys = best_buys(priced)
        fits = [p for p in buys if abs(p['score'] - target) <= SPREAD]
        if role == 'main' and held:
            current = next((p for p in fits if p['model'] == held['model'] and p['effort'] == held.get('effort')), None)
        else:
            current = None
        chosen = current or (min(fits, key=cheapest) if fits else
                             min(buys, key=lambda p: (abs(p['score'] - target), *cheapest(p))))
        floor_text = 'unavailable' if floor is None else f'{floor:.2f}'
        reason = f'Target {target:.2f}, floor {floor_text}, ceiling {ceiling:.2f}'
    evidence = dict(chosen, ceiling=ceiling, floor=floor, target=target, balance=balance)
    return dict(model=chosen['model'], effort=chosen['effort'], policy=POLICY, evidence=evidence,
                why=f"{reason}. Index {chosen['score']:.2f}, ${chosen['cost']:.4g}/task ({chosen['version']})")


def health(entries=None, today=None):
    """Model-data health in short lines: (problems, notes, summary). A problem: Artificial Analysis hasn't answered
    for over two days with a key connected, so scores and prices stand as of the day they last came (the address it
    retired on Nov 4, 2026 went unnoticed for five). Notes: a lineup model with no cost per task, which Auto
    therefore can't choose; the older models left out because a newer version of theirs is scored."""
    import datetime
    from . import bench, board
    last = bench.fetched()
    problems, notes = [], []
    came = str(last.get('last') or bench.snapshot()[1] or '')
    try:
        days = (datetime.date.fromisoformat(today or board.now()[:10]) - datetime.date.fromisoformat(came)).days
    except ValueError:
        days = None
    if last.get('error') and bench.aa_key() and (days is None or days > 2):
        problems.append(f"Artificial Analysis hasn't answered since {came or 'the first try'} ({last['error']}); "
                        "Auto chooses on the scores and prices of that day")
    points = pairs(bench.standings() if entries is None else entries)
    priced = {p['model'] for p in points if p['cost'] is not None}
    notes += [f"{label} has no cost per task from Artificial Analysis yet, so Auto can't choose it"
              for _, model, label, _ in bench.lineup() if model not in priced]
    old = bench.superseded()
    if old:
        notes.append("left out for a newer version of their own: " + ', '.join(sorted(bench.name(m) for m in old)))
    summary = (f"{len({p['model'] for p in points})} models, {len(points)} settings, scored by Artificial Analysis"
               + (f" (Intelligence Index {points[0]['version']})" if points else '') + (f" on {came}" if came else '')
               if points else 'no Artificial Analysis data yet')
    return problems, notes, summary
