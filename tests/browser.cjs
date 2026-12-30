// FT07 离线浏览器实测。仓库根目录执行 node tests/browser.cjs <Python解释器>。
const fs = require('node:fs'), path = require('node:path'), assert = require('node:assert/strict');
const {execFileSync, spawn} = require('node:child_process');
const {pathToFileURL} = require('node:url');
const out = path.resolve('work/ls-browser'), py = process.argv[2] || 'python';
fs.mkdirSync(out, {recursive:true});
const env = {...process.env, TEMP:out, TMP:out, PYTHONUTF8:'1', PYTHONPATH:path.resolve('tests')};
const run = code => execFileSync(py, ['-B', '-c', code], {env, windowsHide:true, encoding:'utf8'});
run(String.raw`
from test_render import RenderTest, block, Path
case = RenderTest()
case.setUp()
try:
    line = 'alpha bravo charlie delta echo foxtrot golf hotel'
    text, page = case.render([block('body', line + '[1]'), block('footnote', 'context', note='1')],
        zh={'b0001':'早晨的潮水漫过码头，巡灯人从海堤[1]绕道回来。', 'b0002':'此处指港口东侧的石堤。'},
        notes={'enabled':True, 'guide':None, 'ai_notes':[{'id':'x','block_id':'b0001','anchor_zh':'巡灯人','text':'巡视并维护航标灯的人员。'}]},
        title='港口手记', layer={1:['unrelated line near top of page']*12+[line]},
        doubts=[{'id':'b0001','kind':'meaning','quote_zh':'巡灯人','reason':'请核对原文。'}])
    Path('work/ls-browser/book.html').write_bytes(case.out.read_bytes())
finally:
    case.doCleanups()
`);
const sleep = ms => new Promise(resolve => setTimeout(resolve,ms));
const file = pathToFileURL(path.join(out,'book.html')).href;

