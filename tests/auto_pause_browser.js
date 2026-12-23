const {chromium} = require('/opt/colony-test-playwright');
const assert = require('node:assert/strict'), fs = require('node:fs');
(async () => {
  const browser = await chromium.launch({executablePath:'/opt/colony-test-chrome/chrome',headless:true,args:['--no-sandbox','--disable-dev-shm-usage']});
  const page = await browser.newPage({viewport:{width:390,height:844},isMobile:true,hasTouch:true});
  const base=process.argv[2], errors=[];let line=[],heard=[];page.setDefaultTimeout(7000);
  page.on('pageerror',e=>errors.push(String(e)));
  await page.clock.install({time:new Date('2026-10-30T18:00:00Z')});
  await page.addInitScript(()=>{
    window.fixtureSaid=[];
    HTMLMediaElement.prototype.play=function(){return Promise.resolve();};HTMLMediaElement.prototype.pause=function(){};
    Object.defineProperty(window,'speechSynthesis',{value:Object.assign(new EventTarget(),{
      getVoices:()=>[],speak(u){if(u.text)fixtureSaid.push(u);if(u.onstart)u.onstart();},cancel(){},pause(){},resume(){}})});
    if(!sessionStorage.getItem('autoPauseStarted')){
      sessionStorage.setItem('autoPauseStarted','1');localStorage.setItem('aloud','1');localStorage.setItem('automode','audio');
      localStorage.setItem('armed',JSON.stringify(Date.now()-1000));localStorage.setItem('alive',JSON.stringify(Date.now()));
    }
  });
  let statusSince='';
  await page.route('**/chat/auto-status',async r=>{
    statusSince=new URLSearchParams(r.request().postData()).get('on')==='1'?await page.evaluate(()=>new Date().toISOString()):'';
    await r.fulfill({json:{statusSince}});
  });
  await page.route('**/chat/line?**',r=>r.fulfill({contentType:'application/json',body:JSON.stringify({line,heard,statusSince,
    projects:{'0':{name:'plants',href:'/fixture/reading-chat'}},total:line.length,ready:false})}));
  await page.route('**/chat/text?**',r=>{
    const params=new URL(r.request().url()).searchParams,keys=(params.get('k')||params.get('t')).split(',');
    return r.fulfill({contentType:'application/json',body:JSON.stringify({blocks:keys.map(k=>({k,text:`Queued ${k}. All done.`}))})});
  });
  await page.route('**/chat/feed?**',r=>r.fulfill({status:304,body:''}));
  await page.route('**/chat/heard',r=>r.fulfill({contentType:'application/json',body:'{}'}));
  const pause=page.getByRole('button',{name:'Pause Auto',exact:true}),resume=page.getByRole('button',{name:'Resume Auto',exact:true});
  const openMenu=async()=>{
    if(await page.locator('.cpsheet').isVisible())return;
    await page.locator('.cppill').click();
    if(!await page.locator('.cpsheet').isVisible())await page.locator('.cppill').click(); // The first phone tap may unlock audio.
    await page.locator('.cpsheet').waitFor();
  };
  const closeMenu=async()=>{if(await page.locator('.cpsheet').isVisible())await page.locator('.cpgrab').click();};
  const menuButton=async(button,label)=>{
    const target=await button.boundingBox(),menu=await page.locator('.cpmain').boundingBox();
    assert(target.height>=48&&target.width>=menu.width-2,'Auto pause/resume is a large full-width menu action');
    assert.equal((await button.textContent()).trim(),label,'the menu action has a visible text label');
    assert.equal(await button.locator('svg').count(),1,'the menu action also has a transport icon');
  };
  const queued=()=>page.evaluate(()=>({auto:colonyPlayer.auto(),held:colonyPlayer.autoPaused(),mode:colonyPlayer.mode(),
    waiting:colonyPlayer.state().waiting,reading:colonyPlayer.state().reading,sounds:fixtureSaid.length}));
  // at rest the pill shows by itself: the follow button beside it went with the front page's change (R200)
  const layout=async()=>{
    const pill=await page.locator('.cppill').boundingBox();
    assert(pill&&pill.width>0,'the pill shows at rest');assert.equal(await page.locator('.cpfollowidle').count(),0);
  };
  try{
    await page.goto(base+'/fixture/reading-chat');await page.locator('.cppill').waitFor();await openMenu();await menuButton(pause,'Pause Auto');
    await pause.click();assert.equal(await page.evaluate(()=>JSON.parse(localStorage.getItem('autopaused'))),true);
    await closeMenu();
    const at=await page.evaluate(()=>new Date(Date.now()).toISOString());
    line=['alpha','beta'].map(t=>({p:'0',t,at,w:`Queued ${t}.`,b:[[t,at]]}));
    await page.clock.fastForward(4100);await page.waitForFunction(()=>colonyPlayer.state().waiting===2);
    assert.deepEqual(await queued(),{auto:true,held:true,mode:'audio',waiting:2,reading:null,sounds:0});
    assert.equal(await page.locator('.cppill.autopaused .cpcount').textContent(),'2');
    assert.match(await page.locator('.cppill').getAttribute('aria-label'), /2 replies waiting, Auto paused/);
    await page.touchscreen.tap(200,180);await page.goto(base+'/fixture/reading-manual');
    await page.getByRole('heading',{name:'Manual page'}).click();await page.clock.fastForward(4100);
    await page.waitForFunction(()=>colonyPlayer.state().waiting===2);
    assert.deepEqual(await queued(),{auto:true,held:true,mode:'audio',waiting:2,reading:null,sounds:0},'navigation and unrelated taps keep Auto paused');
    // A deliberate reply Play still works, including its ordinary bar pause, while future Auto remains held.
    await page.evaluate(()=>colonyPlayer.read({key:'0',name:'plants',href:'/fixture/reading-chat',kokoro:false},[
      {t:'manual',k:'part1',text:'First part. Another sentence.'}
    ]));
    await page.waitForFunction(()=>colonyPlayer.state().playing);assert.equal(await page.locator('.cpautohold').isVisible(),false,'the active bar keeps its ordinary controls');
    await page.getByRole('button',{name:'Pause',exact:true}).click();assert.equal(await page.evaluate(()=>colonyPlayer.state().paused),true);
    await page.getByRole('button',{name:'Play',exact:true}).click();assert.equal(await page.evaluate(()=>colonyPlayer.autoPaused()),true);
    await page.evaluate(()=>fixtureSaid.findLast(u=>u.text.includes('First part')).onend());
    await page.waitForFunction(()=>!colonyPlayer.state().reading);await page.locator('.cppill').waitFor();await layout();
    await page.reload();await page.locator('.cppill').waitFor();await page.waitForFunction(()=>colonyPlayer.state().waiting===2);
    assert.deepEqual(await queued(),{auto:true,held:true,mode:'audio',waiting:2,reading:null,sounds:0},'pause and queue survive reload');
    const beforeWait=await queued();
    await page.clock.fastForward(2*3600e3+1);await page.getByRole('heading',{name:'Manual page'}).click();
    assert.equal((await queued()).sounds, beforeWait.sounds, 'a long pause never starts the queued replies');
    await layout();
    await openMenu();assert.equal(await page.locator('.cpsheet').isVisible(),true,'paused pill opens the queue');await menuButton(resume,'Resume Auto');
    assert.equal(await page.locator('.cpmain .cprows li').count(),2);assert.equal(await page.evaluate(()=>colonyPlayer.autoPaused()),true);
    if(process.env.COLONY_TEST_ARTIFACTS){fs.mkdirSync(process.env.COLONY_TEST_ARTIFACTS,{recursive:true});await page.screenshot({path:process.env.COLONY_TEST_ARTIFACTS+'/auto-paused-390.png'});}
    await resume.click();await closeMenu();
    await page.waitForFunction(()=>colonyPlayer.state().reading?.k==='alpha');
    assert.equal(await page.evaluate(()=>colonyPlayer.autoPaused()),false);assert.equal(await page.evaluate(()=>colonyPlayer.auto()),true);
    await page.evaluate(()=>fixtureSaid.findLast(u=>u.text.includes('Queued alpha')).onend());
    await page.waitForFunction(()=>colonyPlayer.state().reading?.k==='beta');
    await page.evaluate(()=>fixtureSaid.findLast(u=>u.text.includes('Queued beta')).onend());
    await page.waitForFunction(()=>!colonyPlayer.state().reading);await openMenu();
    const status=page.locator('.cpstatus'),toggle=page.locator('label:has(.cpstatus)');
    assert.equal(await status.isChecked(),false);
    const add=async(...turns)=>{
      const time=await page.evaluate(()=>new Date().toISOString());
      line.push(...turns.map(t=>({p:'0',t,at:time,w:t,b:[[t,time]]})));
      await page.clock.fastForward(4100);
    };
    line=[];
    await add('notice-roadmap-old','reply');
    await page.waitForFunction(()=>colonyPlayer.state().reading?.k==='reply');
    await page.evaluate(()=>fixtureSaid.findLast(u=>u.text.includes('Queued reply')).onend());
    await page.waitForFunction(()=>!colonyPlayer.state().reading);
    line=line.filter(x=>x.t!=='reply');
    await openMenu();await toggle.tap();await page.waitForFunction(()=>!document.querySelector('.cpstatus').disabled);
    await page.reload();await page.locator('.cppill').waitFor();await openMenu();
    await page.waitForFunction(()=>document.querySelector('.cpstatus').checked);
    assert.equal((await queued()).reading,null,'enabling does not play earlier notices');
    await add('notice-library-new');
    await page.waitForFunction(()=>colonyPlayer.state().reading?.k==='notice-library-new');
    await page.evaluate(()=>fixtureSaid.findLast(u=>u.text.includes('Queued notice-library-new')).onend());
    await page.waitForFunction(()=>!colonyPlayer.state().reading);
    line=[];
    await openMenu();await pause.click();await add('notice-showcase-waiting','after');
    await page.waitForFunction(()=>colonyPlayer.state().want.includes('0|notice-showcase-waiting'));
    await toggle.tap();await page.waitForFunction(()=>!document.querySelector('.cpstatus').disabled);
    assert.equal(await status.isChecked(),false);
    await resume.click();
    await page.waitForFunction(()=>colonyPlayer.state().reading?.k==='after');
    await page.evaluate(()=>fixtureSaid.findLast(u=>u.text.includes('Queued after')).onend());
    await page.waitForFunction(()=>!colonyPlayer.state().reading);
    await openMenu();
    assert.equal(await page.locator('.cpmain li[data-id="0|notice-showcase-waiting"]').count(),0);
    assert.equal((await queued()).waiting,0,'muted notices leave the queue and badge');
    assert.equal(await page.locator('.cpcount').textContent(),'');
    assert.equal(await page.locator('.cpplay').isVisible(),false);
    await page.locator('.cpsw:has(.cpauto)').click();assert.equal(await page.locator('.cpautohold').isVisible(),false,'Auto Off hides the menu pause control');await closeMenu();
    // A single reply spans two notices. Starting from its row or Play all must read both parts in order.
    const finish=async k=>{
      await page.waitForFunction(key=>colonyPlayer.state().reading?.k===key,k);
      await page.evaluate(key=>fixtureSaid.findLast(u=>u.text.includes('Queued '+key+'.')).onend(),k);
    };
    // A project page keeps the player control available even with Auto off and the queue empty.
    await page.evaluate(()=>document.body.insertAdjacentHTML("afterbegin","<div class='tabs' data-view='chat'></div>"));
    for(const mode of ['all','row','enabled']){
      if(mode==='enabled'){
        await openMenu();await toggle.tap();await page.waitForFunction(()=>document.querySelector('.cpstatus').checked&&!document.querySelector('.cpstatus').disabled);
      }
      const now=await page.evaluate(()=>Date.now()),at=n=>new Date(now+n).toISOString();
      const row=(t,n)=>({p:'0',t,at:at(n),w:t,b:[[t,at(n)]]});
      line=[row('notice-roadmap-'+mode,1),row('first-'+mode,2),row('notice-showcase-'+mode,3),row('notice-library-'+mode,4)];
      line[1].b.push(['last-'+mode,at(5)]);
      // A look already under way when the line changed brings the old one, and the next comes a wait later.
      const arrived=page.locator('.cpmain li[data-id="0|first-'+mode+'"]');
      for(let look=0;look<3&&!await arrived.isVisible();look++){
        await page.clock.fastForward(10100);await openMenu();await arrived.waitFor({timeout:2000}).catch(()=>{});
      }
      await arrived.waitFor();
      assert.equal(await page.locator('.cpmain .cprows li').count(),mode==='enabled'?4:1);
      if(mode==='row')await page.locator('.cpmain li[data-id="0|first-row"] .cpwords').tap();
      else await page.locator('.cpplay').tap();
      if(mode==='enabled')await finish('notice-roadmap-'+mode);
      await page.waitForFunction(()=>!!colonyPlayer.state().reading);
      assert.equal((await queued()).reading.k,'first-'+mode);
      await finish('first-'+mode);
      if(mode==='enabled'){await finish('notice-showcase-'+mode);await finish('notice-library-'+mode);}
      await finish('last-'+mode);
      await page.waitForFunction(()=>!colonyPlayer.state().reading);
      if(mode!=='enabled'){
        assert.equal((await queued()).waiting,0,'quiet notices stay out of the player');
        await openMenu();assert.equal(await page.locator('.cpacts').isVisible(),false);await closeMenu();
      }
    }
    // Another device turns the switch off while the first part is being read.
    line=[];await add('queue-start','notice-library-between','queue-end');await page.clock.fastForward(10100);
    await openMenu();await page.locator('.cpplay').tap();
    await page.waitForFunction(()=>colonyPlayer.state().reading?.k==='queue-start');
    statusSince='';await page.clock.fastForward(10100);await page.locator('.cpwhat').tap();
    await page.waitForFunction(()=>!document.querySelector('.cpstatus').checked);
    await finish('queue-start');await finish('queue-end');
    await page.waitForFunction(()=>!colonyPlayer.state().reading);
    heard=[...line].reverse();line=[];await openMenu();await page.locator('.cpheardopen').tap();
    await page.locator('.cpheardrows li').first().waitFor();
    assert.equal(await page.locator('.cpheardrows li').count(),2);
    await page.locator('.cpheardrows li').first().tap();
    await finish('queue-start');await finish('queue-end');
    await page.waitForFunction(()=>!colonyPlayer.state().reading);
    assert.equal(await page.evaluate(()=>fixtureSaid.some(u=>u.text.includes('notice-library-between'))),false);
    assert.deepEqual(errors,[]);console.log('PASS collapsed Auto pause and persistent queue');
  }catch(e){console.error('Page errors:',errors);throw e;}finally{await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
