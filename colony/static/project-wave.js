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
  const lines = [[0,26,.05],[0,17,.075],[0,10,.095],[0,5,.16],
    [-1,.7,.30],[-.62,.8,.4],[-.3,.7,.35],[0,1.8,.8],[.26,.9,.46],[.62,1,.39],[1,.75,.28]].map(([offset,width,opacity]) =>
      [offset,svg('path',{'stroke-width':width,opacity},wave)]);
  const glint = svg('path',{stroke:'white','stroke-width':.7,opacity:.72},wave);
  const sparks = svg('path',{'stroke-width':2.1,'stroke-linecap':'round',opacity:.86},wave);
  const still = matchMedia('(prefers-reduced-motion: reduce)');
  const windows = new Map();
  let frame = 0, last = -Infinity, visible = true;
  function draw(ms) {
    frame = 0;
    if (!visible || document.hidden || !windows.size) return;
    if (ms - last < 40) { schedule(); return; }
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
    const t = still.matches ? 0 : ms / 1100;
    // A luminous spine with filaments that cross it and fan out. All curves share the same clock.
    const y = (x,k) => 37 + 5.8*Math.sin(x*.023-t) + 3.1*Math.sin(x*.037+t*.71)
      + k*(7*Math.cos(x*.021+t*.78) + 3*Math.sin(x*.044-t*.57));
    const paths = new Map();
    for (const [k,line] of lines) {
      if (!paths.has(k)) {
        let d = 'M-12 '+y(-12,k).toFixed(2);
        for (let x=0; x<=end+12; x+=12) {
          const next = y(x+12,k), here = y(x,k);
          d += ' Q'+x+' '+here.toFixed(2)+' '+(x+6)+' '+((here+next)/2).toFixed(2);
        }
        paths.set(k,d);
      }
      line.setAttribute('d',paths.get(k));
    }
    glint.setAttribute('d',paths.get(0));
    let flecks = '';
    for (let x=(t*58)%103; x<end; x+=103)
      flecks += 'M'+x.toFixed(2)+' '+y(x,0).toFixed(2)+'h.5';
    sparks.setAttribute('d',flecks);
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
