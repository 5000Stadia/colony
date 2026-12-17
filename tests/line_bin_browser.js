// R212: the bin on each row of the line, at phone width, against a made-up line of twelve kept by the routes below as
// the board would keep it (a clearing takes its keys out, its Undo brings back exactly those).
const {chromium} = require('/opt/colony-test-playwright');
const assert = require('node:assert/strict'), fs = require('node:fs');
(async () => {
  const browser = await chromium.launch({executablePath:'/opt/colony-test-chrome/chrome',headless:true,args:['--no-sandbox','--disable-dev-shm-usage']});
  const page = await browser.newPage({viewport:{width:390,height:844},isMobile:true,hasTouch:true});
  page.setDefaultTimeout(7000); const base=process.argv[2], errors=[];
  page.on('pageerror', e=>errors.push(String(e)));
  await page.addInitScript(() => {
    HTMLMediaElement.prototype.play=function(){return Promise.resolve();};
    HTMLMediaElement.prototype.pause=function(){};
    Object.defineProperty(window,'speechSynthesis',{value:Object.assign(new EventTarget(),{
      getVoices:()=>[],speak(u){if(u.onstart)u.onstart();},cancel(){},pause(){},resume(){}})});
  });
  const said=['Moved the seedlings to the south bed and watered them twice.','The frost list is ready.',
    'Three of the tomato plants show yellow leaves; I wrote down what to try first.','Opening hours stay the same on Sundays.',
    'Done.','The order for compost went out this morning, with the delivery set for Friday afternoon.',
    'I checked the greenhouse thermometer against the spare one.','Prices on the board are updated.',
    'The herb shelf is restocked and labelled, and the old labels are in the drawer.','Watering schedule for the week is in the notes.',
    'Two questions came in about the basil.','All twelve trays are planted.'];
  const at=(n)=>new Date(Date.UTC(2026,10,30,9,n)).toISOString();
  let line=said.map((w,n)=>({p:String(n%2),t:'T'+n,w,at:at(n),b:[['k'+n,at(n)]]}));
  const held={}, posts=[], unclears=[]; let clears=0;
  const projects={'0':{name:'plants',href:'/fixture/reading-chat'},'1':{name:'shop',href:'/fixture/reading-other'}};
  await page.route('**/chat/line?**',r=>r.fulfill({contentType:'application/json',
    body:JSON.stringify({line,projects,total:line.length,ready:false,since:'2026-11-01T00:00:00Z'})}));
  await page.route('**/chat/feed?**',r=>r.fulfill({status:304,body:''}));
  await page.route('**/chat/text?**',r=>{const ks=new URL(r.request().url()).searchParams.get('k').split(',');
    return r.fulfill({contentType:'application/json',body:JSON.stringify({blocks:ks.map(k=>({k,at:at(0),text:'Words of '+k+'.'}))})});});
  await page.route('**/chat/heard',r=>{const f=new URLSearchParams(r.request().postData()), how=f.get('how'), byP=JSON.parse(f.get('keys'));
    posts.push({how,byP}); if(how!=='cleared')return r.fulfill({contentType:'application/json',body:'{}'});
    const ks=new Set(Object.values(byP).flat()), id='c'+(++clears);
    held[id]=line.filter(x=>x.b.some(([k])=>ks.has(k))); line=line.filter(x=>!x.b.some(([k])=>ks.has(k)));
    return r.fulfill({contentType:'application/json',body:JSON.stringify({clear:id,marked:byP})});});
  await page.route('**/chat/unclear',r=>{const id=new URLSearchParams(r.request().postData()).get('clear'); unclears.push(id);
    const back=held[id]||[]; line=line.concat(back).sort((a,b)=>a.at<b.at?-1:1); delete held[id];
    return r.fulfill({contentType:'application/json',body:JSON.stringify({back:back.length})});});
  const shot=async name=>{const dir=process.env.COLONY_TEST_ARTIFACTS;if(dir){fs.mkdirSync(dir,{recursive:true});await page.screenshot({path:dir+'/'+name+'.png'});}};
  const rows=page.locator('.cpmain .cprows li'), words=()=>page.locator('.cpmain .cprows li .cpwords').allTextContents();
  const count=async n=>{await page.waitForFunction(n=>document.querySelectorAll('.cpmain .cprows li').length===n,n);};
  const pill=()=>page.locator('.cpcount').textContent();
  const reading=()=>page.evaluate(()=>colonyPlayer.state().reading);
  const poke=async()=>{await page.waitForTimeout(1100);await Promise.all([page.waitForResponse(r=>r.url().includes('/chat/line?')),page.evaluate(()=>colonyPlayer.poke())]);};
  const box=l=>l.boundingBox();
  try{
    await page.goto(base+'/fixture/reading-manual');await page.waitForFunction(()=>window.colonyPlayer&&document.querySelector('.cppill'));
    await page.waitForFunction(()=>document.querySelector('.cpcount').textContent==='12');
    await page.locator('.cppill').click();await count(12);
    // Every row keeps its preview between the time and the Play, Queue and Bin controls.
    assert.equal(await page.locator('.cpmain .cprows li .cpbin').count(),12);
    for(let i=0;i<12;i++){
      const row=rows.nth(i), b=await box(row.locator('.cpbin')), w=await box(row.locator('.cpwords'));
      const time=await box(row.locator('.cpat')), actions=await box(row.locator('.cpreplyacts'));
      assert(b.height>=40&&b.width>=40,'a 40px bin');assert(b.x+b.width<=390,'the bin on screen');
      assert(time.x+time.width<=w.x&&w.x+w.width<=actions.x&&actions.x+actions.width<=b.x,'the row does not overlap');
      assert(w.width>=125,'the preview keeps its room alongside Play and Queue: '+w.width);
    }
    assert.equal(await rows.first().locator('.cpbin').getAttribute('aria-label'),'Take this reply out of the line');
    assert.equal(await page.locator('.cpdocrows .cpbin, .cpheardrows .cpbin').count(),0,'the line\'s rows alone');
    await shot('r212-line-bin');
    // the first row's bin takes that reply out at once, as a clearing of its own, and the count on the pill follows
    await rows.first().locator('.cpbin').click();await count(11);
    assert.deepEqual(posts.at(-1),{how:'cleared',byP:{'0':['k0']}});
    assert.equal(await page.locator('.cpundo span').textContent(),'Cleared 1 reply');assert.equal(await pill(),'11');
    assert.equal(await reading(),null,'the bin plays nothing');
    await page.locator('.cpundobtn').click();await count(12);assert.deepEqual(unclears,['c1']);
    await page.waitForFunction(()=>document.querySelector('.cpcount').textContent==='12');
    // any other row's opens two choices in the row, counted then; nothing plays
    const eighth=rows.nth(7);await eighth.locator('.cpbin').click();
    await page.waitForFunction(()=>document.querySelectorAll('.cpmain .cprows li.cpask').length===1);
    assert.equal(await eighth.locator('.cpone').textContent(),'This one');
    assert.equal(await eighth.locator('.cprun').textContent(),'This and 7 before');
    assert.equal(await eighth.locator('.cpbin').getAttribute('aria-expanded'),'true');
    for(const c of ['.cpone','.cprun']){const b=await box(eighth.locator(c));assert(b.height>=40,'a 40px choice');assert(b.x>=0&&b.x+b.width<=390,'on screen');}
    const ew=await box(eighth.locator('.cpwords'));assert(ew.width>=60&&ew.x>=0,'the words still show, shorter: '+ew.width);
    const lineH=parseFloat(await eighth.locator('.cpwords').evaluate(e=>getComputedStyle(e).lineHeight));
    assert(ew.height<=2*lineH+1,'two lines at most');
    assert.equal(await reading(),null);await shot('r212-line-bin-choice');
    // the bin again puts the row back; a tap on another row only closes the choices
    await eighth.locator('.cpbin').click();assert.equal(await page.locator('li.cpask').count(),0);assert.equal(await page.locator('.cpchoose').count(),0);
    await eighth.locator('.cpbin').click();assert.equal(await page.locator('li.cpask').count(),1);
    await rows.nth(2).locator('.cpwords').click();assert.equal(await page.locator('li.cpask').count(),0);
    assert.equal(await reading(),null,'that tap played nothing');assert(await page.locator('.cpsheet').isVisible());
    // a tap elsewhere in the sheet closes them too
    await eighth.locator('.cpbin').click();await page.locator('.cpsheet').click({position:{x:380,y:8}});assert.equal(await page.locator('li.cpask').count(),0);
    // open, they survive a redraw of the same line (the last reply gained a part)
    await eighth.locator('.cpbin').click();await eighth.evaluate(li=>{li.dataset.old='1';});
    line.at(-1).b.push(['k11b',at(12)]);await poke();
    await page.waitForFunction(()=>!document.querySelector('.cpmain .cprows li[data-old]'),null,{timeout:12000});
    assert.equal(await page.locator('li.cpask').count(),1,'still open');assert.equal(await eighth.locator('.cprun').textContent(),'This and 7 before');
    // this and 7 before: eight out as one clearing, four left; Undo brings exactly those eight back
    await eighth.locator('.cprun').click();await count(4);
    assert.deepEqual(await words(),said.slice(8).map((w,n)=>(n%2?'shop ':'plants ')+w),'the newest four stay');
    const run=posts.at(-1);assert.equal(run.how,'cleared');
    assert.deepEqual(Object.values(run.byP).flat().sort(),['k0','k1','k2','k3','k4','k5','k6','k7']);
    assert.equal(await page.locator('.cpundo span').textContent(),'Cleared 8 replies');assert.equal(await pill(),'4');
    assert.equal(await reading(),null);
    await page.locator('.cpundobtn').click();await count(12);
    assert.deepEqual(unclears,['c1','c2'],'the undo of that clearing alone');
    assert.deepEqual((await words()).map(w=>w.replace(/^\S+ /,'')),said,'the eight back');
    await page.waitForFunction(()=>document.querySelector('.cpcount').textContent==='12');
    // open on a row that then leaves the line (heard elsewhere): the choices close
    await rows.nth(5).locator('.cpbin').click();assert.equal(await page.locator('li.cpask').count(),1);
    line=line.filter(x=>x.t!=='T5');await poke();await count(11);assert.equal(await page.locator('li.cpask').count(),0);
    assert.equal(await page.locator('.cpchoose').count(),0);
    // a row's own tap still plays it
    const id=await rows.nth(3).getAttribute('data-id');await rows.nth(3).locator('.cpwords').click();
    await page.waitForFunction(id=>(colonyPlayer.state().reading||{}).id===id,id);
    assert.deepEqual(errors,[]);
    console.log('PASS the line\'s bins: one at once, this one or a run, one Undo each, never playing, at phone width');
  }catch(e){console.error(e);process.exitCode=1;}finally{await browser.close();}
})();
