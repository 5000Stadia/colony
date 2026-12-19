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
  const source = svg('svg', {width:0,height:0,'aria-hidden':true,style:'position:absolute;pointer-events:none'}, nav);
  const defs = svg('defs',{},source);
  const wave = svg('g', {id:'project-wave',fill:'none',stroke:'currentColor'}, defs);
  // Vary the transparency along each white ribbon. Pick its rhythm once so the
  // shading flows across tabs and never flickers as the drawing is updated.
  const ripples = [];
  function ribbon() {
    const id = 'wave-ripple-' + ripples.length, span = 320 + Math.random()*100;
    const gradient = svg('linearGradient', {id,gradientUnits:'userSpaceOnUse',spreadMethod:'repeat',
      x1:0,y1:0,x2:span,y2:0}, defs);
    const phase = Math.random()*2*Math.PI;
    // Whole cycles meet smoothly at the seam. The tinted strokes underneath stay continuous.
    for (let i = 0; i <= 48; i++) {
      const offset = i/48, a = offset*2*Math.PI;
      const light = .63 + .23*Math.cos(3*a) + .17*Math.sin(2*a+phase) + .09*Math.cos(5*a-phase);
      svg('stop',{offset,'stop-color':'white','stop-opacity':Math.min(1,light).toFixed(3)},gradient);
    }
    ripples.push({gradient,span,start:Math.random()*span,speed:20 + Math.random()*18});
    return 'url(#'+id+')';
  }
  function trail(y, strokes) {
    return {y, paths:strokes.map(([width,opacity,stroke='currentColor',offset]) => {
      if (stroke === 'white') stroke = ribbon();
      const path = svg('path',{'stroke-width':width,opacity,stroke},wave);
      if (offset) path.setAttribute('transform','translate(0 '+offset+')');
      return path;
    })};
  }
  // Fan fine strands out from the low, bright edge, following its rhythm.
  const edge = (x,t) => 36 + (4.8 + 2.2*Math.sin(x*.021-t*.65))*Math.sin(x*.055-t)
    + 1.35*Math.sin(x*.086-t*1.25);
  const crest = (x,t) => 29 + 6.4*Math.sin(x*.036+t*.54) + 2.4*Math.sin(x*.071-t*.31);
  const strand = f => (x,t) => (1-f)*edge(x,t) + f*crest(x,t);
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
    let first = Infinity, end = -Infinity;
    for (const [tab, pane] of windows) {
      const r = tab.getBoundingClientRect();
      if (!r.width || !r.height || r.bottom <= 0 || r.top >= innerHeight ||
          (across && (r.right <= strip.left || r.left >= strip.right))) continue;
      const x = (across ? r.left : r.top) - origin;
      // Lower the light by two CSS pixels within the 48-unit drawing.
      const crop = x.toFixed(1) + ' ' + (-2 * 48 / r.height) + ' ' + r.width + ' 48';
      if (pane.getAttribute('viewBox') !== crop) pane.setAttribute('viewBox',crop);
      first = Math.min(first, x);
      end = Math.max(end, x + r.width);
    }
    if (first === Infinity) return;
    if (still.matches) ms = 0;
    const t = ms / 340;
    for (const {gradient,span,start,speed} of ripples) {
      const shift = (start + ms*speed/1000) % span;
      gradient.setAttribute('gradientTransform','translate('+shift.toFixed(2)+' 0)');
    }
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
    if (!still.matches) schedule();
  }
  function schedule() {
    if (!frame && !document.hidden && visible && windows.size) frame = requestAnimationFrame(draw);
  }
  function sync() {
    const tabs = new Set([...row.querySelectorAll('.pname > .sdot.working')].map(dot => dot.closest('.proj')));
    for (const [tab, pane] of windows) if (!tabs.has(tab)) {
      pane.remove(); tab.classList.remove('waving'); windows.delete(tab);
    }
    for (const tab of tabs) if (!windows.has(tab)) {
      const pane = svg('svg', {class:'wave-window',preserveAspectRatio:'none','aria-hidden':true}, tab);
      svg('use',{href:'#project-wave'},pane);
      // The wave band fills roughly the lower 24 units of the 48-unit view. Repeat it
      // half a band lower in the same crop, so its bright edge rolls off the tab.
      svg('use',{href:'#project-wave',y:12},pane);
      tab.classList.add('waving');
      windows.set(tab,pane);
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
