import { chromium } from "playwright";
import { spawn } from "node:child_process";
import fs from "node:fs";
import { setTimeout as wait } from "node:timers/promises";
import { randomUUID } from "node:crypto";
const browser = await chromium.launch({args:["--no-sandbox"]});
const results = [];
for (const auto of [false,true]) {
 const dir = fs.mkdtempSync("/tmp/talk-"), token = randomUUID(), port = auto ? 19634 : 19633;
 const url = "http://127.0.0.1:"+port, file = dir+"/config.json";
 fs.writeFileSync(file, JSON.stringify({gateway:{mode:"local",bind:"loopback",port,controlUi:{enabled:true,root:"/work/dist/control-ui",allowedOrigins:[url]},auth:{mode:"token",token}},agents:{defaults:{workspace:dir+"/workspace"}}}));
 const proc = spawn("node",["openclaw.mjs","gateway","run","--allow-unconfigured"],{stdio:"ignore",detached:true,env:{PATH:process.env.PATH,HOME:dir,OPENCLAW_CONFIG_PATH:file,OPENCLAW_STATE_DIR:dir,...(auto?{OPENAI_API_KEY:"dummy-offline-fixture"}:{})}});
 try {
  for(let i=0;i<30;i++){
   if(proc.exitCode!==null) throw Error("Gateway ended early "+proc.exitCode);
   if(await fetch(url+"/settings/talk",{headers:{Accept:"text/html"}}).then(async r=>r.ok&&(await r.text()).includes("OpenClaw Control")).catch(()=>false))break;
   await wait(1000);
  }
  let staticRoot = false;
  const probe = await fetch(url+"/settings/talk",{headers:{Accept:"text/html"}});
  console.log("Document",probe.status,probe.headers.get("content-type"));
  if(!probe.ok)staticRoot=true;
  for(const width of [400,820,1280])for(const nav of [false,true]){
   const page=await browser.newPage({viewport:{width,height:900},locale:"en-US"});
   page.setDefaultTimeout(14000);
   await page.addInitScript(()=>{
    const ids=new Set(), queued=[];
    window.shifts=[];window.methods=[];window.active="missing";
    new PerformanceObserver(l=>{for(const e of l.getEntries())if(!e.hadRecentInput)window.shifts.push([e.startTime,e.value])}).observe({type:"layout-shift",buffered:true});
    window.release=()=>{window.released=performance.now();for(const cb of queued)cb()};
    window.WebSocket=class extends WebSocket{
     constructor(...a){
      super(...a);this.addEventListener("message",e=>{
       if(typeof e.data!=="string"||!e.data.startsWith("{"))return;
       const msg=JSON.parse(e.data);
       if(!ids.delete(msg.id))return;
       window.active=msg.payload?.realtime?.activeProvider??null;
       if(!window.released){e.stopImmediatePropagation();queued.push(()=>this.dispatchEvent(new MessageEvent("message",{data:e.data,origin:e.origin})))}
      },true);
     }
     send(s){if(typeof s==="string"&&s.startsWith("{")){const msg=JSON.parse(s);window.methods.push(msg.method);if(msg.method==="talk.catalog")ids.add(msg.id)}return super.send(s)}
    };
   });
   try{
    page.on("pageerror",e=>console.log("page error",e.name,e.message.replaceAll(token,"redacted").slice(0,180)));
    page.on("response",r=>{if(r.status()>=400)console.log("response",r.status(),new URL(r.url()).pathname.slice(0,85))});
    const load=()=>page.goto(url+"/settings/"+(nav?"appearance":"talk")+"#token="+token);
    if(!staticRoot){
     await load();
     await page.waitForFunction(()=>window.methods.length>0,null,{timeout:6500}).catch(()=>{});
     if(!(await page.evaluate(()=>window.methods.length))){
       console.log("Gateway document did not connect",await page.title(),await page.evaluate(()=>document.scripts.length));
       staticRoot=true;
     }
    }
    if(staticRoot){
     await page.route(url+"/**",async route=>{
       const path=new URL(route.request().url()).pathname;
       if(route.request().resourceType()==="document"){
        return route.fulfill({contentType:"text/html",body:fs.readFileSync("/work/dist/control-ui/index.html","utf8").replace("<head>",'<head><base href="/">')});
       }
       const asset="/work/dist/control-ui"+path;
       if(!path.includes("..")&&fs.existsSync(asset)&&fs.statSync(asset).isFile())return route.fulfill({path:asset});
       return route.continue();
     });
     await load();
    }
    await page.waitForFunction(()=>window.methods.length>0,null,{timeout:8000});
    if(nav) await page.waitForTimeout(750);
    if(nav){
     const link=page.locator('a[href$="/settings/talk"]').first();
     await link.waitFor({state:"attached",timeout:1800}).catch(()=>{});
     if(await link.count())await link.evaluate(el=>el.click());
     else{await page.evaluate(()=>{history.pushState({},"","/settings/talk");dispatchEvent(new PopStateEvent("popstate"))});}
    }
    const section=page.locator(".settings-section").filter({has:page.getByRole("heading",{name:"Live voice",exact:true})});
    await section.locator(".talk-provider-setup:disabled").waitFor();
    await section.scrollIntoViewIfNeeded();
    await page.waitForFunction(()=>window.active!=="missing");
    const measure=()=>section.evaluate(el=>[el.getBoundingClientRect().height,el.nextElementSibling?.offsetTop]);
    await page.waitForTimeout(3000);
    const before=await measure();
    await page.evaluate(()=>window.release());
    await section.locator(auto?'button[aria-label^="Provider"],[role="button"][aria-label^="Provider"]':'.talk-provider-setup:enabled').first().waitFor({timeout:1500}).catch(()=>{});
    await page.waitForTimeout(900);
    const after=await measure();
    const obs=await page.evaluate(()=>({active:window.active,shifts:window.shifts.filter(([t])=>t>=window.released),all:window.shifts,link:!!document.querySelector('a[href$="/settings/talk"]')}));
    const ready=auto?await section.getByRole("button",{name:/^Provider(:|$)/}).count():await section.locator(".talk-provider-setup:enabled").count();
    const pass=ready>0&&obs.active===(auto?"openai":null)&&JSON.stringify(before)===JSON.stringify(after)&&!obs.shifts.length;
    results.push({auto,width,nav,staticRoot,before,after,...obs,ready,pass});
   }catch(e){
    const debug=await page.evaluate(()=>({path:location.pathname,title:document.title,body:(document.body?.innerText||"").slice(0,140).replace(/[0-9a-f-]{20,}/gi,"redacted"),methods:window.methods?.slice(-12),active:window.active,headings:Array.from(document.querySelectorAll("h1,h2,h3")).slice(0,6).map(el=>el.textContent?.slice(0,40))})).catch(()=>null);
    results.push({auto,width,nav,debug,pass:false,error:e.name});
   }finally{console.log(JSON.stringify(results.at(-1)));await page.close()}
  }
 } finally {try{process.kill(-proc.pid,"SIGTERM")}catch{}}
}
await browser.close();
if(results.length!==12||results.some(r=>!r.pass))process.exitCode=1;
