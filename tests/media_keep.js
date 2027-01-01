// A PDF in Chat, saved and printed: two buttons under it on a computer; on a phone that shares files, one, by its sheet.
const {chromium} = require('/opt/colony-test-playwright');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const base = process.argv[2], artifacts = process.env.COLONY_TEST_ARTIFACTS;
(async () => {
  const browser = await chromium.launch({executablePath: '/opt/colony-test-chrome/chrome', headless: true, args: ['--no-sandbox', '--disable-dev-shm-usage']});
  const errors = [], shot = async (page, name) => { if (artifacts) { fs.mkdirSync(artifacts, {recursive: true}); await page.screenshot({path: `${artifacts}/${name}.png`}); } };
  const open = async (options, script) => {
    const page = await browser.newPage(options); page.on('pageerror', (error) => errors.push(String(error)));
    if (script) await page.addInitScript(script);
    await page.goto(base + '/media-fixture'); await page.locator('.media-keep').scrollIntoViewIfNeeded(); return page;
  };
  try {
    const desk = await open({viewport: {width: 1280, height: 900}, acceptDownloads: true}, () => {
      // Without a window, Chrome 156 and later crash any page that prints a PDF: the call is counted here, not made.
      const frame = Object.getOwnPropertyDescriptor(HTMLIFrameElement.prototype, 'contentWindow').get; window.calls = 0;
      Object.defineProperty(HTMLIFrameElement.prototype, 'contentWindow', {get() {
        return this.className === 'media-printing' ? {focus() {}, print() { window.calls++; }} : frame.call(this); }});
      window.printed = []; window.open = () => null;
      const append = Element.prototype.append;
      Element.prototype.append = function (...nodes) { append.apply(this, nodes);
        for (const n of nodes) if (n.className === 'media-printing') fetch(n.src).then((r) => r.blob()).then((b) => window.printed.push({type: b.type, size: b.size})); };
    });
    assert.equal(await desk.locator('.media-keep .media-share').isVisible(), false);
    const pending = desk.waitForEvent('download'); await desk.locator('.media-keep .media-save').click();
    assert.equal((await pending).suggestedFilename(), 'three-pages.pdf');
    await desk.locator('.media-keep .media-print').click();
    await desk.waitForFunction(() => window.printed.length === 1);
    const [paper] = await desk.evaluate(() => window.printed);
    assert.equal(paper.type, 'application/pdf'); assert(paper.size > 500, 'the file itself is printed');
    await desk.waitForFunction(() => document.querySelector('.media-keep .media-print').textContent === 'Print');
    await desk.waitForFunction(() => window.calls === 1);
    await shot(desk, 'keep-1280');
    await desk.locator('[data-media=pdf] .media-expand').click();
    assert(await desk.locator('.media-tools .media-print').isVisible()); await desk.locator('.media-tools .media-print').click();
    await desk.waitForFunction(() => window.printed.length === 2);
    assert.equal(await desk.evaluate(() => document.querySelectorAll('.media-printing').length), 1, 'one frame at a time');
    await desk.waitForFunction(() => window.calls === 2);
    await desk.locator('.media-close').click();
    await desk.locator('[data-media=image] .media-expand').click();
    assert.equal(await desk.locator('.media-tools .media-print').isVisible(), false, 'a picture is as it was');
    const phone = {viewport: {width: 390, height: 844}, isMobile: true, hasTouch: true};
    const shares = await open(phone, () => {
      window.shared = []; window.late = true;
      navigator.canShare = () => true;
      navigator.share = async ({files}) => { if (window.late) { window.late = false; throw new DOMException('late', 'NotAllowedError'); }
        window.shared.push({name: files[0].name, type: files[0].type, size: files[0].size}); };
    });
    const button = shares.locator('.media-keep .media-share');
    assert(await button.isVisible()); assert((await button.boundingBox()).height >= 44);
    for (const other of ['.media-save', '.media-print']) assert.equal(await shares.locator('.media-keep ' + other).isVisible(), false);
    await shot(shares, 'keep-390');
    await button.click(); await shares.waitForFunction(() => document.querySelector('.media-keep .media-share').textContent.startsWith('Ready'));
    await button.click(); await shares.waitForFunction(() => window.shared.length === 1);
    const [file] = await shares.evaluate(() => window.shared);
    assert.equal(file.name, 'three-pages.pdf'); assert.equal(file.type, 'application/pdf'); assert(file.size > 500);
    assert.equal(await button.textContent(), 'Save or print');
    assert(await shares.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    await shares.locator('[data-media=pdf] .media-expand').click();
    await shares.locator('.media-tools .media-share').click(); await shares.waitForFunction(() => window.shared.length === 2);
    assert.equal(await shares.locator('.media-tools .media-download').isVisible(), false);
    await shot(shares, 'keep-viewer-390');
    // The page a link to a PDF opens (KidsRPG's report): the same button, in view before any scrolling
    await shares.goto(base + '/open?n=plants&f=three-pages.pdf&viewer=1');
    const top = await shares.locator('.reader .media-share').boundingBox(); assert(top.y + top.height < 500, 'saving is in view at once');
    await shares.waitForSelector('.reader canvas'); await shot(shares, 'keep-page-390');
    const plain = await open(phone, () => { navigator.canShare = undefined; });
    assert(await plain.locator('.media-keep .media-save').isVisible(), 'a phone that cannot share still downloads');
    assert.deepEqual(errors, []);
    console.log('PASS a PDF in Chat saves and prints');
  } finally { await browser.close(); }
})().catch((error) => { console.error(error); process.exitCode = 1; });
