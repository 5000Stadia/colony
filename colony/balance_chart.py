"""The balance slider's preview of measured Intelligence Index points and task cost."""
import math
import time
from html import escape

from . import bench, intelligence, providers


ROLES = {'main': 'Lead agent', 'routine': 'Routine helper', 'chores': 'Chores helper', 'rote': 'Rote helper',
         'step-up': 'Step-up helper', 'consultant': 'Consultant'}

GUIDE = {
    'main': 'The primary agent steers the project. Balanced aims halfway from the cost curve’s bend to the everyday ceiling. The lead keeps a competitive choice inside the range to avoid needless changes.',
    'routine': 'Builds and reviews. Balanced aims one quarter of the way from the bend to the everyday ceiling.',
    'chores': 'Small changes and checks. Balanced aims at the bend, where extra intelligence starts getting more expensive.',
    'rote': 'Mechanical tasks. Auto looks for the most Intelligence Index points per dollar at every slider position.',
    'step-up': 'One difficult diagnosis. Auto aims at the highest eligible score, including models with a separate weekly limit.',
    'consultant': 'Independent advice on consequential decisions. Auto uses the same high target as a step-up helper.',
}


def choice(family, role, pick, dot, waiting):
    """One provider's recommendation, backed by the same point as the Settings preview."""
    model, metrics, target = 'No comparable choice', 'Keep the accepted model', ''
    if pick:
        evidence = pick['evidence']
        model = escape(bench.name(pick['model'])) + (' · ' + escape(pick['effort']) if pick.get('effort') else '')
        metrics = f"Index {evidence['score']:g} · ${evidence['cost']:.4g}/task"
        if evidence['target'] is not None:
            bend = f" · Bend {evidence['floor']:g}" if evidence['floor'] is not None else ""
            target = f"Target {evidence['target']:g}{bend} · Ceiling {evidence['ceiling']:g}"
    return (f"<tr data-family='{escape(family)}' data-role='{escape(role)}' data-pick='{dot}' data-target='{target}'"
            f"{' data-approval' if waiting else ''}><th scope='row'>{escape(providers.get(family).label)}</th>"
            f"<td>{model}<small>{metrics}{' · Approval required' if waiting else ''}</small></td></tr>")


def preview(points, families, roles, default, selected, panels):
    graph = chart(points, families, roles, default)
    if not points:
        return graph
    label = escape(intelligence.POSITIONS[selected])
    notes = ''.join(f"<p data-guide='{role}' hidden>{escape(GUIDE[role])}</p>" for role in roles)
    return (f"<div class='model-explore'><label>Preview balance <output>{label}</output>"
            f"<input type='range' min='0' max='6' step='1' value='{selected}' aria-valuetext='{label}'>"
            "<span>Intelligence</span><span>Economy</span></label>" + graph + "</div>"
            "<div class='model-guide'><h3></h3>" + notes + "<b data-target-line></b>"
            "<div aria-live='polite'>" + ''.join(panels) + "</div>"
            "<details><summary>How the scores work</summary>"
            "<p>Higher points score better. Farther right costs more per benchmark task. The cost axis uses a logarithmic scale so small and large costs fit together.</p>"
            f"<p>Auto looks for the cheapest competitive choice within {intelligence.SPREAD} points of the target. "
            "If none fits, it uses the closest competitive score. The bend and ceiling come from the shared model pool. "
            "Each slider step shifts the lead, routine and chores targets by one sixth of that span.</p>"
            "<p>Auto compares models within each provider against that target. Availability, usage limits, project settings and approvals can change what actually runs.</p></details>"
            f"<p class='muted'>Saved balance · {label}. This preview shows recommendations. Running consoles can still have an earlier model. "
            "Benchmark costs are for comparison only.</p><a href='/settings#default-intelligence'>Open intelligence settings →</a></div>")


