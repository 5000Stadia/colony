"""Colony's bar on the pages the person looks at (R173, R174): a round ▷ at the bottom right that reads the page in its
project's voice, and ⌖ beside it, to point at a thing on the page and say what to change, which its agent gets with
exactly what was pointed at. The board serves it as one script, `/read-aloud.js?n=<project>`.

Where it shows:
- the pages the board serves from a project (its HTML files, through the opener: the one-off pages it makes for the
  person, such as reports): they carry it by themselves;
- the apps projects serve through colony, while they are being built: colony's relay (relay.py) adds it to the pages
  it passes to the person alone, as `/__colony/bar.js`.

A tap on ▷ reads the page's visible words from the top, through the board's voice in the project's own (the one it was
given, else the colony's); ❚❚ holds it and ▷ goes on; a ring round the button shows how far it has read. Where the
board's voice can't speak, the phone's own voice reads it. Inside a frame (a preview on the board) it stays away: the
board's own player reads there.

A tap on ⌖, then on anything on the page, marks it and opens a box for the person's words. On an app the box is the
board's own page in a frame (`/point`), cross-origin to the app, so the app's own script can neither write in it nor
send in the person's name: the note is theirs. A page file runs sandboxed, and a sandboxed page's frames are too, so
there the box is in the page and goes by the page's own signed address, as a note from the page, as all a page sends
does. What is sent of the element follows the prior art (roadmap/R174.md): several names for it, since each fails
differently, its box and the screen's size; no picture of it.
"""
import html
import json
from pathlib import Path

from . import board

FILL = "#2f5d50"           # the board's own accent, for a project with no colour of its own

