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
  // Three currents share the full 48-unit height. Vary the balance of tint and white light.
  function trail(y, tint, light) {
    const strokes = [[16,tint*.22],[9,tint*.43],[6,tint],[5,light*.24,'white'],[2.6,light,'white']];
    return {y, paths:strokes.map(([width,opacity,stroke='currentColor']) =>
      svg('path',{'stroke-width':width,opacity,stroke},wave))};
  }
  const trails = [
    trail((x,t) => 24 + 20*Math.sin(x*.031+t*.76 + .32*Math.sin(t*.93+x*.055)), .44,.72),
    trail((x,t) => 24 + 21*Math.sin(x*.041-t*.88+2) + 2*Math.cos(x*.073+t*.52), .23,.98),
    trail((x,t) => 24 + (20 + 2*Math.sin(x*.024-t*.8))*Math.sin(x*.05-t)
      + 1.6*Math.sin(x*.09-t*1.4), .34,.86)
  ];
  const still = matchMedia('(prefers-reduced-motion: reduce)');
  const windows = new Map();
  let frame = 0, last = -Infinity, visible = true;
  function draw(ms) {
    frame = 0;
    if (!visible || document.hidden || !windows.size) return;
    if (ms - last < 32) { schedule(); return; }
    last = ms;
    const strip = row.getBoundingClientRect();
    const boxes = [...windows].map(([tab, pane]) => [pane,tab.getBoundingClientRect()]);
    let end = 0;
    for (const [pane,r] of boxes) {
      if (!r.width || r.bottom <= 0 || r.top >= innerHeight ||
          (strip.width && (r.right <= strip.left || r.left >= strip.right))) continue;
      // The desktop sidebar stacks the same windows vertically.
      const x = strip.width ? r.left : r.top + scrollY - nav.offsetTop;
      const crop = x + ' 0 ' + r.width + ' 48';
      if (pane.getAttribute('viewBox') !== crop) pane.setAttribute('viewBox',crop);
      end = Math.max(end, x + r.width);
    }
    if (!end) return;
    const t = still.matches ? 0 : ms / 175;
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
