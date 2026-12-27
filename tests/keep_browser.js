const {chromium} = require('/opt/colony-test-playwright');
const assert = require('node:assert/strict'), fs = require('node:fs');
const [base, transcript] = process.argv.slice(2), shots = process.env.COLONY_TEST_ARTIFACTS;
(async () => {
  const browser = await chromium.launch({executablePath:'/opt/colony-test-chrome/chrome', args:['--no-sandbox','--disable-dev-shm-usage']});
  const errors = [];
  async function open(width, colorScheme, layout = 'workspace') {
    const phone = width < 700;
    const page = await browser.newPage({viewport:{width, height:phone ? 844 : 900}, colorScheme, isMobile:phone, hasTouch:phone});
    page.setDefaultTimeout(8000);
    page.on('pageerror', e => errors.push(String(e)));
    await page.addInitScript(l => localStorage.setItem('layout', l), layout);
    await page.goto(base + '/?p=0&view=chat');
    const button = i => page.locator('.turnacts .chatkeep').nth(i);
    const sheet = page.locator('.keepsheet'), titles = sheet.locator('.keeptitle');
    const tap = async b => {
      await b.evaluate(el => el.scrollIntoView({block:'center'}));
      await (phone ? b.tap() : b.click());
    };
    const start = async i => { await tap(button(i)); await sheet.waitFor(); };
    const cancel = () => sheet.getByText('Cancel').click();
    const shot = async name => {
      if (shots) {
        await page.waitForTimeout(350);
        await page.screenshot({path: shots + '/' + name + '-' + width + '-' + colorScheme + '.png'});
      }
    };
    await button(7).waitFor();
    return {page, button, sheet, titles, tap, start, cancel, shot};
  }
  try {
    for (const width of [390, 1440, 340]) for (const mode of width === 340 ? ['light'] : ['light', 'dark']) {
      const {page, button, sheet, titles, tap, start, cancel, shot} = await open(width, mode, width === 340 ? 'classic' : 'workspace');
      await start(0);
      assert.equal(await titles.count(), 12);
      assert.equal(await titles.first().inputValue(), 'Mint');
      assert.equal(await sheet.locator('.keepline').first().textContent(), 'Give it a pot of its own.');
      assert.equal(await sheet.locator(':checked').count(), 12);
      assert.equal(await sheet.locator('[aria-pressed=true]').count(), 0);
      await sheet.getByText('None').click();
      assert(await sheet.getByText('Keep 0').isDisabled());
      await sheet.getByText('All', {exact:true}).click();
      await sheet.locator('label').nth(1).click();
      await sheet.locator('.keepopen').first().click();
      assert.equal(await sheet.locator('.keepgo').textContent(), 'Keep 11');
      assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), 'no sideways scroll ' + width);
      if (width < 700) {
        const small = await page.locator('.chatkeep, .keepsheet :is(label, textarea, button), .turnacts button').evaluateAll(els =>
          els.filter(el => el.offsetWidth && (el.offsetWidth < 44 || el.offsetHeight < 44)).map(el => el.outerHTML));
        assert.deepEqual(small, []);
      }
      await shot('ideas');
      assert(await sheet.locator('.keepgo').evaluate(el => {
        const r = el.getBoundingClientRect();
        return document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2) === el;
      }), 'Keep is clear of floating controls at ' + width);
      await cancel();
      const mine = page.locator('.msg.you .chatkeep').first();
      if (width > 700) await mine.locator('..').hover();
      await tap(mine);
      assert.equal(await titles.first().inputValue(), 'Plan a herb garden.');
      await shot('mine');
      await cancel();
      if (width === 340) {
        await tap(mine);
        await sheet.getByText('Keep 1').tap();
        await page.locator('.keptline').getByText('Kept 1 on the Clipboard').waitFor();
        assert.equal(await mine.getAttribute('aria-pressed'), 'true');
        await tap(page.locator('.keptline button'));
        await page.locator('.keptline').waitFor({state:'detached'});
        await page.close(); continue;
      }

      await start(1);
      assert.equal(await titles.first().inputValue(), 'Plant after the last frost.');
      await cancel();
      await start(2);
      assert.equal(await titles.count(), 2, 'a nested list stays under its idea');
      assert.equal(await sheet.locator('.keepline').first().textContent(), 'Mint Dill');
      await shot('nested');
      await cancel();
      await start(3);
      assert.equal(await titles.first().inputValue(), "print('Mint')");
      await shot('code');
      await cancel();
      await start(4);
      assert.equal(await titles.first().inputValue(), 'Herb Pots Mint 2');
      await shot('table');
      await cancel();
      await start(5);
      assert.deepEqual(await titles.evaluateAll(els => els.map(el => el.value)), ['In spring','In summer']);
      await cancel();
      await start(6);
      assert.equal(await sheet.locator('.keeprow:visible').count(), 12);
      await sheet.getByText('9 more').click();
      assert.equal(await sheet.locator('.keeprow:visible').count(), 21);
      await cancel();
      await start(7);
      assert.equal(await titles.first().inputValue(), 'A quiet spot by the gate will give all the young plants');
      assert.equal(await sheet.locator('.keepline').textContent(), 'more shelter than the path.');
      await shot('paragraph');
      await cancel();
      if (width !== 390 || mode !== 'light') { await page.close(); continue; }
      await page.locator('.say').first().evaluate(el => {
        const t = el.querySelector('li').lastChild;
        const range = document.createRange(); range.selectNodeContents(t); const s = getSelection();
        s.removeAllRanges(); s.addRange(range);
      });
      await start(0);
      assert.equal(await titles.count(), 1, 'only the selection');
      assert.match(await titles.first().inputValue(), /pot of its own/);
      await cancel();
      await start(0);
      await titles.first().fill('Chocolate mint');
      await sheet.getByText('None').click();
      await sheet.locator('label').first().click();
      await sheet.locator('.keepopen').first().click();
      await sheet.locator('label').nth(1).click();
      await sheet.locator('.keeplist').evaluate(el => { el.scrollTop = 90; });
      const before = await sheet.boundingBox();
      fs.appendFileSync(transcript, JSON.stringify({type:'assistant', timestamp:'2026-10-24T10:08:00Z',
        message:{role:'assistant', content:[{type:'text', text:'One more idea for the path.'}]}}) + '\n');
      await page.locator('.say').getByText('One more idea for the path.').waitFor({timeout:15000});
      assert(Math.abs((await sheet.boundingBox()).y - before.y) < 2, 'refresh keeps the sheet in place');
      assert.equal(await sheet.locator('.keeplist').evaluate(el => el.scrollTop), 90);
      assert.equal(await titles.first().inputValue(), 'Chocolate mint');
      assert.equal(await sheet.locator('.keepopen').first().getAttribute('aria-pressed'), 'true');
      await page.route('**/clip/keep', r => r.fulfill({status:409, body:'Try again.'}), {times:1});
      await sheet.getByText('Keep 2').click();
      await sheet.getByText('Try again.').waitFor();
      assert.equal(await titles.first().inputValue(), 'Chocolate mint');
      const sent = page.waitForRequest('**/clip/keep');
      await sheet.getByText('Keep 2').click();
      const body = new URLSearchParams((await sent).postData());
      assert.equal(body.get('from'), await button(0).getAttribute('data-keep'));
      assert.deepEqual(JSON.parse(body.get('rows')), [
        {title:'Chocolate mint', line:'Give it a pot of its own.', open:true},
        {title:'Oregano', line:'Train it over the edge of a sunny bed.', open:false}]);
      const line = page.locator('.keptline');
      await line.getByText('Kept 2 on the Clipboard').waitFor();
      assert.equal(await line.locator('a').getAttribute('href'), '/?n=plants&view=workspace');
      await shot('kept');
      await page.reload();
      await line.waitFor();
      assert.equal(await button(0).getAttribute('aria-pressed'), 'true');
      await start(0);
      await sheet.getByText('Keep 12').click();
      await line.getByText('Kept 12 on the Clipboard').waitFor();
      await tap(line.last().getByText('Undo'));
      await line.getByText('Kept 12 on the Clipboard').waitFor({state:'detached'});
      assert.equal(await button(0).getAttribute('aria-pressed'), 'true', 'the first Keep still stands');
      await tap(line.getByText('Undo'));
      await line.waitFor({state:'detached'});
      assert.equal(await button(0).getAttribute('aria-pressed'), 'false');
      await page.close();
    }
    assert.deepEqual(errors, []);
  } finally { await browser.close(); }
})().catch(e => {console.error(e); process.exitCode = 1;});