def chart(points, families, roles, default):
    if not points:
        return "<p class='muted'>The graph needs a measured Intelligence Index and cost per task for the same model and effort.</p>"
    # Fixed scales across slider stops and programs, including when there is only one measurement.
    low = math.floor(math.log10(min(p['cost'] for p in points)))
    high = max(low + 1, math.ceil(math.log10(max(p['cost'] for p in points))))
    top = max(20, math.ceil(max(p['score'] for p in points) / 20) * 20)
    x = lambda cost: 32 + 272 * (math.log10(cost) - low) / (high - low)
    y = lambda score: 137 - 118 * score / top
    grid = []
    for score in range(0, top + 1, 20):
        grid.append(f"<path d='M32 {y(score):.2f}h272'/><text x='24' y='{y(score)+4:.2f}' text-anchor='end'>{score}</text>")
    for power in range(low, high + 1, max(1, math.ceil((high - low) / 5))):
        pos = x(10**power)
        grid.append(f"<path d='M{pos:.2f} 19v118'/><text x='{pos:.2f}' y='153' text-anchor='middle'>${10**power:g}</text>")
    dots = []
    for index, p in enumerate(points):
        model = bench.name(p['model']) + (f" · {p['effort']}" if p['effort'] else '')
        metrics = f"Index {p['score']:g} · ${p['cost']:.4g}/task"
        dots.append(f"<circle cx='{x(p['cost']):.2f}' cy='{y(p['score']):.2f}' r='3.6' "
                    f"data-dot='{index}' data-family='{escape(p['family'])}' data-mid='{escape(p['model'])}' data-model='{escape(model)}' "
                    f"data-metrics='{escape(metrics)}'><title>{escape(model)} · {escape(metrics)}</title></circle>")
    programs = ''.join(f"<option value='{escape(f)}'{' selected' if f == default else ''}>{escape(providers.get(f).label)}</option>"
                       for f in families)
    seats = ''.join(f"<option value='{role}'>{ROLES[role]}</option>" for role in roles)
    program = (f"<select aria-label='Preview program' data-program>{programs}</select>" if len(families) > 1 else
               f"<span data-program='{escape(families[0])}'>{escape(providers.get(families[0]).label)}</span>")
    return ("<figure class='balance-chart' hidden><figcaption>Intelligence vs. cost</figcaption>"
            f"<div class='balance-filters'>{program}<select aria-label='Preview role' data-role>{seats}</select></div>"
            "<svg viewBox='0 0 332 178' tabindex='0' role='group' aria-label='Artificial Analysis Intelligence Index by cost per task. "
            "Tap a point or use the left and right arrow keys to inspect measurements. Escape returns to the Auto choice.'>"
            "<text x='32' y='11'>Intelligence Index</text><g class='balance-grid'>" + ''.join(grid) + "</g>"
            "<text x='168' y='174' text-anchor='middle'>Cost per task (USD, log scale)</text>"
            + ''.join(dots) + "<circle class='balance-ring' r='7' visibility='hidden'/></svg>"
            "<div aria-live='polite'><div class='balance-pick'><strong></strong><span></span></div>"
            "<div class='balance-stops' hidden></div></div>"
            f"<small>Artificial Analysis {escape(points[0]['version'] or '')} · The filled ring follows the slider. "
            "Open rings mark its other choices. Tap any point for details.</small></figure>")


def _usd(value):
    if value is None:
        return "—"
    return "&lt;$0.01" if 0 < value < 0.005 else f"${value:,.2f}"


def workload(results, project=False, program=None):
    past = results["default"]
    count, priced = past["turns"], past["priced"]
    if not count:
        if program:
            label = escape(providers.get(program).label)
            return f"<p class='muted'>No finished turns with recorded token usage for {label}.</p>"
        return "<p class='muted'>Recent cost will appear after an agent finishes a turn with recorded token usage.</p>"
    title = f"Last {count} finished agent {'turn' if count == 1 else 'turns'}"
    recorded = f"Recorded {_usd(past['actual'])} at API rates" if priced else "Recorded prices unavailable"
    if 0 < priced < count:
        recorded += f" · {priced} of {count} turns priced"
    scopes = []
    for scope, result in results.items():
        selected, rows = [], []
        for n, (label, (amount, delta, fallback)) in enumerate(zip(intelligence.POSITIONS, result["options"])):
            percent = "—" if delta is None else ("0%" if abs(delta) < 0.05 else f"{delta:+.1f}%")
            estimate = f"Estimated {_usd(amount)}" if amount is not None else "Estimate unavailable"
            versus = f"{percent} vs Balanced" if delta is not None else ""
            note = f" · {fallback} repriced at fixed token counts" if fallback else ""
            selected.append(f"<div data-recent-stop='{n}' hidden><strong>{estimate}</strong> "
                            f"<span>{versus}</span><small>{recorded}{note}</small></div>")
            rows.append(f"<tr data-recent-stop='{n}'><th scope='row'>{label}</th><td>{_usd(amount)}</td><td>{percent}</td></tr>")
        scopes.append(f"<div data-recent-scope='{scope}' hidden><div class='recent-estimate' aria-live='polite'>"
                      + "".join(selected) + "</div><details data-recent-detail='compare'><summary>Compare all seven settings</summary>"
                      "<table><thead><tr><th scope='col'>Balance</th><th scope='col'>Estimate</th>"
                      "<th scope='col'>vs Balanced</th></tr></thead><tbody>" + "".join(rows) + "</tbody></table></details></div>")
    used = []
    for (role, program, model, effort), turns in past["use"].most_common():
        tier = ROLES.get(role, "Other helper")
        name = bench.name(model) if model else "Model unavailable"
        label = providers.get(program).label + " · " + name + (" · " + effort if effort else "")
        used.append(f"<tr><th scope='row'>{tier}<small>{escape(label)}</small></th><td>{turns}</td></tr>")
    earliest, latest = (time.strftime("%b %-d, %-I:%M %p", time.localtime(t)) for t in past["span"])
    period = earliest if earliest == latest else f"{earliest} to {latest}"
    multiple = " · A turn can use more than one model or effort." if sum(past["use"].values()) > count else ""
    return (f"<h3>{title}</h3>" + "".join(scopes)
            + "<details data-recent-detail='tiers'><summary>Recorded models and tiers</summary>"
            f"<small>{escape(period)}{multiple}</small><table><thead><tr><th scope='col'>Role and model</th>"
            "<th scope='col'>Turns</th></tr></thead><tbody>" + "".join(used) + "</tbody></table></details>"
            "<details data-recent-detail='method'><summary>How costs are estimated</summary><small>Recorded tokens priced in USD at current API "
            "rates. Estimates apply Artificial Analysis cost ratios for each model and effort. Where a comparison is "
            "missing, the estimate reprices the same token counts. Estimates keep the same programs and turns, "
            "hold pinned roles at their recorded costs, and use accepted models while approval is pending."
            + (" A project override applies on that project's current program." if project else "")
            + "</small></details>")


