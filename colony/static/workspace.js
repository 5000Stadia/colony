// Runs with the persistent player. The navigation itself belongs to each new page.
window.boardWorkspace = (() => {
  const enabled = () => document.documentElement.classList.contains('workspace');
  const get = key => { try { return localStorage.getItem(key); } catch { return null; } };
  const drafts = new Map(), positions = new Map();
  const views = {overview:'Overview', roadmap:'Roadmap', workspace:'Workspace', library:'Workspace', showcase:'Workspace',
    archive:'Workspace', console:'Console', chat:'Chat', connections:'Connections'};
  const icons = {
    workspace:'M7 5h10a2 2 0 0 1 2 2v12a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V7a2 2 0 0 1 2-2z M9 3h6v4H9z M9 12h6m-6 4h4',
    inbox:'M3 14l3-10h12l3 10v6H3z M3 14h5l2 3h4l2-3h5',
    apps:'M4 4h2v2H4z M11 4h2v2h-2z M18 4h2v2h-2z M4 11h2v2H4z M11 11h2v2h-2z M18 11h2v2h-2z M4 18h2v2H4z M11 18h2v2h-2z M18 18h2v2h-2z',
    grid:'M3 3h7v7H3z M14 3h7v7h-7z M3 14h7v7H3z M14 14h7v7h-7z',
    settings:'M3 5h4m4 0h10M3 12h10m4 0h4M3 19h4m4 0h10M7 3h4v4H7z M13 10h4v4h-4z M7 17h4v4H7z',
    player:'M3 17v-5a9 9 0 0 1 18 0v5M3 12h5v8H5a2 2 0 0 1-2-2z M21 12h-5v8h3a2 2 0 0 0 2-2z',
    chat:'M3 3h18v14H9l-6 4z M7 8h10M7 12h6',
    roadmap:'M5 4v16M5 14c12 0 12-5 12-10',
    more:'M4 12h.5m7.25 0h.5m7.25 0h.5',
    usage:'M3 3v18h18M7 15l4-6 4 3 6-8'
  };
  const icon = name => '<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="' +
    (name === 'more' ? 4 : 1.8) + '" aria-hidden="true"><path d="' + icons[name] + '"/>' +
    (name === 'roadmap' ? '<g fill="currentColor" stroke="none">' +
      '<rect x="2" y="1" width="6" height="6" rx="1"/><rect x="2" y="17" width="6" height="6" rx="1"/>' +
      '<rect x="14" y="1" width="6" height="6" rx="1"/></g>' : '') + '</svg>';
  const el = (tag, cls, text) => {
    const node = document.createElement(tag);
    node.className = cls;
    if (text) node.textContent = text;
    if (tag === 'button') node.type = 'button';
    return node;
  };
  // Keep files and reply details in memory only. Never transfer a draft to a different project slot.
  let currentDraft = null;
  const hasDraft = () => drafts.size > 0 || !!currentDraft?.();
  function chat(read, restore) {
    const labels = [...document.querySelectorAll('nav .proj[data-p] .project-label')];
    const path = label => label.dataset.projectPath;
    const slot = label => label.closest('.proj').dataset.p;
    const current = labels.find(label => label.closest('.proj').matches('.on'));
    if (!current) return;
    const key = path(current), saved = drafts.get(key);
    // Project indices can change while the draft is away. Resolve explicit recipients by folder.
    const identify = p => {
      if (!p || p.nest) return p;
      const label = labels.find(l => slot(l) === String(p.key));
      return {...p, path:label && path(label)};
    };
    if (saved) {
      const resolve = p => {
        if (!p || p.nest) return p;
        const label = labels.find(l => path(l) === p.path);
        return label ? {...p, key:slot(label), name:label.textContent} : null;
      };
      const to = resolve(saved.to), cc = saved.cc.map(resolve);
      if ((saved.to && !to) || cc.includes(null)) {
        saved.to = {key:'', name:'Choose recipients again'};
        saved.cc = [];
      } else { saved.to = to; saved.cc = cc; }
      restore(saved); drafts.delete(key);
    }
    let keep = enabled() || !!saved;
    document.addEventListener('colony-layout', () => { keep ||= enabled(); });
    currentDraft = () => {
      if (!keep) return false;
      const d = read();
      return !!(d.text || d.files.length || d.replyTo);
    };
    document.addEventListener('colony-leave', () => {
      currentDraft = null;
      if (!keep) return;
      const d = read();
      if (d.text || d.files.length || d.replyTo)
        drafts.set(key, {...d, to:identify(d.to), cc:(d.cc || []).map(identify)});
    }, {once:true});
  }
  function remember(tabs, key) {
    const main = tabs.closest('main'), chat = tabs.dataset.view === 'chat';
    const sections = () => [...main.querySelectorAll('details[id], details[data-k]')];
    const id = d => d.id || d.dataset.k;
    const saved = positions.get(key);
    if (saved && !location.hash && !window.colonyAutomatic) {
      for (const d of sections()) if (saved.folds.has(id(d))) d.open = saved.folds.get(id(d));
      const resume = () => {
        if (main.isConnected && !saved.end) window.scrollTo(0, saved.y);
      };
      if (chat) main.addEventListener('colony-chat-ready', resume, {once:true});
      else requestAnimationFrame(resume);
    }
    const auto = window.colonyAutomatic;
    document.addEventListener('colony-leave', () => {
      if (auto || !enabled()) return;
      positions.set(key, {y:scrollY, end:chat && scrollY + innerHeight >= document.body.scrollHeight - 80,
        folds:new Map(sections().map(d => [id(d), d.open]))});
    }, {once:true});
  }
  // Local artwork only. A personal label does not change the icon.
  // Never request a favicon from a sleeping app or embed a project's markup on the board.
  const symbols = [
    '<path d="M5 26C3 9 14 7 27 5c0 15-6 24-22 21Z"/><path d="m5 27 14-14m-6 6v-6m2 4h6"/>',
    '<path d="m4 22 9-16 6 10 3-5 7 13H3z"/><path d="m9 14 4 2 3-4"/><circle cx="24" cy="6" r="2"/>',
    '<path d="M4 9 16 3l12 6-12 6z M4 16l12 6 12-6M4 23l12 6 12-6"/>',
    '<circle cx="16" cy="16" r="11"/><path d="m21 10-3 8-8 4 4-9z"/>',
    '<path d="m5 9 10 3 11-4v17l-11 3-10-3zM15 12v16M9 4l11 3"/>',
    '<path d="M4 17h4l4-11 6 21 4-14 3 4h4"/><path opacity=".6" d="M4 23h4m15 0h5"/>',
    '<rect x="4" y="4" width="10" height="10" rx="3"/><rect x="18" y="18" width="10" height="10" rx="3"/><path d="M20 9h3v4m-10 10H9v-4"/>',
    '<circle cx="16" cy="16" r="4"/><ellipse cx="16" cy="16" rx="14" ry="6" transform="rotate(-40 16 16)"/><path d="M9 10a9 9 0 0 1 10-3m4 15a9 9 0 0 1-10 3"/>',
    '<path d="M5 10h22l-2 17H7zM11 14V9a5 5 0 1 1 10 0v5"/>',
    '<path d="M6 25V14m7 11V7m7 18V12m7 13V4" stroke-width="4"/>',
    '<path d="M5 9c6 2 15-8 22-2v16c-7-6-16 4-22 2z"/><circle cx="16" cy="16" r="4"/>',
    '<path d="M5 22V10l11-6 11 6v12l-11 6zM5 10l11 6 11-6M16 16v12"/>'
  ];
  const kinds = [/garden|plant|landscap/,/trail|hike|mountain/,/stack|layer/,/atlas|map|travel/,/book|library|notes/,
    /health|pulse/,/flow|workflow/,/space|orbit/,/shop|store/,/stats|analyt|dashboard/,/cash|finance|money/,/stock|inventor/];
  function decorateApps(list) {
    const used = new Set();
    // Adding a review should never change the familiar icons of running apps.
    for (const a of [...list.querySelectorAll('.app[data-port]'), ...list.querySelectorAll('.fixedapp')]) {
      const id = a.dataset.port ? new URL(a.href).searchParams.get('n') + ':' + a.dataset.port : a.href;
      const hash = [...id].reduce((n,c) => (31*n+c.codePointAt(0))>>>0,0);
      let i = kinds.findIndex(re => re.test(a.dataset.own.toLowerCase()));
      if (i < 0) i = hash % symbols.length;
      while (used.size < symbols.length && used.has(i)) i = (i+1) % symbols.length;
      used.add(i);
      const face = a.querySelector('.appicon');
      const letter = el('span','app-letter',face.textContent);
      face.replaceChildren(letter);
      face.insertAdjacentHTML('beforeend','<svg viewBox="0 0 32 32" fill="none" stroke="currentColor" stroke-width="2.3" stroke-linecap="round" stroke-linejoin="round">' + symbols[i] + '</svg>');
      face.style.setProperty('--angle', (110 + hash % 80) + 'deg');
    }
  }
  function mount(reorder) {
    const nav = document.querySelector('nav'), menu = document.querySelector('.bandpop');
    if (!nav || !menu) return;
    const tabs = document.querySelector('.tabs[data-view]'), current = document.body.dataset.project;
    const list = nav.querySelector('.bandlist'), row = nav.querySelector('.navrow');
    const projects = new Map([...row.querySelectorAll('.proj[data-p]')].map(a => [new URL(a.href).searchParams.get('n'), a]));
    const projectOf = link => new URL(link.href).searchParams.get('n');
    const lastView = name => {
      if (name === current && tabs) return tabs.dataset.view;
      const url = get('page:' + name);
      const view = url && new URLSearchParams(url.split('?')[1]).get('view');
      return Object.hasOwn(views, view) ? view : 'overview';
    };
    let built = false;
    function build() {
      built = true;
      const grid = el('button', 'ws-grid');
      const count = el('span', 'ws-count');
      grid.innerHTML = icon('grid'); grid.append(count);
      grid.addEventListener('click', () => list.click());
      list.append(el('span', 'ws-name', 'Colony ⌄'));
      const chart = el('a', 'ws-usage');
      chart.href = '/usage'; chart.innerHTML = icon('usage') + '<span>Usage</span>'; chart.title = 'Usage';
      chart.setAttribute('aria-label','Usage'); nav.querySelector('.navfoot').append(chart);
      let pair = [], last;
      try { ({pair, last} = JSON.parse(get('workspace-projects'))); } catch {}
      pair = Array.isArray(pair) ? pair.filter(n => projects.has(n)).slice(0,2) : [];
      if (tabs && projects.has(current) && !window.colonyAutomatic) {
        if (!pair.includes(current)) {
          if (pair.length < 2) pair.push(current);
          else pair[pair[0] === last ? 1 : 0] = current;
        }
        try { localStorage.setItem('workspace-projects', JSON.stringify({pair, last:current})); } catch {}
      }
      if (tabs) {
        for (const name of pair) {
          const chip = projects.get(name);
          chip.classList.add('ws-slot');
          chip.append(el('span', 'ws-view', views[lastView(name)] || 'Overview'));
        }
        nav.append(grid);
        remember(tabs, JSON.stringify([current, tabs.dataset.view]));
      }
      // One copy per project. Keep the two manual shortcuts first among quiet projects.
      const mobile = matchMedia('(max-width:700px)');
      const initial = [...projects.values()].map(a => ['p', a.dataset.p]);
      let boundary, first;
      row.arrangeProjects = chips => {
        if (!enabled() || !mobile.matches) {
          boundary?.classList.remove('ws-boundary');
          boundary = first = null;
          return;
        }
        const active = chips.filter(a => a.querySelector('.sdot.working'));
        const quiet = chips.filter(a => !active.includes(a));
        active.sort((a,b) => b.dataset.stirred.localeCompare(a.dataset.stirred));
        quiet.sort((a,b) => Number(b.classList.contains('ws-slot')) - Number(a.classList.contains('ws-slot')));
        chips.splice(0, chips.length, ...active, ...quiet);
        const next = active.length ? quiet[0] : null;
        if (boundary !== next) {
          boundary?.classList.remove('ws-boundary');
          boundary = next;
          boundary?.classList.add('ws-boundary');
        }
        const latest = active[0] && active[0].dataset.p + ':' + active[0].dataset.stirred;
        if (latest && latest !== first) row.scrollLeft = 0;
        first = latest;
      };
      const arrange = () => {
        delete row.dataset.touched;
        reorder(row.navOrder || initial);
      };
      mobile.addEventListener('change', arrange);
      document.addEventListener('colony-leave', () => mobile.removeEventListener('change', arrange), {once:true});
      row.arrangeLayout = arrange;
      function activity() {
        const active = row.querySelectorAll('.proj .sdot.working').length;
        count.textContent = active ? active + ' active' : 'All';
        grid.setAttribute('aria-label', 'All projects, ' + active + ' active');
      }
      activity(); nav.addEventListener('colony-activity', activity);
      const heading = el('div', 'ws-heading', 'Switch projects'), close = el('button', '', 'Close');
      close.addEventListener('click', () => { list.click(); list.focus({preventScroll:true}); });
      const add = el('a', 'ws-add', '+ Add project'); add.href = '/add';
      heading.append(add, close); menu.prepend(heading);
      const filter = el('input', 'ws-search'); filter.type = 'search'; filter.placeholder = 'Find a project';
      filter.setAttribute('aria-label',filter.placeholder);
      menu.querySelector('.bandsort').before(filter);
      const rows = [...menu.querySelectorAll('.bandrow')];
      for (const link of rows) {
        const name = projectOf(link), source = projects.get(name);
        link.querySelector('.prowline').append(el('small','ws-view',views[lastView(name)] || 'Overview'));
        const dots = link.querySelector('.hdots');
        if (source && dots) dots.replaceChildren(...[...source.querySelector('.hdots').children].map(n => n.cloneNode(true)));
      }
      const empty = el('p','ws-empty','No matching projects'); empty.hidden = true;
      menu.querySelector('.bandrows').after(empty);
      filter.addEventListener('input', () => {
        const q = filter.value.toLowerCase().trim();
        rows.forEach(a => a.classList.toggle('ws-miss', ![a.dataset.name, a.dataset.nest, projectOf(a)].join(' ').toLowerCase().includes(q)));
        menu.classList.toggle('ws-filtered', !!q);
        empty.hidden = rows.some(a => !a.classList.contains('ws-miss'));
      });
      const more = menu.querySelector('.bandlinks');
      for (const [title, url] of [['Inbox','/inbox'],['Apps',''],['Settings','/settings']]) {
        const a = el(url ? 'a':'button','ws-extra',title);
        if (url) a.href = url;
        else a.addEventListener('click', () => { list.click(); document.querySelector('[data-go=apps]').click(); });
        more.append(a);
      }
      const fan = document.querySelector('.thumbfan');
      if (tabs && fan) {
        const title = el('div','ws-heading','More'), done = el('button','','Close');
        done.addEventListener('click', () => document.querySelector('.thumbbtn').click());
        title.append(done); fan.prepend(title);
        const settings = document.querySelector('.titlerow > details.psettings:last-child');
        if (settings || projects.has(current)) {
          const b = el('button','thumbgo ws-extra');
          b.dataset.go = 'settings';
          b.innerHTML = '<span class="thumbdot">' + icon('settings') + '</span><span class="thumbsay">Project settings</span>';
          b.addEventListener('click', () => {
            done.click();
            if (!settings) return colonyNav.go(projects.get(current).href + '&view=overview&settings=project');
            settings.open = true;
            settings.querySelector('summary').focus({preventScroll:true});
            window.scrollTo(0,0);
          });
          fan.append(b);
        }
      }
      const dock = el('div','ws-dock'); dock.setAttribute('role','navigation');
      dock.setAttribute('aria-label',tabs ? 'Project views' : 'Board views');
      function item(name, title, target, on) {
        const link = el(typeof target === 'string' ? 'a':'button', 'ws-' + name);
        link.innerHTML = icon(name); link.append(title);
        if (on) link.setAttribute('aria-current','page');
        if (typeof target === 'string') link.href = target;
        else link.addEventListener('click', target);
        dock.append(link);
        return link;
      }
      if (tabs) {
        for (const [name,key] of [['workspace','workspace'],['chat','chat'],['roadmap','roadmap']]) {
          const link = tabs.querySelector('[data-view=' + key + ']');
          if (!link) continue;
          const button = item(name, views[key], link.href, link.matches('.on'));
          const marks = () => {
            button.querySelector('.tabmark')?.remove();
            // More opens only what has no seat here, so Chat's own mark, whatever its shape, shows on its seat
            const mark = link.querySelector('.tabmark') || (link.matches('.new, [data-marked]') || [...link.children].some(
              (x) => !x.hidden && !x.classList.contains('tablabel'))) && Object.assign(document.createElement('span'), {className:'tabmark'});
            if (mark) button.append(mark.cloneNode(true));
          };
          marks(); tabs.addEventListener('colony-view-marks', marks);
        }
        item('more','More', () => document.querySelector('.thumbbtn').click(), !['Workspace','Chat','Roadmap'].includes(views[tabs.dataset.view]));
      } else {
        item('grid','Overview','/', location.pathname === '/');
        item('inbox','Inbox','/inbox', location.pathname === '/inbox');
        item('apps','Apps', () => document.querySelector('[data-go=apps]').click());
        item('settings','Settings','/settings', location.pathname === '/settings');
      }
      if (!window.colonyNoVoice) {
        const player = item('player','Player', () => document.querySelector('.cppill').click());
        const info = el('small', 'ws-unheard'); player.append(info);
        const pill = document.querySelector('.cppill');
        const update = () => { info.textContent = pill.classList.contains('autopaused') ? 'Ⅱ' : pill.querySelector('.cpcount').textContent; };
        const obs = new MutationObserver(update);
        obs.observe(pill, {attributes:true,childList:true,subtree:true}); update();
        document.addEventListener('colony-leave', () => obs.disconnect(), {once:true});
      }
      document.body.append(dock);
      const resize = new ResizeObserver(() => document.documentElement.style.setProperty('--navh',
        (getComputedStyle(nav).position === 'sticky' ? nav.offsetHeight : 0) + 'px'));
      resize.observe(nav);
      document.addEventListener('colony-leave', () => resize.disconnect(), {once:true});
      // Use the same in-place navigation as playback, including its cleanup, history and version check.
      document.addEventListener('click', ev => {
        if (!enabled() || ev.defaultPrevented || ev.button || ev.ctrlKey || ev.altKey || ev.metaKey || ev.shiftKey) return;
        const a = ev.target.closest('nav a, .bandpop a, .ws-dock a, .tabs a, .project-open, .wsswitch a');
        if (!a || a.target || a.origin !== location.origin) return;
        ev.preventDefault();
        const dest = new URL(a.href), name = dest.searchParams.get('n');
        if (name && dest.pathname === '/' && !dest.searchParams.has('view') && projects.has(name)) {
          const view = lastView(name);
          dest.searchParams.set('view', view);
          if (view === 'library') {
            const page = new URLSearchParams((get('page:' + name) || '').split('?')[1]);
            for (const k of ['lib','all']) if (page.has(k)) dest.searchParams.set(k,page.get(k));
          }
        }
        window.colonyNav.go(dest.href);
      });
    }
    document.addEventListener('colony-layout', () => {
      if (enabled() && !built) build();
      if (built) {
        row.arrangeLayout();
        const filter = menu.querySelector('.ws-search');
        filter.value = ''; filter.dispatchEvent(new Event('input'));
      }
    });
  }
  return {mount, chat, hasDraft, decorateApps};
})();
