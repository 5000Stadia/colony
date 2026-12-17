// The list and the tree are two views of one roadmap snapshot. Build the canvas only on first use.
(() => {
  const tree = document.getElementById('plan-tree'), toggle = document.querySelector('.tree-toggle');
  if (!tree || !toggle) return;
  const plot = tree.querySelector('.tree-plot'), box = tree.querySelector('.tree-window');
  const picker = tree.querySelector('select'), info = tree.querySelector('.tree-info');
  const chips = document.querySelector('.mplan-chips'), cards = document.getElementById('plan-cards');
  const nodes = new Map(), levels = ['done', 'doing', 'verify', 'held', 'todo'];
  const labels = ['Done', 'Building', 'To try', 'On hold', 'To come'], marks = ['✓', '◉', '◆', 'Ⅱ', '○'];
  const W = 164, H = 86, dx = 186, dy = 128;
  let scale = 1, width, height, current, selected;
  const save = () => {
    const roadmapTree = tree.hidden ? null : {item: selected.id, scale, left: box.scrollLeft, top: box.scrollTop};
    try { history.replaceState({...history.state, roadmapTree}, ''); } catch {}
  };
  const write = (parent, tag, text) => {
    const el = document.createElement(tag);
    el.textContent = text;
    parent.append(el);
    return el;
  };
  function build() {
    const titles = new Map();
    for (const group of document.getElementById('plan-lists').content.children) {
      for (const a of group.querySelectorAll('a')) {
        titles.set(new URL(a.getAttribute('href'), location.href).searchParams.get('id'), {a, state: group.dataset.state, ms: group.dataset.card.slice(3)});
      }
    }
    const data = JSON.parse(tree.dataset.nodes);
    let extent = 0, bottom = 0;
    for (const [, col, row] of data) { extent = Math.max(extent, Math.abs(col)); bottom = Math.max(bottom, row); }
    width = extent * 2 * dx + W + 36;
    height = bottom * dy + H + 44;
    plot.style.width = width + 'px';
    plot.style.height = height + 'px';
    const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
    svg.setAttribute('aria-hidden', 'true');
    plot.append(svg);
    for (const [id, col, row, before, named] of data) {
      const {a, state, ms} = titles.get(id), index = levels.indexOf(state);
      const x = width / 2 + col * dx, y = 22 + row * dy;
      const el = document.createElement('button');
      el.type = 'button';
      el.className = 'twig ' + state;
      el.dataset.item = id;
      Object.assign(el.style, {left: x - W / 2 + 'px', top: y + 'px', width: W + 'px', height: H + 'px'});
      const head = write(el, 'b', '');
      write(head, 'i', marks[index]).setAttribute('aria-hidden', 'true');
      write(head, 'span', labels[index]);
      write(head, 'small', /^M[0-9]{1,3}$/.test(ms) ? ms + '·' + id : id);
      write(el, 'span', a.textContent);
      el.title = ms + ' · ' + a.textContent;
      el.setAttribute('aria-pressed', 'false');
      plot.append(el);
      nodes.set(id, {id, el, a, state, ms, x, y, before, named, next: []});
    }
    for (const child of nodes.values()) for (const id of child.before) {
      const parent = nodes.get(id);
      if (!parent || parent === child) continue;
      parent.next.push(child);
      const path = document.createElementNS(svg.namespaceURI, 'path');
      const x = parent.x, y = parent.y + H, u = child.x, v = child.y;
      // Short curves fork and join. A link past other rows takes the channel beside the cards.
      const side = u < x ? 9 : width - 9;
      const d = v - y === dy - H ? `M${x},${y} C${x},${y+28} ${u},${v-28} ${u},${v}`
        : `M${x},${y} Q${x},${y+15} ${side},${y+15} V${v-15} Q${u},${v-15} ${u},${v}`;
      path.setAttribute('d', d);
      path.setAttribute('class', (child.named ? 'required ' : 'sequence ') + child.state);
      svg.append(path);
    }
    current = target(picker.value);
  }
  function target(ms) {
    const group = [...nodes.values()].filter(n => n.ms === ms);
    return group.find(n => n.state === 'doing') || group.find(n => n.state === 'todo' || n.state === 'verify') || group.find(n => n.state === 'held') || group[0];
  }
  function size(factor) {
    scale = Math.min(1.6, Math.max(.55, factor));
    plot.style.transform = 'scale(' + scale + ')';
    const space = plot.parentElement;
    space.style.width = Math.ceil(width * scale) + 'px';
    space.style.height = Math.ceil(height * scale) + 'px';
    for (const b of tree.querySelectorAll('[data-zoom]')) b.disabled = +b.dataset.zoom < 0 ? scale <= .55 : scale >= 1.6;
  }
  function select(n, center) {
    selected?.el.setAttribute('aria-pressed', 'false');
    selected = n;
    n.el.setAttribute('aria-pressed', 'true');
    picker.value = n.ms;
    if (center) box.scrollTo(n.x * scale - box.clientWidth / 2, (n.y + H / 2) * scale - box.clientHeight / 2);
    info.replaceChildren();
    const link = n.a.cloneNode(true);
    link.textContent = n.id + ' · ' + n.a.textContent + ' ↗';
    info.append(link);
    const row = (title, group) => {
      if (!group.length) return;
      const line = write(info, 'div', title);
      for (const item of group) {
        const button = write(line, 'button', item);
        button.type = 'button';
        const to = nodes.get(item);
        if (to) {
          button.title = to.a.textContent;
          button.onclick = () => { select(to, true); to.el.focus({preventScroll:true}); };
        } else { button.disabled = true; button.textContent += ' missing'; }
      }
    };
    row(n.named ? 'Requires' : 'Follows', n.before);
    row('Unlocks', n.next.filter(i => i.named).map(i => i.id));
    row('Next', n.next.filter(i => !i.named).map(i => i.id));
    save();
  }
  function show(open, prior) {
    tree.hidden = !open;
    chips.hidden = cards.hidden = open;
    toggle.setAttribute('aria-expanded', String(open));
    toggle.querySelector('span').textContent = open ? 'List' : 'Tree';
    if (open) {
      if (!nodes.size) build();
      if (!prior) toggle.closest('.mplan').scrollIntoView({block:'start'});
      size(prior?.scale || Math.min(1, box.clientWidth / Math.min(386, width)));
      select(nodes.get(prior?.item) || selected || current, true);
      if (prior && nodes.has(prior.item)) box.scrollTo(prior.left, prior.top);
    }
    save();
  }
  toggle.hidden = false;
  toggle.onclick = () => {
    if (!tree.hidden && location.hash === '#tree') history.replaceState(history.state, '', location.pathname + location.search);
    show(tree.hidden);
  };
  picker.onchange = () => select(target(picker.value), true);
  tree.querySelector('.tree-home').onclick = () => select(current, true);
  plot.onclick = ev => {
    const item = ev.target.closest('[data-item]');
    if (item) select(nodes.get(item.dataset.item), false);
  };
  for (const button of tree.querySelectorAll('[data-zoom]')) button.onclick = () => {
    const x = box.scrollLeft + box.clientWidth / 2, y = box.scrollTop + box.clientHeight / 2, was = scale;
    size(scale + Number(button.dataset.zoom) * .15);
    box.scrollTo(x * scale / was - box.clientWidth / 2, y * scale / was - box.clientHeight / 2);
    save();
  };
  info.addEventListener('click', e => { if (e.target.closest('a')) save(); }, true);
  // Touch and keyboard use native scrolling. Allow dragging the empty canvas with a mouse too.
  box.onpointerdown = ev => {
    if (ev.pointerType !== 'mouse' || ev.button || ev.target.closest('button')) return;
    box.setPointerCapture(ev.pointerId);
    const x = ev.clientX + box.scrollLeft, y = ev.clientY + box.scrollTop;
    box.onpointermove = e => box.scrollTo(x - e.clientX, y - e.clientY);
  };
  box.onlostpointercapture = () => { box.onpointermove = null; };
  if (history.state?.roadmapTree) show(true, history.state.roadmapTree);
  else if (location.hash === '#tree') show(true);
})();