WORKLOAD_SCRIPT = """<script>
(() => {
  const box = document.currentScript.closest('.auto-balance');
  const area = box.querySelector('.balance-workload'), slider = box.querySelector('input[type=range]');
  const provider = area.querySelector('[data-recent-provider]'), report = area.querySelector('[data-recent-report]');
  const reports = new Map();
  let expanded = new Set();
  function show() {
    const scope = slider.disabled ? 'default' : 'own';
    const sections = [...report.querySelectorAll('[data-recent-scope]')];
    for (const section of sections) {
      section.hidden = sections.length > 1 && section.dataset.recentScope !== scope;
      for (const position of section.querySelectorAll('[data-recent-stop]')) {
        const active = position.dataset.recentStop === slider.value;
        if (position.tagName === 'TR') {
          if (active) position.setAttribute('aria-current', 'true');
          else position.removeAttribute('aria-current');
        } else position.hidden = !active;
      }
    }
  }
  async function load() {
    const choice = provider.value;
    const details = [...report.querySelectorAll('details[data-recent-detail]')].filter(d => !d.closest('[hidden]'));
    if (details.length) expanded = new Set(details.filter(d => d.open).map(d => d.dataset.recentDetail));
    if (!reports.has(choice)) {
      const url = new URL(area.dataset.src, location.href);
      if (choice) url.searchParams.set('program', choice);
      reports.set(choice, fetch(url).then(response => {
        if (!response.ok) throw new Error('Recent cost unavailable');
        return response.text();
      }));
    }
    report.innerHTML = "<p class='muted' role='status'>Reading recent agent turns…</p>";
    try {
      const html = await reports.get(choice);
      if (provider.value !== choice) return;
      report.innerHTML = html;
      for (const detail of report.querySelectorAll('details[data-recent-detail]'))
        detail.open = expanded.has(detail.dataset.recentDetail);
      show();
    } catch {
      reports.delete(choice);
      if (provider.value === choice) report.textContent = 'Recent cost is unavailable. Reload Settings to try again.';
    }
  }
  box.addEventListener('input', show);
  box.addEventListener('change', show);
  provider.addEventListener('change', load);
  const section = box.closest('#set-intelligence');
  if (section && !section.open) section.addEventListener('toggle', load, {once:true});
  else load();
})();
</script>"""