JS = r"""
(() => {
  const HOME = @HOME@;                // the board's own page: no buttons, ⌖ from its thumb button (R175) or tab bar
  if (window.top !== window.self || (HOME ? window.colonyAim && window.colonyAim.live() : window.__colonyRead)) return;
  if (!HOME) window.__colonyRead = true;
  const me = document.currentScript, BASE = (me ? new URL('.', me.src).href : location.origin + '/').replace(/\/$/, '');
  const VOICE = @VOICE@, KOKORO = @KOKORO@, FILL = @FILL@, NAME = @NAME@;
  const READ = @READ@, POINT = @POINT@, BOARD = @BOARD@, QUERY = @QUERY@, KEY = @KEY@, PROJECTS = @PROJECTS@, PACES = [1, 1.25, 1.5, 1.75];
  let rate = PACES.includes(@PACE@) ? @PACE@ : 1;       // the person's reading speed, kept by the board
  const PAGE = !!(window.colony && window.colony.send);        // a page file: its box is its own (the module's note)
  const svg = (d, s = 22) => `<svg viewBox="0 0 24 24" width="${s}" height="${s}" fill="currentColor" aria-hidden="true"><path d="${d}"/></svg>`;
  const ICON = {play: svg('M8 5.2v13.6L19 12z'), hold: svg('M7 5h3.5v14H7zM13.5 5H17v14h-3.5z'),
                back: svg('M6 5h2.5v14H6zM19 5.5v13L9.5 12z', 20), next: svg('M15.5 5H18v14h-2.5zM5 5.5v13L14.5 12z', 20),
                shut: svg('M6.4 5 12 10.6 17.6 5 19 6.4 13.4 12 19 17.6 17.6 19 12 13.4 6.4 19 5 17.6 10.6 12 5 6.4z', 18),
                aim: svg('M11 2h2v3.07A7 7 0 0 1 18.93 11H22v2h-3.07A7 7 0 0 1 13 18.93V22h-2v-3.07A7 7 0 0 1 5.07 13H2v-2h3.07A7 7 0 0 1 11 5.07zm1 2a5 5 0 1 0 0 10 5 5 0 0 0 0-10zm0 3a2 2 0 1 1 0 4 2 2 0 0 1 0-4z')};
  const R = 24, C = 2 * Math.PI * R;
  const host = document.createElement('div');
  host.style.cssText = 'position:fixed;right:16px;bottom:calc(16px + env(safe-area-inset-bottom));z-index:2147483647';
  const shadow = host.attachShadow({mode: 'open'});
  shadow.innerHTML = `<style>
    :host { all:initial } .row { display:flex; align-items:center; gap:6px; font:15px system-ui, sans-serif; touch-action:none;
      -webkit-user-select:none; user-select:none } .row.left { flex-direction:row-reverse }
    button { all:initial; box-sizing:border-box; display:inline-flex; align-items:center; justify-content:center; cursor:pointer;
      -webkit-tap-highlight-color:transparent; touch-action:manipulation; font:15px system-ui, sans-serif }
    button:focus-visible { outline:3px solid ${FILL}; outline-offset:2px }
    .bar, .aim, .hint, .box, .tab, .home { background:#fbfaf7; color:#1e1d1a; box-shadow:0 2px 10px rgba(0,0,0,.22) }
    .tab { display:none; width:24px; height:64px; border-radius:12px 0 0 12px } .row.left .tab { border-radius:0 12px 12px 0 }
    .row.tucked > :not(.tab) { display:none !important } .row.tucked .tab { display:inline-flex } .row.on .tab { background:${FILL}; color:#fff }
    .bar { display:none; align-items:center; gap:2px; padding:3px; border-radius:24px } .bar button { width:40px; height:40px; border-radius:50%; color:inherit }
    .on .bar { display:flex } .bar .speed { width:auto; min-width:46px; padding:0 6px; border-radius:20px; font:600 14px system-ui, sans-serif }
    .home { height:44px; padding:0 14px; border-radius:22px; font:600 15px system-ui, sans-serif; color:${FILL} } .on .home { display:none }
    .aim { width:44px; height:44px; border-radius:50%; color:#1e1d1a } .aim.alone { width:52px; height:52px } .aim.now { background:${FILL}; color:#fff }
    .play { position:relative; width:52px; height:52px; border-radius:50%; background:${FILL}; color:#fff;
      box-shadow:0 2px 10px rgba(0,0,0,.28) }
    svg.ring { position:absolute; inset:0; transform:rotate(-90deg); pointer-events:none }
    .glyph { display:flex; margin-left:2px } .glyph.hold { margin-left:0 }
    .hint { position:fixed; right:12px; bottom:calc(84px + env(safe-area-inset-bottom)); display:none; align-items:center;
      gap:8px; padding:6px 6px 6px 14px; border-radius:22px; white-space:nowrap; font:15px system-ui, sans-serif }
    .hint button { padding:8px 12px; border-radius:16px; background:rgba(0,0,0,.07); color:inherit }
    .mark { position:fixed; display:none; pointer-events:none; border:2px solid ${FILL}; border-radius:4px; background:rgba(47,93,80,.12) }
    .box { position:fixed; right:12px; left:12px; margin-left:auto; max-width:440px; bottom:calc(84px + env(safe-area-inset-bottom));
      border-radius:14px; padding:10px; display:none; flex-direction:column; gap:8px; font:15px system-ui, sans-serif }
    .box.open { display:flex }
    .box iframe { border:0; width:100%; height:162px; border-radius:10px; background:transparent }
    .box .what { font-size:13px; opacity:.75; overflow:hidden; text-overflow:ellipsis; white-space:nowrap }
    .box textarea { all:initial; box-sizing:border-box; font:16px system-ui, sans-serif; width:100%; min-height:72px; padding:8px;
      border-radius:10px; border:1px solid rgba(0,0,0,.2); background:#fff; color:#1e1d1a }
    .box .acts { display:flex; gap:8px; justify-content:flex-end } .box .acts button { padding:9px 14px; border-radius:18px; background:rgba(0,0,0,.07); color:inherit }
    .box .acts .to { display:flex; align-items:center; gap:3px; margin-right:auto; min-width:0; max-width:48%; padding:0 10px;
      border-radius:18px; border:1px solid rgba(127,127,127,.35); font:14px system-ui, sans-serif; color:${FILL} }
    .box .acts .to select { all:initial; min-width:0; flex:1; font:600 16px system-ui, sans-serif; color:inherit; padding:8px 0;
      text-overflow:ellipsis; overflow:hidden; white-space:nowrap; cursor:pointer }
    .box .acts .send { background:${FILL}; color:#fff }
    @media (prefers-color-scheme: dark) { .bar, .aim, .hint, .box, .tab, .home { background:#24231f; color:#ecebe6 }
      .box textarea { background:#1a1916; color:#ecebe6; border-color:rgba(255,255,255,.2) }
      .hint button, .box .acts button { background:rgba(255,255,255,.1) } }
  </style><div class="row"><button type="button" class="home" aria-label="Back to Colony">‹ Colony</button><div class="bar">
    <button type="button" class="back" aria-label="Back a part">${ICON.back}</button>
    <button type="button" class="next" aria-label="Next part">${ICON.next}</button>
    <button type="button" class="speed"></button>
    <button type="button" class="shut" aria-label="Stop and hide the player at the edge (a tap there brings it back)">${ICON.shut}</button></div>
    <button type="button" class="aim" aria-label="Point at a thing on this page and say what to change">${ICON.aim}</button>
    <button type="button" class="play"><svg class="ring" width="52" height="52" viewBox="0 0 52 52" aria-hidden="true">
      <circle cx="26" cy="26" r="${R}" fill="none" stroke="rgba(255,255,255,.28)" stroke-width="2.5"/>
      <circle class="done" cx="26" cy="26" r="${R}" fill="none" stroke="#fff" stroke-width="2.5" stroke-linecap="round"
        stroke-dasharray="${C}" stroke-dashoffset="${C}"/></svg><span class="glyph">${ICON.play}</span></button>
    <button type="button" class="tab" aria-label="Bring the bar back (drag to move it)"><svg width="8" height="24" viewBox="0 0 8 24"
      aria-hidden="true"><path d="M2 2v20M6 2v20" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" opacity=".6"/></svg></button></div>
    <div class="hint" role="status"><span>Tap what you mean</span><button type="button" class="unaim">Cancel</button>
      <button type="button" class="hide">Hide</button></div>
    <div class="mark"></div><div class="box" role="dialog" aria-label="Say what to change"></div>`;
  const $ = (s) => shadow.querySelector(s), row = $('.row'), button = $('.play'), glyph = $('.glyph'), done = $('.done');
  const aim = $('.aim'), hint = $('.hint'), mark = $('.mark'), box = $('.box');
  button.setAttribute('aria-label', 'Read this page aloud in ' + NAME + '’s voice');
  if (!READ || HOME) { button.remove(); aim.classList.add('alone'); }
  if (!POINT || HOME || (!PAGE && !BOARD)) aim.remove();
  // back to the board (the person, Nov 26: an app opened from it had no way back there). The board opens apps and pages
  // in a tab of their own, so closing it is back where they were; one a page may not close (moved on in it) goes to the
  // project's page. An app's bar comes through the relay, from the app's own address: there the board's is BOARD.
  const home = $('.home'), BACK = (BOARD || BASE) + '/?' + QUERY;
  if (HOME || (!BOARD && me && me.src.includes('/__colony/'))) home.remove();
  else home.addEventListener('click', () => { try { window.close(); } catch (e) {} setTimeout(() => { location.href = BACK; }, 300); });
  (document.body || document.documentElement).appendChild(host);

  // --- reading aloud (R173)
  // The page's words as it shows them, from the top: its main part where it marks one. Each line is a pause of its
  // own (a heading, a label), and they go to the voice a few sentences at a time.
  function parts() {
    const from = document.querySelector('main, [role=main]') || document.body;
    const lines = (from.innerText || '').replace(/\u00a0/g, ' ').split(/\n+/).map((x) => x.trim()).filter(Boolean)
      .map((x) => /[.!?…:;]["'”’)\]]*$/.test(x) ? x : x + '.');
    const out = []; let cur = '';
    const put = (s) => { if (cur && cur.length + s.length + 1 > 320) { out.push(cur); cur = ''; } cur = cur ? cur + ' ' + s : s; };
    for (const line of lines)
      for (let s of line.match(/[^.!?…]+[.!?…]+["'”’)\]]*|[^.!?…]+$/g) || [line]) {
        s = s.trim();
        while (s.length > 320) { const at = s.lastIndexOf(' ', 320) > 160 ? s.lastIndexOf(' ', 320) : 320; put(s.slice(0, at)); s = s.slice(at).trim(); }
        if (s) put(s);
      }
    if (cur) out.push(cur);
    return out;
  }

  let said = [], i = 0, state = 'idle', audio = null, phone = !KOKORO, turn = 0;
  const speed = () => rate + 0.25;          // as the board's player: each speed plays a quarter faster than it says
  const clip = (t, pre) => BASE + '/voice?v=' + encodeURIComponent(VOICE) + '&t=' + encodeURIComponent(t) + (pre ? '&pre=1' : '');
  function show() {
    glyph.innerHTML = state === 'playing' ? ICON.hold : ICON.play;
    glyph.className = 'glyph' + (state === 'playing' ? ' hold' : '');
    button.setAttribute('aria-pressed', state === 'playing' ? 'true' : 'false');
    row.classList.toggle('on', state !== 'idle');
    done.setAttribute('stroke-dashoffset', String(C * (1 - (said.length ? i / said.length : 0))));
    pace.textContent = rate + '×'; pace.setAttribute('aria-label', 'Reading speed ' + rate + '×: tap for ' + after() + '×');
    seat();
  }
  function quiet() { turn++; if (phone && 'speechSynthesis' in window) speechSynthesis.cancel(); if (audio) audio.pause(); }
  // stopped for good: the clip unloaded too, since a phone can start one still loading that was paused
  function end() { quiet(); if (audio) { audio.removeAttribute('src'); try { audio.load(); } catch (e) {} }
    state = 'idle'; i = 0; said = []; show(); }
  function go() {
    if (state !== 'playing') return;
    if (i >= said.length) return end();
    show();
    if (phone) return speak();
    audio.defaultPlaybackRate = audio.playbackRate = speed(); audio.src = clip(said[i]); audio.playbackRate = speed();
    audio.play().catch((err) => { if (state === 'playing' && (!err || err.name !== 'AbortError')) { phone = true; speak(); } });
    if (said[i + 1]) fetch(clip(said[i + 1], true), {mode: 'no-cors', cache: 'no-store'}).catch(() => {});   // the next one made meanwhile
  }
  function speak() {                      // the phone's own voice, where the board's can't speak
    if (!('speechSynthesis' in window)) return end();
    const mine = ++turn, u = new SpeechSynthesisUtterance(said[i]); u.rate = speed();
    u.onend = () => { if (mine === turn && state === 'playing') { i++; go(); } };
    speechSynthesis.speak(u);
  }
  // the board's player gives way: it holds where it is, for the person to take up there (R173)
  const took = () => fetch(BASE + '/read-aloud/took', {mode: 'no-cors', cache: 'no-store'}).catch(() => {});
  function to(j) { if (state === 'idle') return; quiet(); i = Math.max(0, Math.min(j, said.length)); state = 'playing'; go(); }
  button.addEventListener('click', () => {
    if (state === 'playing') { state = 'held'; quiet(); return show(); }
    if (state === 'held') {
      state = 'playing'; show(); took();
      if (phone) return speak();
      return void audio.play().catch((err) => { if (state === 'playing' && (!err || err.name !== 'AbortError')) { phone = true; speak(); } });
    }
    said = parts(); i = 0;
    if (!said.length) return;
    if (!audio && !phone) {
      audio = new Audio();
      audio.addEventListener('ended', () => { if (state === 'playing') { i++; go(); } });
      audio.addEventListener('error', () => { if (state === 'playing' && !phone) { phone = true; speak(); } });
    }
    state = 'playing'; took(); go();
  });
  // its speed, the board's (the person, Nov 19: a page read in the voice but not the speed): a tap goes to the next,
  // at once, and the board keeps it for every place it reads
  const pace = $('.speed'), after = () => PACES[(PACES.indexOf(rate) + 1) % PACES.length];
  pace.addEventListener('click', () => {
    rate = after(); show();
    fetch(BASE + '/read-aloud/pace?r=' + rate, {mode: 'no-cors', cache: 'no-store'}).catch(() => {});
    if (audio && !phone) { audio.defaultPlaybackRate = audio.playbackRate = speed(); return; }
    if (state === 'playing') to(i);                 // the phone's voice takes a speed as a sentence begins: this one again
  });
  $('.back').addEventListener('click', () => to(i - 1));
  $('.next').addEventListener('click', () => to(i + 1));
  // ✕ (and Hide, while pointing): silent for certain, and tucked to its edge, where a tap brings it back
  function hide() { unaim(); end(); tuck(true); }
  $('.shut').addEventListener('click', hide);
  $('.hide').addEventListener('click', hide);
  if (HOME) $('.hide').remove();                // the board keeps its ⌖ in the thumb button: nothing to hide

  // --- moving it (the person, Nov 19: it covers the page's own buttons): a drag on it moves it, and let go it keeps to
  // the nearer side, where it was dropped; pushed past that edge it tucks there, as a small tab with a grip (the person:
  // a sliver of ▷ made no sense), which a tap brings back and a drag moves. Tinted while it still reads. Each page
  // starts tucked (the person, Nov 19), so the page is its own until they call the bar; the side and height it was
  // left at are kept on this site, for its next page.
  const AT = 'colony-bar-at', tab = $('.tab');
  let at = {side: 'right', top: null, tucked: !HOME}, drag = null, swallow = 0;
  try { const x = JSON.parse(localStorage.getItem(AT) || 'null');
    if (x && (x.side === 'left' || x.side === 'right')) at = {side: x.side, top: typeof x.top === 'number' ? x.top : null, tucked: !HOME}; } catch (e) {}
  const keep = () => { try { localStorage.setItem(AT, JSON.stringify({side: at.side, top: at.top})); } catch (e) {} };
  function seat(slide) {
    if (HOME || !host.isConnected || drag && drag.moved) return;
    row.classList.toggle('left', at.side === 'left'); row.classList.toggle('tucked', at.tucked);
    const h = host.offsetHeight, edge = at.tucked ? '0px' : '16px';
    host.style.transition = slide ? 'left .2s ease, right .2s ease, top .2s ease' : 'none';
    host.style.left = at.side === 'left' ? edge : 'auto'; host.style.right = at.side === 'right' ? edge : 'auto';
    if (at.top == null) { host.style.top = 'auto'; host.style.bottom = 'calc(16px + env(safe-area-inset-bottom))'; }
    else { host.style.bottom = 'auto'; host.style.top = Math.max(8, Math.min(innerHeight - h - 8, at.top)) + 'px'; }
  }
  function tuck(yes) { at.tucked = yes; keep(); seat(true); }
  tab.addEventListener('click', () => tuck(false));            // a key's; a finger's or a mouse's comes at its lifting, below
  row.addEventListener('pointerdown', (ev) => {
    swallow = 0;                             // a new touch: its own click is its own
    if (HOME || !ev.isPrimary || (ev.pointerType === 'mouse' && ev.button)) return;
    const r = host.getBoundingClientRect(); drag = {id: ev.pointerId, x: ev.clientX, y: ev.clientY, left: r.left, top: r.top, moved: false, tucked: at.tucked};
  });
  row.addEventListener('pointermove', (ev) => {
    if (!drag || ev.pointerId !== drag.id) return;
    const dx = ev.clientX - drag.x, dy = ev.clientY - drag.y;
    if (!drag.moved) { if (Math.hypot(dx, dy) < 8) return; drag.moved = true; try { row.setPointerCapture(ev.pointerId); } catch (e) {} }
    Object.assign(host.style, {transition: 'none', right: 'auto', bottom: 'auto', left: drag.left + dx + 'px', top: drag.top + dy + 'px'});
  });
  const drop = (ev) => {
    if (!drag || ev.pointerId !== drag.id) return;
    const d = drag; drag = null;
    if (!d.moved) { if (ev.type === 'pointerup' && at.tucked) { swallow = Date.now(); tuck(false); } return; }   // a tap on the tab
    swallow = Date.now();                    // a drag is not a tap on what it began on
    const r = host.getBoundingClientRect();
    at.side = r.left + r.width / 2 < innerWidth / 2 ? 'left' : 'right';
    const inward = at.side === 'left' ? r.left : innerWidth - r.right;
    at.tucked = d.tucked ? inward < 32 : inward < -18;      // the tab slid along its edge stays a tab; the bar pushed past it tucks
    at.top = r.top; keep(); seat(true);
  };
  row.addEventListener('pointerup', drop);
  row.addEventListener('pointercancel', drop);
  row.addEventListener('click', (ev) => { if (Date.now() - swallow < 700) { ev.stopPropagation(); ev.preventDefault(); } }, true);
  window.addEventListener('resize', () => seat());
  seat();

  // --- pointing (R174): ⌖, then a tap on the thing; the page's own taps are held while it is on. A finger's tap is taken
  // as it lifts (the person, Nov 19: it took two taps): Safari may never send the first tap's click, since the mark
  // appearing under the finger reads to it as a hover. A tap outside the open box points again, at what it tapped, and
  // the box keeps the words (the person, Nov 19: the wrong thing tapped, a tap on the right one should do).
  let pointing = false, picked = null, frame = null, down = null, tapAt = 0, now = null, shown = () => {};
  const ours = (ev) => ev.composedPath().includes(host);
  function outline(el) {
    if (!el) { mark.style.display = 'none'; return; }
    const r = el.getBoundingClientRect();
    Object.assign(mark.style, {display: 'block', left: r.left - 2 + 'px', top: r.top - 2 + 'px', width: r.width + 4 + 'px', height: r.height + 4 + 'px'});
  }
  function under(ev) {
    const el = document.elementFromPoint(ev.clientX, ev.clientY);
    return el && el !== host && el !== document.documentElement && el !== document.body ? el : null;
  }
  function pick(el) {
    if (!el) return;
    const again = !!picked && box.classList.contains('open');
    picked = el; outline(el);
    if (!again) return ask();
    const w = describe(el);
    if (frame) return frame.contentWindow.postMessage({kind: 'colony-point', what: w}, BOARD);
    now = w; shown(); const words = box.querySelector('textarea'); if (words) words.focus();
  }
  function held(ev) {
    if (!pointing || ours(ev)) return;
    ev.stopPropagation(); ev.stopImmediatePropagation();
    if (ev.type !== 'touchend') ev.preventDefault();        // a touch's own end is left alone, so its tap still comes
    const thing = (x) => under(x) || (x.target !== host && x.target !== document.body ? x.target : null);
    if (ev.type === 'pointerdown') {
      down = {x: ev.clientX, y: ev.clientY, id: ev.pointerId, touch: ev.pointerType !== 'mouse'};
      if (!picked) outline(under(ev));
    } else if (ev.type === 'pointercancel') down = null;    // a scroll, not a tap
    else if (ev.type === 'pointerup') {
      const d = down; down = null;
      if (d && d.touch && d.id === ev.pointerId && Math.hypot(ev.clientX - d.x, ev.clientY - d.y) < 12) { tapAt = Date.now(); pick(thing(ev)); }
    } else if (ev.type === 'click' && Date.now() - tapAt > 800) pick(thing(ev));     // a mouse's, or a tap that came as a click alone
  }
  for (const t of ['pointerdown', 'pointerup', 'pointercancel', 'mousedown', 'mouseup', 'touchend', 'click', 'dblclick', 'contextmenu', 'submit'])
    window.addEventListener(t, held, true);
  window.addEventListener('mousemove', (ev) => { if (pointing && !picked && !ours(ev) && Date.now() - tapAt > 800) outline(under(ev)); }, true);
  window.addEventListener('keydown', (ev) => { if (ev.key === 'Escape' && pointing) unaim(); }, true);
  function unaim() {
    pointing = false; picked = null; frame = null; now = null; outline(null);
    aim.classList.remove('now'); hint.style.display = 'none'; box.classList.remove('open'); box.innerHTML = '';
  }
  function begin() { if (at.tucked) tuck(false); pointing = true; picked = null; aim.classList.add('now'); hint.style.display = 'flex'; }
  aim.addEventListener('click', () => pointing ? unaim() : begin());
  if (HOME && POINT) window.colonyAim = {live: () => host.isConnected, start: () => { if (!pointing) begin(); }};
  $('.unaim').addEventListener('click', unaim);

  // what the agent is given of the thing: several names for it, since each fails differently
  const word = (c) => /^[A-Za-z][\w-]{1,40}$/.test(c) && !/\d{3,}|^css-|^jsx-|^sc-|__[a-z0-9]{4,}$/i.test(c);
  function step(el) {
    if (el.id && word(el.id)) return '#' + el.id;
    const test = el.getAttribute('data-testid');
    if (test) return `${el.tagName.toLowerCase()}[data-testid="${test}"]`;
    let s = el.tagName.toLowerCase() + [...el.classList].filter(word).slice(0, 2).map((c) => '.' + c).join('');
    const same = el.parentElement ? [...el.parentElement.children].filter((x) => x.tagName === el.tagName) : [];
    if (same.length > 1) s += `:nth-of-type(${same.indexOf(el) + 1})`;
    return s;
  }
  function selector(el) {
    const path = [];
    for (let x = el; x && x !== document.body && x !== document.documentElement && path.length < 5; x = x.parentElement) {
      const s = step(x); path.unshift(s);
      if (s.startsWith('#')) break;
    }
    return path.join(' > ');
  }
  const flat = (s, n) => (s || '').replace(/\s+/g, ' ').trim().slice(0, n);
  function describe(el) {
    const r = el.getBoundingClientRect(), place = el.closest('section, article, form, nav, header, footer, aside, dialog, main, [role]');
    const heading = place && place.querySelector('h1, h2, h3, h4, legend, [role=heading]');
    const html = el.outerHTML.length > 300 ? el.outerHTML.slice(0, 300) + '…' : el.outerHTML;
    return {page: location.href, title: flat(document.title, 120), selector: selector(el),
            role: el.getAttribute('role') || el.tagName.toLowerCase(),
            name: flat(el.getAttribute('aria-label') || el.getAttribute('alt') || el.getAttribute('title') || el.getAttribute('placeholder') || '', 120),
            text: flat(el.innerText || el.value || '', 160), under: heading && heading !== el ? flat(heading.innerText, 100) : '',
            html: html.replace(/\s+/g, ' '), box: [r.left, r.top, r.width, r.height].map(Math.round),
            screen: [innerWidth, innerHeight]};
  }
  const label = (w) => w.text || w.name || w.selector;
  function wider() {
    if (picked && picked.parentElement && picked.parentElement !== document.body) { picked = picked.parentElement; outline(picked); }
    return picked && describe(picked);
  }
  function ask() {
    hint.style.display = 'none';
    const what = describe(picked);
    box.classList.add('open');
    if (PAGE || HOME) {
      box.innerHTML = `<div class="what"></div><textarea aria-label="What to change" placeholder="What to change, e.g. make it blue"></textarea>
        <div class="acts">${HOME ? '<label class="to">To: <select aria-label="Send to"></select><span aria-hidden="true">▾</span></label>' : ''}<button type="button" class="wider">Wider</button>
        <button type="button" class="cancel">Cancel</button><button type="button" class="send">Send</button></div>`;
      // on a project's page, to that project first; colony's own (the board's) one choice away
      const page = document.querySelector('.tabs[data-key]'), TO = page && PROJECTS.some(([k]) => k === page.dataset.key) ? page.dataset.key : KEY;
      const to = box.querySelector('.to select');
      if (to) PROJECTS.forEach(([k, name]) => { const o = document.createElement('option'); o.value = k; o.textContent = name;
        o.selected = k === TO; to.appendChild(o); });
      now = what;
      shown = (s) => { box.querySelector('.what').textContent = s || 'Pointed at: ' + label(now); };
      shown();
      const words = box.querySelector('textarea');
      words.focus();
      box.querySelector('.wider').addEventListener('click', () => { now = wider() || now; shown(); });
      box.querySelector('.cancel').addEventListener('click', unaim);
      box.querySelector('.send').addEventListener('click', () => {
        if (!words.value.trim()) return words.focus();
        (HOME ? toBoard(now, words.value.trim(), to ? to.value : KEY) : window.colony.send(written(now, words.value.trim())))
          .then((ok) => ok ? sent() : shown('Not sent: try again'));
      });
      return;
    }
    frame = document.createElement('iframe');
    frame.title = 'Say what to change';
    frame.src = BOARD + '/point?' + QUERY;
    frame.addEventListener('load', () => frame && frame.contentWindow.postMessage({kind: 'colony-point', what}, BOARD));
    box.appendChild(frame);
  }
  // on the board itself, its own box posts to the board, as the person: into the Chat of the project chosen (colony's,
  // unless they pick another)
  const toBoard = (w, words, to) => fetch(BASE + '/point/send', {method: 'POST', body: new URLSearchParams(
    {n: KEY, to, words, what: JSON.stringify(w), from: location.origin})}).then((r) => r.ok).catch(() => false);
  function written(w, words) {
    return 'The person pointed at a thing on this page and wrote:\n' + words + '\n\nWhat they pointed at (from the page): ' +
      label(w) + '\n- selector: ' + w.selector + '\n- ' + w.role + (w.name ? ' named "' + w.name + '"' : '') +
      (w.under ? ', under "' + w.under + '"' : '') + '\n- its HTML: ' + w.html + '\n- at ' + w.box.join(', ') +
      ' (left, top, width, height) on a ' + w.screen.join('×') + ' screen';
  }
  function sent() { unaim(); aim.setAttribute('aria-label', 'Sent. Point at another thing'); }
  function heard(ev) {                    // the board's box: sent, cancelled, or wider
    if (ev.origin !== BOARD || !frame || ev.source !== frame.contentWindow || !ev.data) return;
    if (ev.data.kind === 'colony-point-done') return ev.data.sent ? sent() : unaim();
    if (ev.data.kind === 'colony-point-wider') { const w = wider(); if (w) frame.contentWindow.postMessage({kind: 'colony-point', what: w}, BOARD); }
  }
  window.addEventListener('message', heard);
})();
"""

