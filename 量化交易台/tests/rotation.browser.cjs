// End-to-end tests. All names, prices, assets and broker receipts are synthetic.
const assert=require("node:assert/strict");
const {spawn}=require("node:child_process");
const {createInterface}=require("node:readline");
const {before,after,test}=require("node:test");
const fs=require("node:fs/promises");
const path=require("node:path");
const {chromium}=require("playwright");

let child,lines,browser,url;
const issues=[];
const fixed=new Date("2026-12-01T15:00:00Z");
before(async()=>{
  child=spawn(process.env.ROTATION_PYTHON||"python",["-X","utf8",path.join(__dirname,"rotation_server.py")],
    {stdio:["pipe","pipe","inherit"],windowsHide:true});
  lines=createInterface({input:child.stdout})[Symbol.asyncIterator]();
  url=(await lines.next()).value;
  assert.match(url,/^http:\/\/127\.0\.0\.1:\d+$/);
  browser=await chromium.launch({executablePath:process.env.CHROME_EXECUTABLE||undefined});
});
after(async()=>{
  if(browser)await browser.close();
  if(child){child.stdin.end("done\n");if(child.exitCode===null)await new Promise(resolve=>child.once("exit",resolve));}
  assert.deepEqual(issues,[]);
});
async function count(){
  child.stdin.write("count\n");
  return Number((await lines.next()).value);
}
async function pageFor(t,mobile=false){
  const p=await browser.newPage({viewport:mobile?{width:388,height:830}:{width:1430,height:970}});
  t.after(()=>p.close());
  p.setDefaultTimeout(6000);
  p.on("pageerror",e=>issues.push(e.message));
  await p.route("**/*",r=>{
    const u=new URL(r.request().url());
    if(u.origin===url)return r.continue();
    if(u.protocol==="blob:")return r.continue();
    issues.push("Unexpected external request");return r.abort();
  });
  await p.clock.install({time:fixed});
  await p.goto(url+"/#rotation");
  await p.locator('#rotationPicks tr').first().waitFor();
  return p;
}
async function capture(p,name){
  if(process.env.ROTATION_SCREENSHOTS)await p.screenshot({path:path.join(process.env.ROTATION_SCREENSHOTS,name+".png"),fullPage:true});
}
async function budget(p){
  await p.fill("#rotationBudget","7000");
  await p.click("#rotationBuild");
  await p.locator("#rotationList").waitFor();
}
test("four named rules, 5 equal slots, reversible archive and chart links",async t=>{
  const p=await pageFor(t);
  assert.equal(await p.locator('.rot-choice').count(),4);
  assert.equal(await p.locator('.rot-choice[aria-pressed=true]').getAttribute("data-rule"),"all6x");
  assert.equal(await p.locator("#rotationPicks tr").count(),5);
  assert.match(await p.innerText("#rotationChangeTitle"),/2026-11/);
  assert.match(await p.innerText("#rotationChangeRows"),/连续入选.*XAA/s);
  assert.equal(await p.locator("#rotationStudy, #rotationQualityLink").count(),0);
  assert.equal(await p.locator("#strategy option").count(),2);
  assert.equal(await p.locator("#signalStrategy option").count(),2);
  assert.deepEqual(await p.locator("#strategy option").allTextContents(),["直接持有","每月定投 800 美元"]);
  assert.match(await p.innerText("#rotationMethod"),/126.*21/);
  for(const rule of ["hot12x","hot12","hot6","all6x"]){
    await p.click('[data-rule="'+rule+'"]');
    assert.match(await p.innerText('#rotationMethod'),new RegExp(rule.includes("12")?"252":"126"));
    assert.match(await p.innerText('#rotationMethod'),rule.includes("x")?/跳过/:/包含/);
    await budget(p);
    assert.equal(await p.locator('#rotationRows button').count(),0);
    assert.equal(await p.locator('#rotationRows tr').count(),5);
  }
  await p.fill("#rotationBudget","-5");
  assert.equal(await p.locator("#rotationList").isVisible(),false);
  await p.click("#rotationBuild");
  assert.match(await p.innerText("#rotationFeedback"),/正数/);
  await p.locator("#rotationPicks button").first().click();
  await p.locator("#stockCandles").waitFor();
  assert.match(await p.innerText("#stockChartTitle"),/XAA/);
  assert.equal(await p.locator("#signalStatus").isVisible(),false);
  assert.equal(await p.locator("#sellStatus").isVisible(),false);
  await p.selectOption("#signalStrategy","vcp");
  assert.equal(await p.locator("#vcpSelect").isVisible(),true);
  await p.click('[data-view="replay"]');
  await p.locator("#archiveControl summary").click();
  await Promise.all([p.waitForEvent("load"),p.click("#toggleArchived")]);
  assert.equal(await p.locator("#strategy option").count(),6);
  assert.equal(await p.locator("#signalStrategy option").count(),3);
  assert.equal(await count(),0);
});
test("monthly budget preset restores only a reference and exports CSV",async t=>{
  const p=await pageFor(t);
  await p.click('[data-rule="hot6"]');
  await budget(p);
  await p.click("#saveRotation");
  await p.locator("#forgetRotation").waitFor();
  await p.reload();
  await p.locator("#rotationList").waitFor();
  assert.equal(await p.inputValue("#rotationBudget"),"7000.00");
  assert.equal(await p.locator('.rot-choice[aria-pressed=true]').getAttribute("data-rule"),"hot6");
  assert.equal(await p.locator("#rotationRows button").count(),0);
  for(const [id,n] of [["#exportRanks",21],["#exportPlan",6],["#exportChanges",21]]){
    const [download]=await Promise.all([p.waitForEvent("download"),p.click(id)]);
    const csv=await fs.readFile(await download.path(),"utf8");
    assert.equal(csv.split("\r\n").length,n);
    assert.ok(!csv.includes("rotation_ref"));
  }
  await p.click("#forgetRotation");
  await p.locator("#forgetRotation").waitFor({state:"hidden"});
  await p.reload();
  await p.locator("#rotationReady").waitFor();
  assert.equal(await p.inputValue("#rotationBudget"),"");
  assert.ok(!await p.locator("#rotationList").isVisible());
  assert.equal(await count(),0);
});
test("switching rules protects checked positions and resets prior drafts",async t=>{
  const p=await pageFor(t);
  await p.click("#rotationReal");
  await p.check('#rotationOwned [value="OLD"]');
  await budget(p);
  assert.match(await p.innerText("#rotationRows"),/OLD/);
  await p.click('[data-rule="hot6"]');
  assert.equal(await p.locator("#rotationOwned input:checked").count(),0);
  assert.equal(await p.locator("#rotationList").isVisible(),false);
  await budget(p);
  assert.doesNotMatch(await p.innerText("#rotationRows"),/OLD/);
  assert.match(await p.innerText("#rotationLimits"),/预留/);
  await p.locator("#rotationRows button").first().click();
  await p.click("#previewOrder");
  await p.waitForSelector("#orderDialog[open]");
  assert.match(await p.innerText("#orderSummary"),/热门20.*近半年/s);
  await p.click("#dismissOrder");
  await p.click("#closeRotationDraft");
  assert.equal(await count(),0);
});
test("mobile workspace and a timed-out quote cannot create a ticket",async t=>{
  const p=await pageFor(t,true);
  await p.click("#rotationReal");
  await p.waitForSelector("#rotationOwned input");
  await budget(p);
  assert.ok(await p.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1));
  await capture(p,"mobile");
  assert.ok(await p.locator("#rotationRows button").count()>0);
  assert.ok(await p.locator("#rotationRows button").first().evaluate(b=>b.getBoundingClientRect().right<=innerWidth));
  await p.clock.runFor(62000);
  assert.equal(await p.locator("#rotationRows button").first().isDisabled(),true);
  assert.equal(await count(),0);
});
test("closing the strategy before a slow preview returns drops the stale dialog",async t=>{
  const p=await pageFor(t);
  await p.click("#rotationReal");
  await p.check('#rotationOwned [value="OLD"]');
  await budget(p);
  await p.click("#rotationRows button");
  let release;
  const gate=new Promise(resolve=>{release=resolve});
  let started;
  const called=new Promise(resolve=>{started=resolve});
  await p.route("**/trade/preview",async route=>{
    const response=await route.fetch();
    started();
    await gate;
    await route.fulfill({response});
  });
  await p.click("#previewOrder");
  await called;
  await p.click('[data-view="rotation"]');
  await p.click('[data-view="trade"]');
  release();
  await p.waitForFunction(()=>!document.querySelector("#previewOrder").disabled);
  assert.equal(await p.locator("#orderDialog").isVisible(),false);
  assert.equal(await p.inputValue('#ticketForm [name=symbol]'),"");
  assert.equal(await count(),0);
});
test("manual handoff locks a single line. Dismiss sends nothing. Confirmation goes to FakeHK once",async t=>{
  const p=await pageFor(t);
  await p.click("#rotationReal");
  await p.waitForSelector("#rotationOwned input");
  assert.equal(await p.locator("#rotationOwned input:checked").count(),0);
  await p.check('#rotationOwned [value="OLD"]');
  await budget(p);
  assert.match(await p.innerText("#rotationLimits"),/QQQ/);
  assert.equal(await p.locator("#rotationRows button").count(),1);
  assert.match(await p.innerText("#rotationRows"),/先核实卖出/);
  await capture(p,"simulated");
  await p.click("#rotationRows button");
  await p.locator("#rotationDraft").waitFor();
  assert.equal(await p.inputValue('#ticketForm [name=symbol]'),"OLD");
  assert.equal(await p.inputValue('#ticketForm [name=side]'),"sell");
  assert.equal(await p.locator('#ticketForm [name=qty]').isEditable(),false);
  assert.equal(await p.inputValue('#ticketForm [name=qty]'),"4");
  await p.click("#previewOrder");
  await p.waitForSelector("#orderDialog[open]");
  assert.match(await p.innerText("#orderSummary"),/月度轮动/);
  assert.match(await p.innerText("#orderSummary"),/4 股 → 0 股/);
  assert.match(await p.innerText("#orderSummary"),/10:01:00/);
  await p.click("#dismissOrder");
  assert.equal(await count(),0);
  await p.click("#closeRotationDraft");
  assert.equal(await p.inputValue('#ticketForm [name=symbol]'),"");
  await p.click("#rotationRows button");
  await p.click("#previewOrder");
  await p.waitForSelector("#orderDialog[open]");
  await capture(p,"approval");
  await p.fill("#tradePassword","test-only");
  await p.click("#sendOrder");
  await p.locator('#journalRows button').first().waitFor();
  assert.equal(await count(),1);
  assert.equal(await p.inputValue("#tradePassword"),"");
  assert.equal(await p.inputValue('#ticketForm [name=qty]'),"");
  assert.equal(await p.locator("#rotationDraft").isVisible(),false);
  assert.match(await p.innerText("#journalRows"),/月轮动/);
  await p.click('[data-view="rotation"]');
  assert.equal(await p.locator("#rotationList").isVisible(),false);
  assert.equal(await count(),1);
});
