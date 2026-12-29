const {chromium} = require('/opt/colony-test-playwright');
const assert = require('node:assert/strict');
// A tap on Follow goes to the sentence being read, whatever else is going on: each case is a tap that once did nothing.
(async () => {
  const browser = await chromium.launch({executablePath: '/opt/colony-test-chrome/chrome', headless: true, args: ['--no-sandbox', '--disable-dev-shm-usage']});
  const base = process.argv[2], failed = [];
  const sentence = n => `Current sentence number ${n} follows the winding trail toward the distant lighthouse and its sheltered garden.`;
  const text = Array.from({length: 24}, (_, i) => `Paragraph ${i + 1} opens with a quiet walk beside the river and a patient look at the hills. ${sentence(i + 1)}`).join('\n\n');
  const open = async (path, {held = false, piece = 0} = {}) => {
    const page = await browser.newPage({viewport: {width: 390, height: 844}, isMobile: true, hasTouch: true}); page.setDefaultTimeout(7000);
    const asked = {chat: 0, slow: null};
    await page.addInitScript(({text, held, piece}) => {
      HTMLMediaElement.prototype.play = function () { return Promise.resolve(); }; HTMLMediaElement.prototype.pause = function () {};
      window.fixtureSaid = [];
      Object.defineProperty(window, 'speechSynthesis', {value: Object.assign(new EventTarget(), {getVoices: () => [],
        speak(u) { if (u.text) fixtureSaid.push(u); }, cancel() {}, pause() {}, resume() {}})});
      // an iPhone leaves the focus where it was when a button is tapped
      addEventListener('mousedown', ev => { if (ev.target.closest('.cpfollow')) ev.preventDefault(); }, true);
      if (sessionStorage.getItem('fixtureStarted')) return; sessionStorage.setItem('fixtureStarted', '1');
      const now = Date.now();
      localStorage.setItem('aloud', '1'); localStorage.setItem('automode', 'both'); localStorage.setItem('follow', 'false');
      localStorage.setItem('armed', String(now - 1000)); localStorage.setItem('alive', String(now));
      localStorage.setItem('linenow', JSON.stringify({N: {id: '0|A', p: '0', t: 'A', name: 'plants', href: '/fixture/reading-chat', kvoice: 'am_echo',
        kokoro: false, seat: held ? 'chat' : 'auto', tapped: held, named: false, j: 0, piece, blocks: [{k: 'long', text}]},
        S: held ? null : {want: ['0|A'], play: [], auto: [['0|A', now]], begun: ['0|A']}, sounding: !held, saved: now}));
    }, {text, held, piece});
    await page.route('**/chat/line?**', r => r.fulfill({contentType: 'application/json', body: JSON.stringify({line: [],
      projects: {'0': {name: 'plants', href: '/fixture/reading-chat'}}, total: 0, ready: false})}));
    await page.route('**/chat/feed?**', r => r.fulfill({status: 304, body: ''}));
    await page.route('**/fixture/reading-chat', async r => { asked.chat += 1; if (asked.slow) await asked.slow; await r.continue().catch(() => {}); });
    await page.goto(base + path);
    await page.waitForFunction(() => window.colonyPlayer && colonyPlayer.state().reading);
    return {page, asked, tap: () => page.locator('.cpbar .cpfollow').tap()};
  };
  const speak = (page, n) => page.evaluate(t => { const u = fixtureSaid.find(x => x.text.includes(t)); if (!u) throw new Error('not said: ' + t);
    u.onstart(); u.onboundary({charIndex: u.text.indexOf(t)}); }, sentence(n));
  // the sentence's glow, in sight and just under the bar at the top
  const at = async (page, why, want) => {
    await page.waitForURL('**/fixture/reading-chat');
    await page.waitForFunction(() => { const g = document.querySelector('.cpglow.on'), q = g && g.range && g.range.getBoundingClientRect(); return q && q.top >= 0 && q.bottom < 500; })
      .catch(() => { throw new Error(why + ': the sentence is not in sight'); });
    if (want) assert.equal(await page.evaluate(() => document.querySelector('.cpglow.on').range.toString()), want, why);
    assert.equal(await page.evaluate(() => colonyPlayer.following()), true, why);
  };
  const cases = {
    async 'a list left in focus in the message box'() {
      const {page, tap} = await open('/fixture/reading-manual'); await page.waitForFunction(() => fixtureSaid.length > 1); await speak(page, 12);
      await page.evaluate(() => document.querySelector('#gc select').focus()); await tap(); await at(page, 'list', sentence(12));
    },
    async 'unsent words: said, and the second tap goes'() {
      const {page, tap} = await open('/fixture/reading-manual'); await page.waitForFunction(() => fixtureSaid.length > 1); await speak(page, 12);
      await page.evaluate(() => { document.querySelector('main').insertAdjacentHTML('beforeend', "<textarea id='typed'></textarea>"); document.getElementById('typed').value = 'half an answer'; });
      await tap(); await page.getByText('Tap again to leave it.').waitFor(); assert(page.url().endsWith('/fixture/reading-manual'), 'the first tap keeps the words');
      await tap(); await at(page, 'words', sentence(12));
    },
    async 'held, on a page opened since'() {
      const {page, tap} = await open('/fixture/reading-manual', {held: true, piece: 12});
      assert.equal(await page.evaluate(() => colonyPlayer.state().playing), false); await tap(); await at(page, 'held');
      const got = await page.evaluate(() => ({glow: document.querySelector('.cpglow.on').range.toString(), top: document.querySelector('[data-k=long]').getBoundingClientRect().top}));
      assert(got.top < -300 && !got.glow.startsWith('Paragraph 1 '), 'where it was held, not the start of the reply: ' + JSON.stringify(got));
    },
    async 'taps while the page is on its way: one load'() {
      const {page, asked, tap} = await open('/fixture/reading-manual'); await page.waitForFunction(() => fixtureSaid.length > 1); await speak(page, 12);
      let release; asked.slow = new Promise(ok => { release = ok; });
      await tap(); await page.waitForTimeout(150); await tap(); await page.waitForTimeout(150); await tap(); release();
      await at(page, 'taps', sentence(12)); assert.equal(asked.chat, 1, 'a tap does not begin the load again');
    },
    async 'a finger moved just before the tap'() {
      const {page, tap} = await open('/fixture/reading-chat'); await page.waitForFunction(() => fixtureSaid.length > 1); await speak(page, 12);
      await page.evaluate(() => scrollTo(0, 0)); const cdp = await page.context().newCDPSession(page);
      await cdp.send('Input.dispatchTouchEvent', {type: 'touchStart', touchPoints: [{x: 180, y: 300}]});
      for (const y of [330, 370, 420]) await cdp.send('Input.dispatchTouchEvent', {type: 'touchMove', touchPoints: [{x: 180, y}]});
      await cdp.send('Input.dispatchTouchEvent', {type: 'touchEnd', touchPoints: []});
      await tap(); await at(page, 'finger', sentence(12));
    },
  };
  await Promise.all(Object.entries(cases).map(async ([name, run]) => { try { await run(); } catch (e) { failed.push(name + ': ' + String(e.message || e).split('\n').slice(0, 3).join(' ')); } }));
  await browser.close();
  if (failed.length) { console.error('FAILED ' + failed.length + ' of ' + Object.keys(cases).length + '\n' + failed.join('\n')); process.exitCode = 1; return; }
  console.log('PASS a tap on Follow always goes to the sentence being read');
})().catch(e => { console.error(e); process.exitCode = 1; });
