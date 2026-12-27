const {chromium} = require('/opt/colony-test-playwright');
const assert = require('node:assert/strict'), fs = require('node:fs');
// Every act on the Workspace, as on a phone, in both layouts; then a file beside the list on a computer.
(async () => {
  const browser = await chromium.launch({executablePath: '/opt/colony-test-chrome/chrome', headless: true, args: ['--no-sandbox', '--disable-dev-shm-usage']});
  const base = process.argv[2], root = process.argv[3], errors = [], N = base + '/?n=plants&view=';
  const open = async (width, layout) => {
    const page = await (await browser.newContext({viewport: {width, height: 844}, isMobile: width < 700, hasTouch: width < 700})).newPage();
    page.setDefaultTimeout(7000); page.on('pageerror', (e) => errors.push(e.message));
    await page.addInitScript((l) => { try { localStorage.setItem('layout', l); } catch (e) {} }, layout);
    return page;
  };
  const stored = () => JSON.parse(fs.readFileSync(root + '/.board/clipboard.json', 'utf8'));
  const news = (page, words) => page.locator('.clipnews', {hasText: words}).first().waitFor();
  try {
    const page = await open(390, 'workspace');
    // the bar, and the way to the Overview
    await page.goto(N + 'chat');
    assert.deepEqual(await page.locator('.ws-dock > *').evaluateAll((x) => x.map((a) => a.firstChild.nextSibling.textContent.trim())), ['Workspace', 'Chat', 'Roadmap', 'More', 'Player']);
    await page.locator('.ws-dock .ws-workspace').tap(); await page.waitForURL('**view=workspace');
    assert.equal(await page.locator('.ws-dock [aria-current]').innerText(), 'Workspace');
    await page.locator('.ws-more').tap();
    assert.deepEqual(await page.locator('.thumbfan .thumbgo:visible .thumbsay').allInnerTexts(), ['Overview', 'Console', 'Apps', 'Project settings']);
    await page.locator('.thumbfan .ws-heading button').tap();
    await page.locator('h1 .project-open').tap(); await page.waitForURL('**view=overview'); await page.goBack();
    // an item named in the address opens, and its folded group with it
    await page.goto(N + 'workspace#C3');
    assert.equal(await page.locator('#C3').evaluate((d) => d.open && d.closest('.clipfold').open), true);
    await page.goto('about:blank'); await page.goto(N + 'workspace#C1');
    const row = page.locator('#C1');
    // words typed live through a failure, a refresh of the side, and a reload
    await row.locator('[data-open=direction]').tap();
    const steer = row.locator('[data-panel=direction] textarea');
    await steer.fill('Keep it to one page');
    await page.route('**/clip', (r) => r.abort());
    await row.locator('[data-panel=direction] button', {hasText: /^Save$/}).tap();
    await row.locator('[data-panel=direction] .clipfault', {hasText: 'still here'}).waitFor();
    await page.unroute('**/clip');
    assert.equal(await steer.inputValue(), 'Keep it to one page');
    await row.locator('form:has([value=comment]) textarea').fill('Is it the only way?');
    await page.reload();
    assert.equal(await row.locator('form:has([value=comment]) textarea').inputValue(), 'Is it the only way?');
    assert.equal(await steer.inputValue(), 'Keep it to one page', 'typed in a panel, it is open again with its words');
    await row.locator('[data-panel=direction] button', {hasText: /^Save$/}).tap(); await news(page, 'on its next turn');
    assert.equal(await row.evaluate((d) => d.open), true, 'the row stays open');
    assert.equal(await row.locator('.clipdir').innerText(), 'Your direction \nKeep it to one page'.replace(' \n', '\n'));
    assert.equal(await row.locator('form:has([value=comment]) textarea').inputValue(), 'Is it the only way?', 'what is typed elsewhere stays');
    // the agent changes something: the page takes it by itself, the words still there; never under the person's typing
    const store = stored(); store.items.find((i) => i.id === 'C2').title = 'Photos of the lot'; 
    await page.evaluate(() => document.activeElement.blur());
    fs.writeFileSync(root + '/.board/clipboard.json', JSON.stringify(store));
    await page.locator('#C2 .cliptitle', {hasText: 'Photos of the lot'}).waitFor({timeout: 15000});
    assert.equal(await row.locator('form:has([value=comment]) textarea').inputValue(), 'Is it the only way?');
    await row.locator('form:has([value=comment]) button', {hasText: 'tell it now'}).tap(); await news(page, 'now.');
    assert.equal(stored().items.find((i) => i.id === 'C1').comments[0].text, 'Is it the only way?');
    assert.equal(await row.locator('form:has([value=comment]) textarea').inputValue(), '');
    // edit, and cancelled
    await row.locator('[data-open=edit]').tap(); await row.locator('[name=title]').fill('A second meter');
    await row.locator('[data-panel=edit] [data-cancel]').tap(); assert.equal(await row.locator('[data-panel=edit]').isHidden(), true);
    await row.locator('[data-open=edit]').tap(); assert.equal(await row.locator('[name=title]').inputValue(), 'Second water meter');
    await row.locator('[name=title]').fill('A second meter'); await row.locator('[data-panel=edit] button', {hasText: /^Save$/}).tap();
    await row.locator('.cliptitle', {hasText: 'A second meter'}).waitFor();
    // hidden, and taken back; an idea, and open again; archived, and taken back
    await row.locator('[data-act=hide]').tap(); await news(page, 'Hidden.'); await page.locator('.clipnews button').first().tap(); await news(page, 'Back in your list');
    await row.locator('[data-act=later]').tap(); await news(page, 'among the ideas'); await page.locator('.clipnews button').first().tap(); await news(page, 'In progress now');
    await row.locator('[data-open=archive]').tap(); await row.locator('[data-panel=archive] textarea').fill('Done'); await row.locator('[data-panel=archive] button.p').tap();
    await news(page, 'Archived.'); assert.equal(await row.count(), 0); await page.locator('.clipnews button').first().tap(); await row.waitFor();
    // an answer, with words in the box
    await page.locator('#C4 > summary').tap(); await page.locator('#C4 form:has([value=answer]) [name=text]').fill('the near one');
    await page.locator('#C4 [name=option]', {hasText: 'One'}).tap(); await page.locator('.clipgroup.needs').waitFor({state: 'detached'});
    // added
    await page.locator('.wsadd').tap(); await page.locator('.clipadd [name=title]').fill('Rain barrels'); await page.locator('.clipadd .cliptick').tap();
    await page.locator('.clipadd button.p').tap(); await page.locator('.clipadd').waitFor({state: 'hidden'}); await page.locator('[data-k=clip-ideas]').waitFor();
    // the Library: found as typed, across what was shown and the Archive
    await page.locator('.wsswitch a', {hasText: 'Library'}).tap(); await page.waitForURL('**view=library');
    await page.locator('.wsfind').fill('BED map'); await page.locator('.wshit', {hasText: 'The bed map'}).waitFor();
    assert.equal(await page.locator('.pin:visible').count(), 0);
    await page.locator('.wsfind').fill('zebra'); assert.equal(await page.locator('.wsnone').isVisible(), true);
    await page.locator('.wsfind').fill(''); assert.equal(await page.locator('.pin:visible').count(), 2);
    await page.locator('.pin', {hasText: 'Prices'}).locator('.pinmore summary').tap(); await page.getByRole('button', {name: 'Keep at the top'}).locator('visible=true').tap();
    await page.locator('.libtop', {hasText: 'Prices'}).waitFor();
    await page.locator('.wsshown').tap(); await page.waitForURL('**view=showcase'); await page.locator('.wsback a').tap(); await page.waitForURL('**view=library');
    // nothing runs off the side, in either layout, down to 340
    for (const layout of ['workspace', 'classic']) {
      const small = await open(340, layout);
      for (const view of ['workspace#C1', 'library', 'showcase', 'archive']) {
        await small.goto('about:blank'); await small.goto(N + view);
        assert.equal(await small.evaluate(() => document.documentElement.scrollWidth), 340, layout + ' ' + view);
      }
    }
    // on a computer the file stands beside the list; the list and what is typed stay
    const wide = await open(1300, 'workspace');
    await wide.goto(N + 'workspace#C1'); await wide.locator('#C1 .clipfile').click();
    const file = wide.frameLocator('.wspane iframe'); await file.getByText('Beans first.').waitFor();
    assert.equal(await file.locator('nav, #cplayer').count(), 0); assert.equal(await file.locator('.readtop .back').isHidden(), true);
    assert.equal(new URL(wide.url()).searchParams.get('view'), 'workspace');
    assert(!(await wide.locator('.wswhole').getAttribute('href')).includes('side=1'));
    const whole = () => wide.locator('.wslist').evaluate((x) => x.offsetWidth);
    assert(await whole() <= 400); await wide.locator('.wsshut').click(); assert.equal(await wide.locator('.wspane').isVisible(), false);
    assert(await whole() > 700, 'with no file open the list has the whole width');
    await wide.setViewportSize({width: 900, height: 800}); await wide.locator('#C1 .clipfile').click(); await wide.waitForURL('**/open?**');
    assert.deepEqual(errors, []);
    console.log('PASS the Workspace');
  } finally { await browser.close(); }
})().catch((e) => { console.error(e); process.exit(1); });
