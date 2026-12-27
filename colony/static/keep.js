  // Keep in Chat (R379). Read the words on the page, including code and tables, apart from the player's reading.
  function keepRows(parts, selected) {
    const clean = s => s.replace(/\s+/g, ' ').trim();
    function row(words, lead = '') {
      const text = clean(words);
      let title = clean(lead || text).split(' ').slice(0, 12).join(' ');
      while (title.length > 200 && title.includes(' ')) title = title.slice(0, title.lastIndexOf(' '));
      if (title.length > 200) title = Array.from(title).slice(0, 200).join('');
      const rest = text.slice(title.length).trim().replace(/^[:–—-]\s+/, '');
      return {title, line: Array.from(rest).slice(0, 300).join('')};
    }
    if (selected) return [row(selected)];
    const copy = document.createElement('div');
    parts.forEach(el => copy.append(el.cloneNode(true), ' '));
    copy.querySelectorAll('button, .stamp, .re, .pointed, .waitwhy, .leftwhy, .media-keep, .media-pdf-preview').forEach(x => x.remove());
    copy.querySelectorAll('img').forEach(x => x.replaceWith(x.alt));
    copy.querySelectorAll('p, h3, pre, li, td, th, br, ul, ol').forEach(x => x.after(' '));
    copy.querySelectorAll('li > ul, li > ol').forEach(x => x.before(' '));
    const opening = el => el.firstChild?.matches?.('strong,b') ? el.firstChild.textContent : '';
    const list = [...copy.querySelectorAll('ul > li, ol > li')].filter(x => !x.parentElement.closest('li'));
    const ideas = list.length ? list : [...copy.querySelectorAll('p, h3')].filter(opening);
    if (ideas.length) return ideas.map(x => row(x.textContent, opening(x)));
    const text = clean(copy.textContent);
    return [row(text.match(/^.*?[.!?](?:[”"’)]*)(?=\s|$)/)?.[0] || text)];
  }

  function keepSheet(rows, submit, close) {
    const sheet = document.createElement('div');
    sheet.className = 'keepsheet';
    sheet.innerHTML = '<div class="keephead"><b>Keep on Clipboard</b></div>' +
      '<div class="keephint">Kept as ideas for later. Start puts one in progress now.</div><div class="keeplist"></div>' +
      '<div class="keeperror" role="alert"></div><div class="keepfoot">' +
      '<button type="button" class="quiet">Cancel</button><button type="button" class="keepgo"></button></div>';
    const list = sheet.querySelector('.keeplist'), go = sheet.querySelector('.keepgo'), error = sheet.querySelector('.keeperror');
    const controls = rows.map(({title, line}, i) => {
      const el = document.createElement('div');
      el.className = 'keeprow'; el.hidden = i >= 12;
      el.innerHTML = '<label><input type="checkbox" checked></label>' +
        '<textarea rows="1" class="keeptitle" maxlength="200" placeholder="Title"></textarea>' +
        '<button type="button" class="keepopen" aria-pressed="false">Start</button>';
      const tick = el.querySelector('input'), field = el.querySelector('textarea'), open = el.querySelector('button');
      field.defaultValue = title;
      tick.setAttribute('aria-label', 'Keep idea ' + (i + 1)); field.setAttribute('aria-label', 'Title ' + (i + 1));
      open.setAttribute('aria-label', 'Start idea ' + (i + 1) + ' now');
      open.onclick = () => { open.ariaPressed = String(open.ariaPressed !== 'true'); };
      if (line) { const detail = document.createElement('div'); detail.className = 'keepline'; detail.textContent = line; el.append(detail); }
      list.append(el);
      return {el, tick, field, open, line};
    });
    const chosen = () => controls.filter(c => c.tick.checked);
    function count() {
      const picked = chosen();
      controls.forEach(c => { c.open.disabled = !c.tick.checked; });
      go.textContent = 'Keep ' + picked.length;
      error.textContent = picked.length > 40 ? 'Choose up to 40 at a time.' :
        picked.some(c => !c.field.value.trim()) ? 'Give each idea a title.' : '';
      go.disabled = !picked.length || !!error.textContent;
    }
    sheet.oninput = count;
    if (rows.length > 3) {
      for (const word of ['None', 'All']) {
        const button = document.createElement('button'); button.type = 'button'; button.textContent = word;
        button.onclick = () => { controls.forEach(c => { c.tick.checked = word === 'All'; }); count(); };
        sheet.querySelector('.keephead').append(button);
      }
    }
    if (rows.length > 12) {
      const more = document.createElement('button'); more.type = 'button'; more.textContent = (rows.length - 12) + ' more';
      more.onclick = () => { controls.forEach(c => { c.el.hidden = false; }); more.remove(); };
      list.append(more);
    }
    sheet.querySelector('.quiet').onclick = close;
    go.onclick = async () => {
      sheet.inert = true;
      const selected = chosen().map(c => ({title: c.field.value.trim(), line: c.line, open: c.open.ariaPressed === 'true'}));
      try { await submit(selected); }
      catch (e) { sheet.inert = false; error.textContent = e.message; }
    };
    count();
    return sheet;
  }

  function chatKeeps() {
    const store = 'chat-kept:' + key + ':' + box.dataset.name, sheets = new Map();
    let kept = [];
    try { kept = JSON.parse(sessionStorage.getItem(store)) || []; } catch (e) {}
    const save = () => { try { sessionStorage.setItem(store, JSON.stringify(kept)); } catch (e) {} };
    // As for a part being read, keep the turn in the feed even when a new one would push it past Show earlier.
    function hold(el, from) {
      const at = from.replace(/^y/, '');
      if (/^\d{4}-/.test(at)) el.dataset.keepTo = 's' + at + '-0';
    }
    async function post(action, data) {
      const r = await fetch('/clip/' + action, {method: 'POST', body: new URLSearchParams({p: key, ...data})}).catch(() => null);
      if (!r || !r.ok) throw new Error(r && r.status < 500 ? await r.text() : 'Couldn’t reach the board. Try again.');
      return r.status === 204 ? null : r.json();
    }
    function receipt(item) {
      const line = document.createElement('div'), link = document.createElement('a'), undo = document.createElement('button');
      line.className = 'keptline'; line.setAttribute('role', 'status');
      link.href = item.href; link.textContent = 'Kept ' + item.ids.length + ' on the Clipboard';
      undo.type = 'button'; undo.textContent = 'Undo'; line.append(link, undo);
      hold(line, item.from);
      const expire = setTimeout(() => { undo.remove(); delete line.dataset.keepTo; }, item.until - Date.now());
      document.addEventListener('colony-leave', () => clearTimeout(expire), {once:true});
      undo.onclick = async () => {
        undo.disabled = true;
        try { await post('unkeep', {ids: JSON.stringify(item.ids)}); }
        catch (e) { link.textContent = e.message; undo.disabled = false; return; }
        clearTimeout(expire); line.remove(); receipts.delete(item); kept = kept.filter(x => x !== item); save(); restore(); placed();
      };
      return line;
    }
    // The feed replaces whole turns. Reattach the same controls, including edits and scroll, before it restores position.
    const receipts = new Map();
    function restore() {
      // Messages left for a later turn or waiting to go in already have keys of their own.
      for (const bubble of box.querySelectorAll('.msg.you[data-k]:not(:has(.chatkeep))')) {
        const b = document.createElement('button');
        b.type = 'button'; b.className = 'chatkeep'; b.dataset.keep = bubble.dataset.k;
        b.title = 'Keep on the Clipboard'; b.setAttribute('aria-label', b.title); b.innerHTML = ICON.keep;
        bubble.append(b);
      }
      for (const b of box.querySelectorAll('.chatkeep')) {
        const from = b.dataset.keep, items = kept.filter(x => x.from === from);
        b.ariaPressed = String(!!items.length);
        let after = b.parentElement;
        for (const item of items) {
          if (!receipts.has(item) && item.until > Date.now()) receipts.set(item, receipt(item));
          const line = receipts.get(item);
          if (line) { if (!line.isConnected) after.after(line); after = line; }
        }
        const sheet = sheets.get(from);
        if (sheet && !sheet.isConnected) after.after(sheet);
      }
    }
    function placed(el) {
      if (el?.isConnected) {
        // Leave the buttons clear of the floating controls in both layouts.
        where();
        const bottom = Math.min(innerHeight, ...[form, down, document.getElementById('gc'), box.querySelector('details.needs'),
          document.querySelector('#cplayer .cppill'), document.querySelector('#thumb .thumbbtn')]
          .filter(x => x?.offsetHeight).map(x => x.getBoundingClientRect().top));
        const r = el.getBoundingClientRect(), by = Math.min(r.bottom - bottom + 12, r.top - 72);
        if (by > 0) window.scrollBy(0, by);
      }
      stick = atEnd(); where(); P.placed();
    }
    function selection(b) {
      const mine = b.closest('.msg.you');
      const parts = mine ? [mine] : [...box.querySelectorAll('.say[data-t="' + CSS.escape(b.dataset.keep) + '"]')];
      const s = window.getSelection(), inside = n => parts.some(el => el.contains(n));
      return {parts, selected: s && inside(s.anchorNode) && inside(s.focusNode) ? s.toString().trim() : ''};
    }
    // Pressing a button can clear a selection before click, especially with a touch keyboard.
    let press;
    box.addEventListener('pointerdown', ev => {
      const b = ev.target.closest('.chatkeep'); press = b && {b, ...selection(b)};
    });
    box.addEventListener('click', ev => {
      const b = ev.target.closest('.chatkeep'); if (!b) return;
      const from = b.dataset.keep, existing = sheets.get(from);
      if (existing) return placed(existing);
      const {parts, selected} = press?.b === b ? press : selection(b); press = null;
      if (selected) window.getSelection()?.removeAllRanges();
      const close = () => { sheet.remove(); sheets.delete(from); placed(); };
      const sheet = keepSheet(keepRows(parts, selected), async rows => {
        const result = await post('keep', {from, rows: JSON.stringify(rows)});
        const item = {from, ids: result.ids, href: result.href, until: Date.now() + result.undo * 1000};
        kept.push(item); save(); close(); restore(); placed(receipts.get(item));
      }, close);
      sheet.querySelector('.keeplist').dataset.k = 'keep-' + from;
      hold(sheet, from); sheets.set(from, sheet); restore(); placed(sheet);
    });
    restore();
    return restore;
  }
  const restoreKeeps = chatKeeps();