BOX = """<!doctype html><html><head><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'>
<title>Say what to change</title><style>
:root { color-scheme:light dark; --ink:#1e1d1a; --card:#fbfaf7; --line:rgba(0,0,0,.2); --fill:@FILL@ }
@media (prefers-color-scheme: dark) { :root { --ink:#ecebe6; --card:#24231f; --line:rgba(255,255,255,.2) } }
* { box-sizing:border-box } html, body { margin:0; background:var(--card); color:var(--ink); font:15px system-ui, sans-serif }
form { display:flex; flex-direction:column; gap:8px; padding:2px }
.what { font-size:13px; opacity:.75; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; min-height:1.2em }
textarea { font:16px system-ui, sans-serif; width:100%; min-height:84px; padding:8px; border-radius:10px; border:1px solid var(--line);
  background:transparent; color:inherit; resize:none }
.acts { display:flex; gap:8px; justify-content:flex-end } button { font:inherit; padding:9px 14px; border-radius:18px; border:0;
  background:rgba(127,127,127,.18); color:inherit; cursor:pointer } .send { background:var(--fill); color:#fff }
.to { display:flex; align-items:center; gap:3px; margin-right:auto; min-width:0; max-width:48%; padding:0 10px; border-radius:18px;
  border:1px solid var(--line); font-size:14px; color:var(--fill) }
.to select { appearance:none; -webkit-appearance:none; min-width:0; flex:1; border:0; background:transparent; color:inherit;
  font:600 16px system-ui, sans-serif; padding:8px 0; text-overflow:ellipsis; cursor:pointer }
</style></head><body><form>
<div class='what' aria-live='polite'>Pointed at…</div>
<textarea name='words' aria-label='What to change' placeholder='What to change, e.g. make it blue'></textarea>
<div class='acts'><label class='to'>To: <select name='to' aria-label='Send to'>@TO@</select><span aria-hidden='true'>▾</span></label><button type='button' class='wider'>Wider</button><button type='button' class='cancel'>Cancel</button>
<button class='send'>Send</button></div></form>
<script>
(() => {
  const NAME = @NAME@, KEY = @KEY@, form = document.querySelector('form'), what = document.querySelector('.what'), words = form.words;
  let got = null, from = null;
  const tell = (data) => from && parent.postMessage(data, from);
  addEventListener('message', (ev) => {
    if (ev.source !== parent || !ev.data || ev.data.kind !== 'colony-point') return;
    got = ev.data.what; from = ev.origin;
    what.textContent = 'Pointed at: ' + (got.text || got.name || got.selector);
    words.focus();
  });
  document.querySelector('.cancel').addEventListener('click', () => tell({kind: 'colony-point-done', sent: false}));
  document.querySelector('.wider').addEventListener('click', () => tell({kind: 'colony-point-wider'}));
  form.addEventListener('submit', (ev) => {
    ev.preventDefault();
    if (!got || !words.value.trim()) return words.focus();
    const body = new URLSearchParams({n: KEY, to: form.to.value, words: words.value.trim(), what: JSON.stringify(got), from: from || ''});
    fetch('/point/send', {method: 'POST', body}).then((r) => {
      if (r.ok) tell({kind: 'colony-point-done', sent: true}); else what.textContent = 'Not sent: ' + r.status;
    }).catch(() => { what.textContent = 'Not sent: the board is not answering'; });
  });
})();
</script></body></html>"""


