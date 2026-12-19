// One drawing in the strip's own coordinates. Each working project shows its own tinted crop of it, which moves with
// its tab when the strip scrolls under a finger.
(() => {
  const nav = document.querySelector('nav'), row = nav?.querySelector('.navrow');
  if (!row) return;
  const svg = (tag, attrs, parent) => {
    const node = document.createElementNS('http://www.w3.org/2000/svg', tag);
    for (const [k,v] of Object.entries(attrs)) node.setAttribute(k, v);
    parent.append(node);
    return node;
  };
  const stops = (gradient, color, list) =>
    list.forEach(([offset, opacity]) => svg('stop', {offset, 'stop-color':color, 'stop-opacity':opacity}, gradient));
  const source = svg('svg', {width:0,height:0,'aria-hidden':true,style:'position:absolute;pointer-events:none'}, nav);
  const defs = svg('defs',{},source);
  const wave = svg('g', {id:'project-wave',fill:'none',stroke:'currentColor'}, defs);
  function trail(y, strokes) {
    return {y, paths:strokes.map(([width,opacity,stroke='currentColor',offset]) => {
      const path = svg('path',{'stroke-width':width,opacity,stroke},wave);
      if (offset) path.setAttribute('transform','translate(0 '+offset+')');
      return path;
    })};
  }
  // Fan fine strands out from the low, bright edge, following its rhythm.
  const edge = (x,t) => 36 + (4.8 + 2.2*Math.sin(x*.021-t*.65))*Math.sin(x*.055-t)
    + 1.35*Math.sin(x*.086-t*1.25);
  const crest = (x,t) => 29 + 6.4*Math.sin(x*.036+t*.54) + 2.4*Math.sin(x*.071-t*.31);
  // Energy pulses ride the bright edge, `spacing` apart and 1.75 times its own pace: a spark at each head, in every
  // window it crosses, and a glow fading along the line behind it. They have a layer of their own, brighter than the
  // wave's.
  const waveSpeed = 1 / (.055 * 340);
  const pace = 1.75 * waveSpeed, spacing = 460, tail = 44, halo = 6.5;
  const glow = svg('linearGradient', {id:'project-pulse-glow',gradientUnits:'userSpaceOnUse',spreadMethod:'repeat',
    x1:0,y1:0,x2:spacing,y2:0}, defs);
  stops(glow, 'white', [[0,0],[1-tail/spacing,0],[1-tail/spacing*.45,.2],[1,.8]]);
  stops(svg('radialGradient',{id:'project-spark'},defs), 'white', [[0,1],[.3,.9],[1,0]]);
  const pulse = svg('g', {id:'project-pulse',fill:'none','stroke-linecap':'round'}, defs);
  const streak = svg('path', {stroke:'url(#project-pulse-glow)','stroke-width':2.2}, pulse);
  // Tiny discharges run on two strands. Trace the moving curves at the current time so the light
  // can overtake an orb without changing the phase of the wave under it.
  const arcs = svg('g', {'stroke-linejoin':'round'}, pulse);
  const wire = svg('path', {id:'project-wire'}, defs);
  svg('use', {href:'#project-wire',stroke:'currentColor','stroke-width':2.7,opacity:.61}, arcs);
  svg('use', {href:'#project-wire',stroke:'white','stroke-width':1.2}, arcs);
  const strand = f => (x,t) => (1-f)*edge(x,t) + f*crest(x,t);
  const inner = strand(.4);
  function electricity(ms,t,first,end) {
    const interval = 312, lead = ms * waveSpeed * 2.25 % interval;
    let d = '';
    for (let x = lead + Math.ceil((first-lead)/interval)*interval; x <= end+interval; x += interval) {
      for (const [at,y,length] of [[x,edge,24],[x-127,inner,17]]) {
        if (at < first || at-length > end) continue;
        const point = (back,dy) => {
          const u = at - back*length;
          return u.toFixed(1)+' '+(y(u,t)+dy).toFixed(2);
        };
        const bend = 1.6 + .65*Math.sin(at*.28);
        d += 'M'+point(1,0)+'L'+point(.78,.3)+'L'+point(.53,-bend)+'L'+point(.6,bend)
          +'L'+point(.26,-.45)+'L'+point(0,0)+'M'+point(.53,-bend)+'L'+point(.69,-bend-1.6);
      }
    }
    wire.setAttribute('d',d);
  }
  const trails = [
    ...[.2,.4,.6,.8].map(f => trail(strand(f), [[.85,.16]])),
    trail(crest, [[12,.08],[4,.15],[1.3,.4,'white']]),
    trail((x,t) => 38 + 4.8*Math.sin(x*.069-t*.79+2) + 2.4*Math.cos(x*.026+t*.46),
      [[8,.12],[4,.21],[1.5,.48,'white']]),
    // Two fainter copies of the same edge give depth without independent motion.
    trail(edge, [
      [3,.18,'currentColor',-11],[1.5,.38,'white',-11],
      [4,.22,'currentColor',-5.5],[1.8,.52,'white',-5.5],
      [19,.06],[10,.12],[6,.28],[5,.22,'white'],[2.5,.92,'white']
    ])
  ];
  const bright = trails.at(-1).paths.at(-1);
  let sparks = 0;
  function spark(tab) {
    const layer = svg('svg', {class:'wave-spark',preserveAspectRatio:'none','aria-hidden':true}, tab);
    // its halo in the tab's own colour, which a gradient takes from where it is defined
    const id = 'project-spark-' + (++sparks);
    stops(svg('radialGradient',{id},svg('defs',{},layer)), 'currentColor', [[0,.85],[.4,.35],[1,0]]);
    svg('use',{href:'#project-pulse'},layer);
    const head = svg('g',{visibility:'hidden'},layer);
    svg('circle',{r:halo,fill:'url(#'+id+')'},head);
    svg('circle',{r:2.4,fill:'url(#project-spark)'},head);
    return [layer, head];
  }
  const still = matchMedia('(prefers-reduced-motion: reduce)');
  const windows = new Map();
  let frame = 0, visible = true;
  function draw(ms) {
    frame = 0;
    if (!visible || document.hidden || !windows.size) return;
    const strip = row.getBoundingClientRect(), across = strip.width > 0;
    // The strip's own coordinates, so a scroll carries each crop with its tab. The desktop sidebar stacks the same
    // windows vertically, in the sidebar's coordinates.
    const origin = across ? strip.left - row.scrollLeft : nav.getBoundingClientRect().top - nav.scrollTop;
    const shown = [];
    let first = Infinity, end = -Infinity;
    for (const [tab, {pane, layer, head}] of windows) {
      const r = tab.getBoundingClientRect();
      if (!r.width || !r.height || r.bottom <= 0 || r.top >= innerHeight ||
          (across && (r.right <= strip.left || r.left >= strip.right))) {
        head.setAttribute('visibility','hidden');
        continue;
      }
      const x = (across ? r.left : r.top) - origin;
      // Lower the light by two CSS pixels within the 48-unit drawing.
      const crop = x.toFixed(1) + ' ' + (-2 * 48 / r.height) + ' ' + r.width + ' 48';
      if (pane.getAttribute('viewBox') !== crop) { pane.setAttribute('viewBox',crop); layer.setAttribute('viewBox',crop); }
      shown.push([x, r, head]);
      first = Math.min(first, x);
      end = Math.max(end, x + r.width);
    }
    if (!shown.length) return;
    const t = still.matches ? 0 : ms / 340;
    for (const {y,paths} of trails) {
      let x = Math.floor(first / 12) * 12 - 12, here = y(x,t), next = y(x+12,t);
      let d = 'M'+(x+6)+' '+((here+next)/2).toFixed(2);
      for (x += 12, here = next; x <= end+12; x += 12) {
        next = y(x+12,t);
        d += ' Q'+x+' '+here.toFixed(2)+' '+(x+6)+' '+((here+next)/2).toFixed(2);
        here = next;
      }
      for (const path of paths) path.setAttribute('d',d);
    }
    // The halo and tail breathe together across tab boundaries. The period divides the orb spacing.
    const intensity = (.65 + .35*Math.cos(2*Math.PI * ms*pace / (spacing/2))).toFixed(3);
    streak.setAttribute('opacity',intensity);
    streak.setAttribute('d', bright.getAttribute('d'));
    const lead = ms * pace % spacing;
    glow.setAttribute('x1', (lead - spacing).toFixed(1));
    glow.setAttribute('x2', lead.toFixed(1));
    pulse.setAttribute('visibility', still.matches ? 'hidden' : 'visible');
    if (!still.matches) electricity(ms,t,first,end);
    for (const [x, r, head] of shown) {
      // the one pulse in or nearest this window: pulses are further apart than any tab is wide
      const at = lead + Math.floor((x + r.width + halo - lead) / spacing) * spacing;
      if (still.matches || at < x - halo) { head.setAttribute('visibility','hidden'); continue; }
      head.setAttribute('transform','translate('+at.toFixed(1)+' '+edge(at,t).toFixed(2)+') scale(1 '+
        (48 / r.height).toFixed(3)+')');
      head.setAttribute('opacity',intensity);
      head.setAttribute('visibility','visible');
    }
    if (!still.matches) schedule();
  }
  function schedule() {
    if (!frame && !document.hidden && visible && windows.size) frame = requestAnimationFrame(draw);
  }
  function sync() {
    const tabs = new Set([...row.querySelectorAll('.pname > .sdot.working')].map(dot => dot.closest('.proj')));
    for (const [tab,{pane,layer}] of windows) if (!tabs.has(tab)) {
      pane.remove(); layer.remove(); tab.classList.remove('waving'); windows.delete(tab);
    }
    for (const tab of tabs) if (!windows.has(tab)) {
      const pane = svg('svg', {class:'wave-window',preserveAspectRatio:'none','aria-hidden':true}, tab);
      svg('use',{href:'#project-wave'},pane);
      // a lighter floor under the name, where the wave and the helpers' signs run
      tab.classList.add('waving');
      const [layer, head] = spark(tab);
      windows.set(tab,{pane, layer, head});
    }
    schedule();
  }
  const observer = new IntersectionObserver(([entry]) => { visible = entry.isIntersecting; schedule(); });
  observer.observe(nav);
  const abort = new AbortController(), options = {signal:abort.signal,passive:true};
  nav.addEventListener('colony-activity',sync,options);
  row.addEventListener('scroll',schedule,options);
  nav.addEventListener('scroll',schedule,options);
  window.addEventListener('resize',schedule,options);
  window.addEventListener('scroll',schedule,options);
  document.addEventListener('visibilitychange',schedule,options);
  document.addEventListener('colony-layout',schedule,options);
  still.addEventListener('change',schedule,options);
  document.addEventListener('colony-leave', () => {
    abort.abort(); observer.disconnect(); cancelAnimationFrame(frame);
  }, {once:true});
  sync();
})();
