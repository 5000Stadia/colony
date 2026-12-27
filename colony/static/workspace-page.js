// The Workspace's page (colony/workspace_page.py): a row opens in place, each act goes by itself and the Clipboard side is
// put back as the board made it, with what was open and what was typed kept. A search filters as typed. On a computer a
// file opens beside the list.
window.colonyWorkspace = (space, url, keepCurrent) => {
  if (!space) return;
  const side = space.querySelector('#clipside'), list = space.querySelector('.wslist'), name = space.dataset.name;
  const find = space.querySelector('.wsfind');

  // ---- a link that ends in an item's id opens it, and what it is folded in
  const reveal = () => {
    let at; try { at = decodeURIComponent(location.hash.slice(1)); } catch (e) { return; }
    const el = at && document.getElementById(at); if (!el || !space.contains(el)) return;
    for (let n = el; n && n !== space; n = n.parentElement) if (n.tagName === 'DETAILS') n.open = true;
    requestAnimationFrame(() => el.scrollIntoView({block: 'start'}));
  };
  window.addEventListener('hashchange', reveal);
  document.addEventListener('colony-leave', () => window.removeEventListener('hashchange', reveal), {once: true});

  // ---- the search: rows by what they say, a heading with nothing left under it put away
  if (find) {
    const filter = () => {
      const words = find.value.toLowerCase().split(/\s+/).filter(Boolean), on = words.length > 0;
      space.classList.toggle('finding', on);
      let any = false;
      for (const x of list.querySelectorAll('[data-find]')) {
        const hit = words.every((w) => x.dataset.find.includes(w));
        x.classList.toggle('wsmiss', on && !hit);
        any = any || hit;
      }
      for (const g of list.querySelectorAll('[data-group]')) {
        const hit = !!g.querySelector('[data-find]:not(.wsmiss)');
        if (g.classList.contains('wsfound')) g.hidden = !on || !hit; else g.classList.toggle('wsmiss', on && !hit);
      }
      list.querySelector('.wsnone').hidden = !on || any;
    };
    find.addEventListener('input', filter);
    if (find.value) filter();
  }

  // ---- beside the list, on a computer
  const pane = space.querySelector('.wspane'), wide = matchMedia('(min-width:1100px)');
  if (pane) {
    const frame = pane.querySelector('iframe');
    // the list gives way to the file, or takes its width back; the row tapped stays where it was
    const beside = (on, at) => { const y = at?.getBoundingClientRect().top; space.classList.toggle('beside', on);
      if (at) scrollBy(0, at.getBoundingClientRect().top - y); };
    const light = (a) => { list.querySelectorAll('.wsnow').forEach((x) => x.classList.remove('wsnow'));
      if (a) (a.closest('.pin') || a).classList.add('wsnow'); };
    list.addEventListener('click', (ev) => {
      const a = ev.target.closest('a[href^="/open?"]');
      if (!a || !wide.matches || ev.defaultPrevented || ev.button || ev.metaKey || ev.ctrlKey || ev.shiftKey || ev.altKey || a.hasAttribute('download')) return;
      const u = new URL(a.href), file = u.searchParams.get('f');
      // a file the browser has no page for would only download: it goes as it always did
      if (!file || (a.target && !/\.html?$/i.test(file))) return;
      ev.preventDefault();
      u.searchParams.set('side', '1');
      frame.contentWindow.location.replace(u.href);              // no step of its own in the way back
      pane.querySelector('.wspanehead b').textContent = file.split('/').pop();
      pane.querySelector('.wswhole').href = a.href;
      beside(true, a); light(a);
      a.closest('.pin')?.querySelector('.newseal')?.remove();
    });
    pane.querySelector('.wsshut').addEventListener('click', () => { beside(false, list.querySelector('.wsnow')); light(); frame.contentWindow.location.replace('about:blank'); });
  }
  if (!side) return reveal();

  // ---- the Clipboard: what is typed is kept on this device until it is sent or cancelled
  const store = (k, v) => { try { v == null ? localStorage.removeItem(k) : localStorage.setItem(k, v); } catch (e) {} };
  const stored = (k) => { try { return localStorage.getItem(k); } catch (e) { return null; } };
  const slot = (f, x) => ['clip', space.dataset.project, f.elements.id ? f.elements.id.value : 'new', f.elements.what.value, x.name].join(':');
  const boxes = (f) => [...f.elements].filter((x) => x.matches('textarea, input:not([type=hidden])'));
  const panels = new Set();                              // the panels open in a row: 'C3:edit'
  const add = space.querySelector('.clipadd');
  let sending = false, news = null;

  const panel = (row, what, on) => {
    const p = row.querySelector('[data-panel="' + what + '"]'), b = row.querySelector('[data-open="' + what + '"]');
    if (!p) return;
    p.hidden = !on; b?.setAttribute('aria-expanded', String(on));
    if (what === 'direction') b.hidden = on;
    on ? panels.add(row.id + ':' + what) : panels.delete(row.id + ':' + what);
    return p;
  };
  const adding = (on) => { add.hidden = !on; space.querySelector('.wsadd').setAttribute('aria-expanded', String(on)); };
  const fit = (t) => { if (t.tagName !== 'TEXTAREA' || !t.offsetParent) return; t.style.height = 'auto'; t.style.height = Math.min(t.scrollHeight + 2, innerHeight * .5) + 'px'; };
  const refill = (root) => {
    for (const f of root.querySelectorAll('.clipform')) for (const x of boxes(f)) {
      const was = stored(slot(f, x)); if (was == null) continue;
      if (x.type === 'checkbox') x.checked = was === '1'; else x.value = was;
      const p = x.closest('[data-panel]'); if (p) panels.add(x.closest('.clip').id + ':' + p.dataset.panel);
    }
    for (const key of [...panels]) { const [id, what] = key.split(':'), row = document.getElementById(id); if (row) panel(row, what, true); else panels.delete(key); }
    say();
  };
  // what was just done, said where it was done; one that can be taken back at a tap says so
  function say() {
    side.querySelectorAll('.clipnews').forEach((x) => x.replaceChildren());
    if (!news || Date.now() > news.until) return;
    const row = document.getElementById(news.id), at = (row && row.open && !row.closest('.clipfold:not([open])') && row.querySelector('.clipnews')) || side.querySelector('.clipnews.top');
    if (!at) return;
    at.append(news.text);
    if (news.undo) { const b = document.createElement('button'); b.type = 'button'; b.className = 'quiet'; b.textContent = 'Undo'; b.dataset.act = news.undo; b.dataset.id = news.id; at.append(' ', b); }
  }
  const draw = (html) => {
    const open = new Set([...side.querySelectorAll('details[open]')].map((d) => d.dataset.k)), y = scrollY;
    side.innerHTML = html;
    side.querySelectorAll('details').forEach((d) => { if (open.has(d.dataset.k)) d.open = true; });
    refill(side); scrollTo(0, y);
    side.dispatchEvent(new Event('colony-swapped'));
  };
  const did = {hide: ['Hidden. ' + name + ' still keeps it.', 'show'], show: ['Back in your list.', 'hide'], later: ['Now among the ideas.', 'open'],
    open: ['In progress now, no longer an idea.', 'later'], archive: ['Archived.', 'back'], back: ['Back on the clipboard.', '']};
  async function send(fields) {
    if (sending) return null;
    sending = true; space.querySelectorAll('.wslist button').forEach((b) => { b.disabled = true; });
    let r = null, text = '';
    try { r = await fetch('/clip', {method: 'POST', body: new URLSearchParams(fields)}); text = await r.text(); } catch (e) { r = null; }
    sending = false; space.querySelectorAll('.wslist button').forEach((b) => { b.disabled = false; });
    if (!space.isConnected) return null;
    if (!r || !r.ok) return {why: r && r.status === 409 && text.length < 300 ? text : ''};
    const [words, undo] = did[fields.what] || [];
    const told = fields.now ? 'Sent to ' + name + ' now.' : 'Saved. ' + name + ' sees it on its next turn.';
    news = {id: fields.id || '', text: words ? words + (fields.what === 'archive' && fields.now ? ' ' + told : '') : told, undo, until: Date.now() + 30000};
    return {html: text};
  }
  list.addEventListener('submit', async (ev) => {
    const f = ev.target; if (!f.matches('.clipform')) return;
    ev.preventDefault();
    const by = ev.submitter, fault = f.querySelector('.clipfault'), text = f.elements.text;
    const fields = Object.fromEntries(new FormData(f));
    if (by && by.name === 'now') fields.now = '1';
    if (fields.what === 'answer') {
      fields.now = '1';
      if (by && by.name === 'option') fields.text = [by.value, (fields.text || '').trim()].filter(Boolean).join('\n');
    }
    if (['comment', 'answer'].includes(fields.what) && !fields.text.trim()) return text.focus();
    fault.hidden = true;
    const got = await send(fields);
    if (!got) return;
    if (got.html == null) {
      fault.textContent = got.why ? got.why + ' Your words are still here.' : 'That didn’t save. Your words are still here; try again.';
      fault.hidden = false; return;
    }
    boxes(f).forEach((x) => store(slot(f, x)));
    if (f === add) { f.reset(); adding(false); } else { const p = f.closest('[data-panel]'); if (p) panels.delete(fields.id + ':' + p.dataset.panel); }
    draw(got.html);
  });
  list.addEventListener('click', async (ev) => {
    const b = ev.target.closest('button'); if (!b) return;
    const row = b.closest('.clip');
    if (b.hasAttribute('data-add')) { adding(add.hidden); if (!add.hidden) { add.elements.title.focus(); add.scrollIntoView({block: 'nearest'}); } return; }
    if (b.hasAttribute('data-cancel')) {
      const f = b.form; boxes(f).forEach((x) => store(slot(f, x))); f.reset(); f.querySelector('.clipfault').hidden = true;
      return f === add ? adding(false) : panel(row, b.closest('[data-panel]').dataset.panel, false);
    }
    if (b.dataset.open) {
      const p = panel(row, b.dataset.open, b.getAttribute('aria-expanded') !== 'true');
      const x = !p.hidden && p.querySelector('textarea, input:not([type=hidden])');
      if (x) { p.querySelectorAll('textarea').forEach(fit); x.focus({preventScroll: true}); x.setSelectionRange?.(x.value.length, x.value.length); p.scrollIntoView({block: 'nearest'}); }
      return;
    }
    if (b.dataset.act) {
      const got = await send({p: add.elements.p.value, id: b.dataset.id || row.id, what: b.dataset.act});
      if (got && got.html != null) return draw(got.html);
      if (got) { news = {id: b.dataset.id || row.id, text: got.why || 'That didn’t save. Try again.', until: Date.now() + 30000}; say(); }
    }
  });
  list.addEventListener('input', (ev) => {
    const x = ev.target, f = x.form; if (!f || !f.matches('.clipform')) return;
    fit(x);
    const plain = x.type === 'checkbox' ? !x.checked : x.value === x.defaultValue;
    store(slot(f, x), plain ? null : x.type === 'checkbox' ? '1' : x.value);
  });
  refill(space);
  if (boxes(add).some((x) => stored(slot(add, x)) != null)) adding(true);
  keepCurrent(side, url, () => refill(side), null, () => sending);
  reveal();
};