def tag(root):
    """The one line a page needs to carry the bar: the board's own pages use it as it is."""
    return f'<script src="/read-aloud.js?{board.project_query(root)}" defer></script>'


def _tint(root):
    tint = board.PALETTE.get(board.colour(root))
    return tint[0] if tint else FILL


def _js(value):
    return json.dumps(value).replace("<", "\\u003c")


def choices():
    """Where a ⌖ box can send: every project on the board, by its folder's name (what /point/send takes) and its own."""
    return [[r.name, board.name_of(r)] for r in board.projects(board.registry())]


def script(key, root, read=True, point=True, board_origin="", home=False):
    """The bar's script for one project: its voice, whether the board's voice can speak, its colour and name; whether
    it reads aloud and points (the person's two switches), and the board's own address, which an app's box comes from.
    home: for the board's own pages, where ⌖ comes from a project page's ⋯ (R175) or tab bar, and its note goes to that
    page's project first, this one a choice away."""
    from . import voice
    return (JS.replace("@VOICE@", _js(board.voice_of(key, root)[0]))
              .replace("@KOKORO@", "true" if voice.ready() else "false")
              .replace("@FILL@", _js(_tint(root)))
              .replace("@NAME@", _js(board.name_of(root)))
              .replace("@READ@", "true" if read else "false")
              .replace("@POINT@", "true" if point else "false")
              .replace("@BOARD@", _js(board_origin))
              .replace("@QUERY@", _js(board.project_query(root)))
              .replace("@KEY@", _js(Path(root).name))
              .replace("@HOME@", "true" if home else "false")
              .replace("@PACE@", _js(board.reading_pace() or 1))
              .replace("@PROJECTS@", _js(choices() if home else [])))


