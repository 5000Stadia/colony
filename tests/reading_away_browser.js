const {chromium} = require('/opt/colony-test-playwright');
const assert = require('node:assert/strict');
// Scrolled away by hand while a sentence is heard: Follow lets go and its switch says so; one tap goes back.
(async () => {
  const browser = await chromium.launch({executablePath:'/opt/colony-test-chrome/chrome',headless:true,args:['--no-sandbox','--disable-dev-shm-usage']});
  const page = await browser.newPage({viewport:{width:390,height:844},isMobile:true,hasTouch:true});
  const base=process.argv[2], errors=[]; page.setDefaultTimeout(7000);
  page.on('pageerror',e=>errors.push(String(e)));
  await page.clock.install({time:new Date('2026-10-29T18:00:00Z')});
  await page.addInitScript(() => {
    window.fixtureSaid=[];
    for(const method of ['scrollBy','scrollTo']){
      const original=window[method];window[method]=function(...args){
        if(args[0]&&typeof args[0]==='object')args[0]={...args[0],behavior:'instant'};
        return original.apply(window,args);
      };
    }
    HTMLMediaElement.prototype.play=function(){return Promise.resolve();};
    HTMLMediaElement.prototype.pause=function(){};
    Object.defineProperty(window,'speechSynthesis',{value:Object.assign(new EventTarget(),{
      getVoices:()=>[],speak(u){if(u.text)fixtureSaid.push(u);},cancel(){},pause(){},resume(){}})});
    localStorage.setItem('aloud','1'); localStorage.setItem('automode','both'); localStorage.setItem('follow','true');   // tapped on: it starts off
  });
  await page.route('**/chat/line?**',r=>r.fulfill({contentType:'application/json',body:JSON.stringify({line:[],projects:{'0':{name:'plants',href:'/fixture/reading-chat'}},total:0,ready:false})}));
  await page.route('**/chat/feed?**',r=>r.fulfill({status:304,body:''}));
  await page.route('**/chat/heard',r=>r.fulfill({contentType:'application/json',body:'{}'}));
  const sentence=n=>`Short line number ${n} goes on.`;
  const advance=async n=>page.evaluate(text=>{
    const u=fixtureSaid.find(x=>x.text.includes(text)); if(!u)throw new Error('No utterance for '+text);
    u.onstart(); u.onboundary({charIndex:u.text.indexOf(text)});
  },sentence(n));
  const cdp=await page.context().newCDPSession(page);
  const swipe=async (dy, settle=true)=>{        // a finger's swipe, clear of the player: dy up the page is a scroll down it
    const steps=Math.max(4,Math.ceil(Math.abs(dy)/60)), x=200, y0=dy>0?600:120;
    let left=dy, y=y0;
    await cdp.send('Input.dispatchTouchEvent',{type:'touchStart',touchPoints:[{x,y}]});
    while(Math.abs(left)>0.5){
      const step=Math.sign(left)*Math.min(Math.abs(left),Math.abs(dy)/steps);
      y-=step; left-=step;
      if(y<60||y>800){                 // out of room for the finger: lift it and set it down again
        await cdp.send('Input.dispatchTouchEvent',{type:'touchEnd',touchPoints:[]});
        y=y0; await cdp.send('Input.dispatchTouchEvent',{type:'touchStart',touchPoints:[{x,y}]});
        continue;
      }
      await cdp.send('Input.dispatchTouchEvent',{type:'touchMove',touchPoints:[{x,y}]});
    }
    await cdp.send('Input.dispatchTouchEvent',{type:'touchEnd',touchPoints:[]});
    await page.waitForTimeout(100);
    if(settle){await page.clock.runFor(600); await page.waitForTimeout(150);}
  };
  const look=()=>page.evaluate(()=>{
    const b=document.querySelector('#cplayer .cpbar .cpfollow'), g=document.querySelector('.cpglow.on'), r=g&&g.range;
    const q=r?r.getBoundingClientRect():null;
    return {following:colonyPlayer.following(),pressed:b&&b.getAttribute('aria-pressed'),label:b&&b.getAttribute('aria-label'),
      glow:r?r.toString():null,top:q?q.top:null,bottom:q?q.bottom:null,y:scrollY,h:innerHeight};
  });
  try {
    await page.goto(base+'/fixture/reading-chat');
    await page.evaluate(()=>colonyPlayer.read({key:'0',name:'plants',href:'/fixture/reading-chat',kokoro:false},[
      {t:'A',k:'long',text:[...document.querySelectorAll('[data-k=long] p')].map(p=>p.textContent).join('\n\n')}
    ]));
    for(let n=1;n<=12;n++){await advance(n); await page.clock.runFor(200); await page.waitForTimeout(60);}
    let s=await look();
    assert.equal(s.following,true,'the reading turned the page by itself, and that is not the person scrolling: '+JSON.stringify(s));
    assert.equal(s.glow,sentence(12),'the sentence heard glows '+JSON.stringify(s));
    // a little scroll that leaves it in sight: still following
    await swipe(40); s=await look();
    assert.equal(s.following,true,'a scroll leaving the sentence in sight lets nothing go '+JSON.stringify(s));
    const label=s.label; assert.equal(s.pressed,null,'an action, not a switch');
    // away, where it is out of sight: Follow lets go and the glow goes; the button looks as it did
    const was=s.y; await swipe(1400); s=await look();
    assert(s.y>was+600,'the swipe scrolled the page '+JSON.stringify([was,s]));
    assert.equal(s.following,false,'scrolled away, it lets go '+JSON.stringify(s));
    assert.equal(s.label,label,'the button looks as it did: a tap goes back, whatever came before '+JSON.stringify(s));
    assert.equal(s.glow,null,'no glow left behind');
    // the reading goes on; the page stays where they are
    const here=s.y; await advance(13); await page.clock.runFor(1200); await page.waitForTimeout(150); s=await look();
    assert.equal(s.y,here,'the page stays where they went '+JSON.stringify(s));
    // one tap: back to the sentence being heard, and following again
    await page.locator('#cplayer .cpbar .cpfollow').tap(); await page.clock.runFor(600); await page.waitForTimeout(200); s=await look();
    assert.equal(s.following,true,'one tap follows again '+JSON.stringify(s));
    assert.equal(s.glow,sentence(13),'the sentence being heard glows again '+JSON.stringify(s));
    assert(s.top>=0&&s.bottom<=s.h-60,'and is in sight '+JSON.stringify(s));
    await advance(14); await page.clock.runFor(600); await page.waitForTimeout(100); s=await look();
    assert.equal(s.glow,sentence(14),'and it goes on following '+JSON.stringify(s));
    // back up the page a few lines, the sentence still in sight: following would only take them down again, so it lets go
    const before=s; await swipe(-150); s=await look();
    assert(s.y<before.y-100,'the swipe scrolled the page up '+JSON.stringify([before,s]));
    assert(before.bottom+(before.y-s.y)<s.h-60,'and the sentence heard would still show '+JSON.stringify([before,s]));
    assert.equal(s.following,false,'scrolled back, it lets go '+JSON.stringify(s));
    const back=s.y; await advance(15); await page.clock.runFor(1200); await page.waitForTimeout(150); s=await look();
    assert.equal(s.y,back,'the next sentence leaves the page where they went '+JSON.stringify(s));
    await page.locator('#cplayer .cpbar .cpfollow').tap(); await page.clock.runFor(600); await page.waitForTimeout(200); s=await look();
    assert.equal(s.following,true,'one tap follows again '+JSON.stringify(s));
    assert.equal(s.glow,sentence(15),'at the sentence being heard '+JSON.stringify(s));
    for(let n=16;n<=30;n++){await advance(n); await page.clock.runFor(200);}
    const readingAt=(await look()).y;
    // The browser scrolls, but the page clock cannot run the 350 ms looked-away timer yet.
    await page.clock.pauseAt(await page.evaluate(()=>Date.now()+100));
    await swipe(-600,false);
    const pending=await look();
    assert(pending.y<readingAt-100,'the swipe moved the page back '+JSON.stringify(pending));
    assert.equal(pending.following,true,'the hand scroll is still settling');
    await advance(31); await page.clock.runFor(1200); s=await look();
    assert.equal(s.following,false,'the next sentence settles the scroll back and lets go '+JSON.stringify(s));
    assert(s.y<=pending.y,'the next sentence does not pull the page down during the swipe '+JSON.stringify([pending,s]));
    assert.equal(s.glow,null,'no glow left behind');
    assert.deepEqual(errors,[]); console.log('PASS scrolled away or back: Follow lets go, shows it, and one tap goes back');
  }catch(e){console.error('Page errors:',errors);console.error('Look:',await look());throw e;}finally{await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