SCRIPT = """<script>
(async () => {
  const box = document.currentScript.closest('.auto-balance');
  const preview = box.dataset.preview;
  if (preview) {
    if ('IntersectionObserver' in window) {
      await new Promise(resolve => {
        const observer = new IntersectionObserver(entries => {
          if (entries.some(e => e.isIntersecting)) { observer.disconnect(); resolve(); }
        }, {rootMargin: '360px'});
        observer.observe(box);
        document.addEventListener('colony-leave', () => observer.disconnect(), {once:true});
      });
    }
    try {
      const response = await fetch(preview);
      if (!response.ok) throw new Error();
      box.innerHTML = await response.text();
    } catch {
      box.textContent = 'Model choices are unavailable. Reload Usage to try again.';
      return;
    }
  }
  const chart = box.querySelector('.balance-chart');
  if (!chart) return;
  const slider = box.querySelector('input[type=range]'), program = chart.querySelector('[data-program]');
  const role = chart.querySelector('[data-role]'), ring = chart.querySelector('.balance-ring');
  const dots = [...chart.querySelectorAll('[data-dot]')];
  const svg = chart.querySelector('svg'), stops = chart.querySelector('.balance-stops');
  const arrival = preview && new URLSearchParams(location.search).get('model');
  let inspected = arrival && dots.find(dot => dot.dataset.mid === arrival);
  if (inspected && program.tagName === 'SELECT') program.value = inspected.dataset.family;
  function draw() {
    const family = program.value || program.dataset.program;
    const scope = slider.disabled ? 'default' : 'own';
    const all = [...box.querySelectorAll('[data-balance] tr[data-family]')];
    for (const row of all) row.hidden = preview ? row.dataset.role !== role.value :
      !!row.dataset.scope && row.dataset.scope !== scope;
    const rows = all.filter(row => !row.hidden && row.dataset.family === family && row.dataset.role === role.value);
    const row = rows.find(r => r.closest('[data-balance]').dataset.balance === slider.value);
    if (preview) {
      for (const panel of box.querySelectorAll('[data-balance]')) {
        panel.hidden = panel.dataset.balance !== slider.value;
        if (!panel.hidden) {
          const label = panel.querySelector('strong').textContent;
          box.querySelector('output').textContent = label;
          slider.setAttribute('aria-valuetext', label);
        }
      }
      box.querySelector('h3').textContent = role.selectedOptions[0].textContent;
      for (const note of box.querySelectorAll('[data-guide]')) note.hidden = note.dataset.guide !== role.value;
      box.querySelector('[data-target-line]').textContent = row?.dataset.target || '';
    }
    const alternatives = new Set(rows.map(r => r.dataset.pick));
    const pick = dots.find(dot => dot.dataset.dot === row?.dataset.pick);
    for (const dot of dots) {
      dot.style.display = dot.dataset.family === family ? '' : 'none';
      dot.classList.toggle('alternative', alternatives.has(dot.dataset.dot));
      dot.classList.toggle('picked', dot === pick);
      dot.classList.toggle('inspected', dot === inspected);
    }
    ring.setAttribute('visibility', pick ? 'visible' : 'hidden');
    if (pick) for (const k of ['cx', 'cy']) ring.setAttribute(k, pick.getAttribute(k));
    const shown = inspected || pick;
    chart.querySelector('.balance-pick strong').textContent = shown ? shown.dataset.model : 'No comparable Auto choice';
    chart.querySelector('.balance-pick span').textContent = shown
      ? shown.dataset.metrics + (shown === pick && row.hasAttribute('data-approval') ? ' · Approval required' : '')
      : 'The accepted choice stays in effect.';
    stops.hidden = !inspected;
    if (inspected) {
      const labels = rows.filter(r => r.dataset.pick === inspected.dataset.dot)
        .map(r => r.closest('[data-balance]').querySelector('strong').textContent);
      stops.textContent = labels.length === rows.length && labels.length ? 'Selected at all seven positions.'
        : labels.length ? 'Selected at ' + labels.join(', ') + '.' : 'No slider position selects this point for this role.';
    }
  }
  function reset() { inspected = null; draw(); }
  const visible = () => dots.filter(dot => dot.style.display !== 'none');
  svg.addEventListener('click', event => {
    const at = new DOMPoint(event.clientX, event.clientY).matrixTransform(svg.getScreenCTM().inverse());
    let closest, distance = 12;
    for (const dot of visible()) {
      const d = Math.hypot(dot.cx.baseVal.value - at.x, dot.cy.baseVal.value - at.y);
      if (d < distance) { closest = dot; distance = d; }
    }
    inspected = closest === inspected ? null : closest; draw();
  });
  svg.addEventListener('keydown', event => {
    if (event.key === 'Escape') { reset(); return; }
    if (!['ArrowLeft', 'ArrowRight'].includes(event.key)) return;
    const ordered = visible().sort((a, b) => a.cx.baseVal.value - b.cx.baseVal.value || b.cy.baseVal.value - a.cy.baseVal.value);
    if (!ordered.length) return;
    event.preventDefault();
    const index = ordered.indexOf(inspected || chart.querySelector('.picked'));
    inspected = ordered[Math.max(0, Math.min(ordered.length - 1, index + (event.key === 'ArrowLeft' ? -1 : 1)))];
    draw();
  });
  box.addEventListener('input', reset);
  box.addEventListener('change', reset);
  draw(); chart.hidden = false;
})();
</script>"""