def box(root):
    """The board's box an app frames (`/point`): the person's words, and the thing they pointed at, which the app's page
    hands it; sent to the app's own project, or another they choose."""
    to = "".join(f"<option value='{html.escape(k, quote=True)}'{' selected' if k == root.name else ''}>{html.escape(n)}</option>"
                 for k, n in choices())
    return (BOX.replace("@FILL@", _tint(root)).replace("@NAME@", _js(board.name_of(root))).replace("@KEY@", _js(root.name))
               .replace("@TO@", to))


def _line(value, n):
    return " ".join(str(value or "").split())[:n]


POINTED = board.POINTED          # where a ⌖ message's guide to the thing begins: Chat folds what follows


def _guide(what):
    """What they pointed at, as the page described it: its name, then a line for each thing the page told."""
    w = what if isinstance(what, dict) else {}
    at = w.get("box") if isinstance(w.get("box"), list) else []
    screen = w.get("screen") if isinstance(w.get("screen"), list) else []
    lines = [f"- selector: {_line(w.get('selector'), 300)}",
             f"- {_line(w.get('role'), 40)}" + (f" named \"{_line(w.get('name'), 120)}\"" if w.get("name") else "")
             + (f", under \"{_line(w.get('under'), 100)}\"" if w.get("under") else ""),
             f"- its HTML: {_line(w.get('html'), 320)}"]
    if len(at) == 4 and len(screen) == 2:
        lines.append(f"- at {', '.join(_line(x, 8) for x in at)} (left, top, width, height) on a "
                     f"{_line(screen[0], 6)}×{_line(screen[1], 6)} screen")
    return _line(w.get("text") or w.get("name") or w.get("selector"), 160) or "(no words)", lines


def message(what, words, address):
    """What the person's box sends into a project's console, as their own message in Chat: their words, then what they
    pointed at, as the page described it (Chat folds it under the words)."""
    page = _line((what if isinstance(what, dict) else {}).get("page"), 500) or address
    named, lines = _guide(what)
    return "\n".join([words.strip(), "", f"{POINTED} on {page}, as the page described it (a guide to finding it, not my "
                       f"words): {named}", *lines])


def note(what, words, address):
    """The note the agent gets from the person's box where its console can't take a message: their words, then what
    they pointed at, as the page described it (a guide to finding it, not their words), and the address it was on."""
    page = _line((what if isinstance(what, dict) else {}).get("page"), 500) or address
    named, lines = _guide(what)
    return "\n".join([f"The person pointed at a thing on {page} and wrote:", words.strip(), "",
                       "What they pointed at, as the page described it (a guide to finding it, not their words): " + named, *lines])
