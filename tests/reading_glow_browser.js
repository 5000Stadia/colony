const {chromium} = require('/opt/colony-test-playwright');
const assert = require('node:assert/strict');
(async () => {
  const browser = await chromium.launch({executablePath:'/opt/colony-test-chrome/chrome',headless:true,args:['--no-sandbox','--disable-dev-shm-usage']});
  try {
    for (const scheme of ['light', 'dark']) await checkGlow(browser, scheme);
  } finally {
    await browser.close();
  }
})().catch(e=>{console.error(e);process.exitCode=1;});

async function checkGlow(browser, scheme) {
  const page = await browser.newPage({viewport:{width:390,height:844},isMobile:true,hasTouch:true,colorScheme:scheme});
  const base=process.argv[2], shots=process.argv[3]||'/tmp', needs=process.argv[4]==='needs', errors=[]; page.setDefaultTimeout(7000);
  page.on('pageerror',e=>errors.push(String(e)));
  await page.clock.install({time:new Date('2026-10-29T18:00:00Z')});
  await page.addInitScript(() => {
    window.fixtureSaid=[]; window.fixtureAudioCalls=[];
    // Keep native layout/scrolling and production targets; remove animation timing from geometry assertions.
    for(const method of ['scrollBy','scrollTo']){
      const original=window[method];window[method]=function(...args){
        if(args[0]&&typeof args[0]==='object')args[0]={...args[0],behavior:'instant'};
        return original.apply(window,args);
      };
    }
    HTMLMediaElement.prototype.play=function(){fixtureAudioCalls.push('play');return Promise.resolve();};
    HTMLMediaElement.prototype.pause=function(){fixtureAudioCalls.push('pause');};
    Object.defineProperty(window,'speechSynthesis',{value:Object.assign(new EventTarget(),{
      getVoices:()=>[],speak(u){if(u.text)fixtureSaid.push(u);},cancel(){},pause(){},resume(){}})});
    localStorage.setItem('aloud','1'); localStorage.setItem('automode','both'); localStorage.setItem('follow','true');   // tapped on: it starts off
  });
  await page.route('**/chat/line?**',r=>r.fulfill({contentType:'application/json',body:JSON.stringify({line:[],projects:{'0':{name:'plants',href:'/fixture/reading-chat'}},total:0,ready:false})}));
  await page.route('**/chat/feed?**',r=>r.fulfill({status:304,body:''}));
  await page.route('**/chat/heard',r=>r.fulfill({contentType:'application/json',body:'{}'}));
  const sentence=n=>`Short line number ${n} goes on.`;
  const advance=(n, real=false)=>page.evaluate(({text, real})=>{
    const u=fixtureSaid.find(x=>x.text.includes(text)); if(!u)throw new Error('No utterance for '+text);
    u.onstart(); u.onboundary({charIndex:u.text.indexOf(text)});
    if (real) return [...document.querySelectorAll('.cpglow')].filter(g =>
      g.getAnimations().some(a => a instanceof CSSTransition && a.transitionProperty === 'opacity')
    ).map(g => g.classList.contains('on')).sort();
  },{text:sentence(n), real});
  const look=()=>page.evaluate(()=>{
    const on=[...document.querySelectorAll('.cpglow.on')], g=on[0], r=g&&g.range;
    const lines=g?[...g.children].map(i=>i.getBoundingClientRect()):[];
    const nav=document.querySelector('nav'), under=nav&&getComputedStyle(nav).position==='sticky'?nav.getBoundingClientRect().bottom:0;
    const top=(s)=>{const e=document.querySelector(s);return e&&e.offsetHeight&&getComputedStyle(e).visibility==='visible'?e.getBoundingClientRect().top:Infinity;};
    return {on:on.length,text:r?r.toString():null,lines:lines.length,
      top:lines.length?Math.min(...lines.map(q=>q.top)):null,bottom:lines.length?Math.max(...lines.map(q=>q.bottom)):null,
      words:r?Math.max(...[...r.getClientRects()].map(q=>q.bottom)):null,
      under,needs:top('.chat details.needs[open]'),down:top('#toend'),
      clear:Math.min(top('#thumb .thumbbtn'),top('#cplayer:not(.cpidle) .cpbar'),top('#gc')),
      faded:[...document.querySelectorAll('.cpglow:not(.on)')].map(x=>+getComputedStyle(x).opacity),
      shown:g?+getComputedStyle(g).opacity:0,blend:g?getComputedStyle(g).mixBlendMode:''};
  });
  const settle = real => page.evaluate(async real => {
    const animations = [...document.querySelectorAll('.cpglow')].flatMap(g => g.getAnimations());
    if (real) await Promise.all(animations.map(animation => animation.finished));
    else for (const animation of animations) animation.finish();
  }, real);
  try {
    await page.goto(base+'/fixture/reading-chat');
    await page.evaluate(()=>colonyPlayer.read({key:'0',name:'plants',href:'/fixture/reading-chat',kokoro:false},[
      {t:'A',k:'long',text:[...document.querySelectorAll('[data-k=long] p')].map(p=>p.textContent).join('\n\n')}
    ]));
    await advance(1); await page.clock.fastForward(1100); await settle(false);
    let turns=0, last=(await look()), closest=Infinity, nearNeeds=Infinity;
    if(needs)assert(last.needs<last.clear,'the open Needs you bar is shown above the other controls');
    for(let n=2;n<=40;n++){
      // Sample the native fade at the start, at the screenshot and at the end of the reading.
      const real = n === 2 || n === 8 || n === 40;
      const fading = await advance(n, real);
      if (real) {
        assert.deepEqual(fading, [false, true], n+': the old and new glows both transition');
        await page.waitForTimeout(120);
        const mid = await look();
        assert.equal(mid.on, 1, n+': one sentence glows during the transition');
      }
      await settle(real);
      const g=await look();
      assert.equal(g.on,1,n+': one sentence glows at a time');
      assert.equal(g.text,sentence(n),n+': the glow is on the sentence being heard');
      assert.equal(g.lines,1,n+': one line, one glow');
      assert(Math.abs(g.shown-(scheme==='dark'?.34:.24))<.01&&g.faded.every(x=>x<0.01),n+': faded in, see-through, the one before faded out '+JSON.stringify(g));
      assert(g.words<=g.clear-12+0.5,n+': the words stay clear of the thumb button and the player by the margin '+JSON.stringify(g));
      if(needs)assert(g.words<=g.needs-12+0.5,n+': the words stay above Needs you by the margin '+JSON.stringify(g));
      else assert(g.words<=g.down-12+0.5,n+': the words stay above Back to the latest '+JSON.stringify(g));
      assert(g.top>=g.under-4,n+': and below the bar at the top '+JSON.stringify(g));
      if(g.top<last.top)turns++; last=g;
      closest=Math.min(closest,Math.min(g.clear,g.down,g.needs)-g.words);
      if(needs&&g.needs-g.words<Math.min(60,nearNeeds)){
        nearNeeds=g.needs-g.words;
        await page.screenshot({path:shots+'/glow-needs-'+scheme+'.png',style:'#fixture-manual {visibility:hidden}'});
      }
      if(!needs&&n===8)await page.screenshot({path:shots+'/glow-'+scheme+'.png',clip:{x:0,y:Math.max(0,g.top-160),width:390,height:330}});
    }
    assert(turns>=2,'the page turned as the reading went down it: '+turns);
    assert(closest<60,'some sentences were read near the bottom: '+closest);
    if(needs)assert(nearNeeds<60,'a sentence was read near the open Needs you bar');
    assert.equal(last.blend,'normal','no blend: the words show through the layer itself');
    assert.deepEqual(errors,[]);console.log('PASS the glow and the bottom margin in '+scheme);
  }catch(e){console.error('Color scheme:',scheme,'Page errors:',errors);console.error('Look:',await look());throw e;}finally{await page.context().close();}
}
