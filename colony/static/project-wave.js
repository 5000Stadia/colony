// One drawing in page coordinates. Each working project shows its own tinted crop of it.
(() => {
  const nav = document.querySelector('nav'), row = nav?.querySelector('.navrow');
  if (!row) return;
  const svg = (tag, attrs, parent) => {
    const node = document.createElementNS('http://www.w3.org/2000/svg', tag);
    for (const [k,v] of Object.entries(attrs)) node.setAttribute(k, v);
    parent.append(node);
    return node;
  };
  const source = svg('svg', {width:0,height:0,'aria-hidden':true,style:'position:absolute;pointer-events:none'}, nav);
  const wave = svg('g', {id:'project-wave',fill:'none',stroke:'currentColor'}, svg('defs',{},source));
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
  const trails = [
    ...[.2,.4,.6,.8].map(f => trail((x,t) => (1-f)*edge(x,t) + f*crest(x,t), [[.85,.16]])),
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
  const still = matchMedia('(prefers-reduced-motion: reduce)');
  const windows = new Map();
  let frame = 0, visible = true;
  function draw(ms) {
    frame = 0;
    if (!visible || document.hidden || !windows.size) return;
    const strip = row.getBoundingClientRect();
    const boxes = [...windows].map(([tab, pane]) => [pane,tab.getBoundingClientRect()]);
    let end = 0;
    for (const [pane,r] of boxes) {
      if (!r.width || !r.height || r.bottom <= 0 || r.top >= innerHeight ||
          (strip.width && (r.right <= strip.left || r.left >= strip.right))) continue;
      // The desktop sidebar stacks the same windows vertically.
      const x = strip.width ? r.left : r.top + scrollY - nav.offsetTop;
      // Lower the light by two CSS pixels within the 48-unit drawing.
      const crop = x + ' ' + (-2 * 48 / r.height) + ' ' + r.width + ' 48';
      if (pane.getAttribute('viewBox') !== crop) pane.setAttribute('viewBox',crop);
      end = Math.max(end, x + r.width);
    }
    if (!end) return;
    const t = still.matches ? 0 : ms / 340;
    for (const {y,paths} of trails) {
      let d = 'M-12 '+y(-12,t).toFixed(2), here = y(0,t);
      for (let x=0; x<=end+12; x+=12) {
        const next = y(x+12,t);
        d += ' Q'+x+' '+here.toFixed(2)+' '+(x+6)+' '+((here+next)/2).toFixed(2);
        here = next;
      }
      for (const path of paths) path.setAttribute('d',d);
    }
    if (!still.matches) schedule();
  }
  function schedule() {
    if (!frame && !document.hidden && visible && windows.size) frame = requestAnimationFrame(draw);
  }
  function sync() {
    const tabs = new Set([...row.querySelectorAll('.pname > .sdot.working')].map(dot => dot.closest('.proj')));
    for (const [tab,pane] of windows) if (!tabs.has(tab)) { pane.remove(); windows.delete(tab); }
    for (const tab of tabs) if (!windows.has(tab)) {
      const pane = svg('svg', {class:'wave-window',preserveAspectRatio:'none','aria-hidden':true}, tab);
      svg('use',{href:'#project-wave'},pane);
      windows.set(tab,pane);
    }
    schedule();
  }
  const observer = new IntersectionObserver(([entry]) => { visible = entry.isIntersecting; schedule(); });
  observer.observe(nav);
  const abort = new AbortController(), options = {signal:abort.signal,passive:true};
  nav.addEventListener('colony-activity',sync,options);
  row.addEventListener('scroll',schedule,options);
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