async function check(name, exe) {
  const dir = fs.mkdtempSync(path.join(out,'profile-'));
  const browser = spawn(exe, ['--headless=new','--no-first-run','--no-default-browser-check',
    '--disable-background-networking','--disable-component-update','--disable-sync','--disable-extensions',
    '--disable-default-apps','--disable-breakpad','--no-pings','--host-resolver-rules=MAP * ~NOTFOUND',
    '--disable-features=OptimizationHints,MediaRouter','--user-data-dir='+dir,
    '--remote-debugging-pipe','about:blank'], {windowsHide:true,env,stdio:['ignore','ignore','ignore','pipe','pipe']});
  let seq=0, input='', sessionId;
  const pending = new Map(), remote = [], scriptErrors = [];
  function call(method, params={}, session=sessionId){
    const id=++seq;
    return new Promise((resolve,reject) => {
      const timer=setTimeout(()=>reject(new Error('timeout '+method)),12000);
      pending.set(id,msg=>{clearTimeout(timer); pending.delete(id);
        if(msg.error) reject(new Error(msg.error.message)); else resolve(msg.result)});
      browser.stdio[3].write(JSON.stringify({id,method,params,sessionId:session})+'\0');
    });
  }
  browser.stdio[4].setEncoding('utf8').on('data',chunk=>{
    input+=chunk;
    let i;
    while((i=input.indexOf('\0'))!==-1){
      const msg=JSON.parse(input.slice(0,i)); input=input.slice(i+1);
      if(msg.method==='Network.requestWillBeSent' && !/^(file|data):/.test(msg.params.request.url)) remote.push(msg.params.request.url);
      if(msg.method==='Runtime.exceptionThrown') scriptErrors.push(msg.params.exceptionDetails.text);
      pending.get(msg.id)?.(msg);
    }
  });
  const evaluate=async expression=>{
    const value=await call('Runtime.evaluate',{expression,returnByValue:true,awaitPromise:true});
    if(value.exceptionDetails) throw Error(value.exceptionDetails.exception.description);
    return value.result.value;
  };
  const size=(width,height)=>call('Emulation.setDeviceMetricsOverride',{width,height,deviceScaleFactor:1,mobile:false});
  const report={name};
  try {
    report.version=(await call('Browser.getVersion')).product;
    const {targetId}=await call('Target.createTarget',{url:'about:blank'});
    sessionId=(await call('Target.attachToTarget',{targetId,flatten:true})).sessionId;
    for(const d of ['Page','Runtime','Network']) await call(d+'.enable');
    await call('Network.emulateNetworkConditions',{offline:true,latency:0,downloadThroughput:-1,uploadThroughput:-1});
    await size(1280,900);
    await call('Page.navigate',{url:file});
    for(let i=0;i<60 && !await evaluate('!!document.querySelector("#b0001")');i++) await sleep(100);
    for(const [width,height] of [[1280,900],[375,812]]) {
      await size(width,height);
      await sleep(250);
      const data=await evaluate(`(async()=>{
        const q=s=>document.querySelector(s), css=s=>getComputedStyle(q(s)), box=s=>q(s).getBoundingClientRect();
        const a=box('#b0001'), b=box('.note');
        const bad=[...document.querySelectorAll('[src],[href]')].filter(e=>e.hasAttribute('src')?
          !e.getAttribute('src').startsWith('data:image/webp;base64,'):!e.getAttribute('href').startsWith('#')||!document.getElementById(e.hash.slice(1)));
        const colors=['.note','.ai'].map(s=>css(s).borderLeftColor);
        const result={width:innerWidth,overflow:document.documentElement.scrollWidth-document.documentElement.clientWidth,
          side:b.x>=a.right,below:b.top>=a.bottom,badLinks:bad.length,colors};
        const click=async s=>{q(s).click();await new Promise(r=>setTimeout(r,100));return location.hash};
        await click('.toc summary');
        const menu=box('.toc ol');
        result.menu=[menu.left,menu.right,menu.top,menu.bottom];
        result.menuFits=menu.width>0 && menu.left>=0 && menu.right<=innerWidth && menu.top>=0 && menu.bottom<=innerHeight;
        await click('.toc summary');
        await Promise.all([...document.images].map(img=>img.decode()));
        result.jump=await click('.mark a');result.back=await click('.note .back a');
        q('#toggle').click();result.hidden=css('.ai').display==='none' && css('.note').display!=='none'; q('#toggle').click();
        // 收起注释栏 -> 正文居中 + 悬停/点击弹出浮窗 + 点别处消失
        q('#toggle-side').click();
        const centered=box('#b0001');
        const centerDiff=Math.abs((centered.left+centered.right)/2 - document.documentElement.clientWidth/2);
        const sideHidden=css('.side').display==='none';
        let tipHover=false, tipHoverLeave=false, tipClick=false, tipClickAway=false, tipAi=false, hashStayed=false;
        const mark=q('.mark a'), aimark=q('.aimark a'), tip=q('.tip');
        if(innerWidth===1280){
          mark.dispatchEvent(new PointerEvent('pointerenter',{pointerType:'mouse',bubbles:false}));
          const tb=tip.getBoundingClientRect();
          tipHover=!tip.hidden && tip.textContent.includes('港口东侧') && tb.left>=0 && tb.right<=innerWidth && tb.top>=0 && tb.bottom<=innerHeight;
          mark.dispatchEvent(new PointerEvent('pointerleave',{pointerType:'mouse',bubbles:false}));
          await new Promise(r=>setTimeout(r,200));
          tipHoverLeave=tip.hidden;
        }
        const beforeHash=location.hash;
        mark.click();
        const cb=tip.getBoundingClientRect();
        tipClick=!tip.hidden && tip.textContent.includes('港口东侧') && cb.left>=0 && cb.right<=innerWidth && cb.top>=0 && cb.bottom<=innerHeight;
        hashStayed=location.hash===beforeHash;
        aimark.click();
        tipAi=!tip.hidden && tip.classList.contains('ai') && tip.textContent.includes('航标灯');
        q('.cover h1').click();
        tipClickAway=tip.hidden;
        result.sideMode={sideHidden,centerDiff,tipHover,tipHoverLeave,tipClick,tipClickAway,tipAi,hashStayed};
        q('#toggle-side').click();
        const img=q('.shot img'); img.closest('details').open=true; await img.decode();
        result.crop=[img.naturalWidth,img.naturalHeight,q('.shot figcaption').textContent];
        return result;
      })()`);
      report[width]=data;
      console.log(name,JSON.stringify(data));
      assert.ok(data.menuFits);assert.equal(data.width,width);assert.equal(data.overflow,0);assert.equal(data.badLinks,0);
      assert.equal(width===1280?data.side:data.below,true);assert.notEqual(...data.colors);
      assert.equal(data.hidden,true);assert.equal(data.jump,'#b0002');assert.equal(data.back,'#ref1');
      assert.equal(data.sideMode.sideHidden,true);assert.ok(data.sideMode.centerDiff<2, '收起注释栏后正文应居中: '+data.sideMode.centerDiff);
      if(width===1280){assert.equal(data.sideMode.tipHover,true);assert.equal(data.sideMode.tipHoverLeave,true);}
      assert.equal(data.sideMode.tipClick,true);assert.equal(data.sideMode.tipAi,true);assert.equal(data.sideMode.tipClickAway,true);assert.equal(data.sideMode.hashStayed,true);
      assert.ok(data.crop[0]>data.crop[1] && data.crop[1]>0 && data.crop[2].includes('本段所在的部分'));
      await evaluate('window.scrollTo(0,0)');
      await sleep(350);
      const shot=await call('Page.captureScreenshot',{format:'png',captureBeyondViewport:false});
      fs.writeFileSync(path.join(out,name+'-'+width+'.png'),Buffer.from(shot.data,'base64'));
    }
    await size(1280,900);
    await evaluate("document.querySelector('#toggle-side').click(); document.querySelector('#toggle').click();");
    await call('Emulation.setEmulatedMedia',{media:'print'});
    assert.equal(await evaluate("['.top','.bar'].every(s=>getComputedStyle(document.querySelector(s)).display==='none') && ['.note','.ai','.shot img'].every(s=>document.querySelector(s).getBoundingClientRect().height>0)"),true);
    const pdf=await call('Page.printToPDF',{printBackground:true,paperWidth:8.27,paperHeight:11.69});
    fs.writeFileSync(path.join(out,name+'.pdf'),Buffer.from(pdf.data,'base64'));
    report.print=JSON.parse(run(`
import pymupdf, json
with pymupdf.open("work/ls-browser/${name}.pdf") as doc:
    text="".join("".join(p.get_text().split()) for p in doc)
    assert all(s in text for s in ["港口手记","巡灯人","港口东侧","航标灯","本段所在的部分"]),text[:200]
    assert "隐去AI注" not in text and "收起注释栏" not in text and "显示注释栏" not in text
    assert any(p.get_images() for p in doc)
    print(json.dumps(dict(pages=len(doc),bothNotes=True,proofImage=True)))
`));
    assert.deepEqual(remote,[]);assert.deepEqual(scriptErrors,[]);
    Object.assign(report,{externalRequests:remote.length,scriptErrors:scriptErrors.length});
    return report;
  } finally {
    if(browser.exitCode===null){
      sessionId=undefined;
      await call('Browser.close').catch(()=>{});
    }
  }
}

(async()=>{
  const reports=[];
  for(const [name,exe] of [['Chrome',path.join(process.env.ProgramFiles,'Google/Chrome/Application/chrome.exe')],
                         ['Edge',path.join(process.env['ProgramFiles(x86)'],'Microsoft/Edge/Application/msedge.exe')]]) {
    reports.push(await check(name,exe));
  }
  fs.writeFileSync(path.join(out,'result.json'),JSON.stringify(reports,null,2));
  console.log('FT07 OK');
})().catch(err=>{console.error(err);process.exitCode=1});
