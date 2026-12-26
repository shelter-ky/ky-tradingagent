// All market, account and order data in this suite are synthetic.
const assert = require("node:assert/strict");
const { pathToFileURL } = require("node:url");
const { readFile } = require("node:fs/promises");
const path = require("node:path");
const { after, before, test } = require("node:test");
const { chromium } = require("playwright");

const panel = path.resolve(__dirname, "..");
const origin = "http://127.0.0.1:18888";
const start = new Date("2025-01-02T16:00:00Z");
let browser;

before(async () => {
  browser = await chromium.launch({ executablePath: process.env.CHROME_EXECUTABLE || undefined });
});
after(async () => { if (browser) await browser.close(); });

test("bundled offline replay spans two monthly deposits and cannot submit a trade", async t => {
  const p = await browser.newPage();
  t.after(() => p.close());
  const requests = [], errors = [];
  p.on("pageerror", error => errors.push(error.message));
  await p.route(/^https?:/, route => { requests.push(route.request().url()); return route.abort(); });
  await p.goto(pathToFileURL(path.join(panel, "交易面板.html")).href + "#dca");
  assert.match(await p.textContent("#coverage"), /虚构行情/);
  assert.match(await p.textContent("#dcaStats summary"), /合成演示/);
  assert.equal(await p.inputValue("#strategy"), "5");
  assert.equal(await p.textContent("#replayOrderFee"), "1");
  for (const ticker of ["TQQQ", "QQQ"]) {
    await p.selectOption("#symbol", ticker);
    assert.equal(await p.locator("#orders tr").count(), 2);
    assert.match(await p.textContent("#position"), /1,600\.00/);
    assert.match(await p.textContent("#dcaMeasures"), /2 次 \/ 2 单 \/ \$2\.00/);
    await p.fill("#date", "2025-07-31");
    await p.dispatchEvent("#date","change");
    assert.equal(await p.locator("#orders tr").count(), 1);
    await p.click("#next");
    assert.equal(await p.inputValue("#date"), "2025-08-01");
    assert.equal(await p.locator("#orders tr").count(), 2);
    await p.click("#last");
  }
  await p.click('[data-view="trade"]');
  assert.ok(await p.isDisabled("#previewOrder"));
  assert.ok(await p.isDisabled("#loadOrders"));
  assert.deepEqual(requests, []);
  assert.deepEqual(errors, []);
});

function fixture() {
  const dates = Array.from({length: 70}, (_, day) => new Date(Date.UTC(2025, 0, day + 1)).toISOString().slice(0, 10));
  const daily = dates.map((_, i) => [i === 0 ? 140 : i === 1 ? 70 : 105, 0, 1, 100, 0, 0]);
  const account = { daily, targets: dates.map(() => [1]), orders: [] };
  return { initial: 100, dates, symbols: {TQQQ: Array(5).fill(account), QQQ: Array(5).fill(account)},
           market: dates.map(() => [20, 20, "MISSING", 390, 390]) };
}

async function openPanel(t, withArchive=true) {
  const page = await browser.newPage();
  await page.route("http://127.0.0.1:58967/**", route=>route.fulfill({body:"fixture"}));
  t.after(() => page.close());
  await page.clock.install({ time: start });
  const demo = 'window.REPLAY = ' + JSON.stringify(fixture()) + ';';
  await page.route(origin + '/**', async route => {
    const filename = decodeURIComponent(new URL(route.request().url()).pathname.slice(1));
    if (filename === "回放数据.js") return route.fulfill({contentType: "text/javascript", body: demo});
    const file = filename || "交易面板.html";
    const type = {".html": "text/html", ".js": "text/javascript", ".css": "text/css"}[path.extname(file)];
    if (!type) return route.fulfill({status: 404});
    return route.fulfill({contentType: type + "; charset=utf-8", body: await readFile(path.join(panel, file))});
  });
  await page.addInitScript(() => {
    window.pendingSignals = [];
    window.fetch = (url, options) => url.startsWith("/chart/")?Promise.resolve({ok:true,json:async()=>({status:"unavailable"})}):url.startsWith("/account/live/")?
      Promise.resolve({ok:true,json:async()=>({status:"stopped"})}):new Promise(resolve => window.pendingSignals.push({
      url, respond: report => resolve({ok: true, json: async () => ({report})}),
      signal: options?.signal
    }));
  });
  // Exercise the reversible legacy view in these existing regression tests.
  if(withArchive)await page.addInitScript(()=>localStorage.setItem("ky-show-archived-strategies","1"));
  await page.goto(origin+(withArchive?"":"#replay"));
  return page;
}

function report(ticker, reason) {
  return {version:"intraday-v1", ticker, reason, status:"READY", session:"REGULAR", action:"WATCH_RISK",
          generated_at:start.toISOString(), valid_until:new Date(start.getTime() + 90000).toISOString(),
          snapshots: (ticker === "TQQQ" ? ["TQQQ","QQQ"] : [ticker]).map(ticker => ({ticker, price: 99}))};
}

test("manual order ticket requires preview and confirmation; shows fills and cancellation", async t => {
  const page = await openPanel(t);
  await page.evaluate(() => {
    window.tradeWrites = [];
    const previous = window.fetch;
    window.fetch = async (url, options) => {
      if (!url.startsWith("/trade/")) return previous(url, options);
      const data = JSON.parse(options.body);
      const id = "8000000000000000001";
      const order = {symbol:"AAPL",qty:3,price:"12.50",side:"buy",id,status:"部分成交",
        filled:1,avg:"12.45",cancelable:true};
      const action = url.split("/").pop();
      const replies = {
        preview:{...order,account:"测试账户",action:data.action,token:"synthetic-token",maximum:5,value:"37.50",broker_id:id},
        today:{rows:[order],page:1,more:false},journal:{rows:[]},
        confirm:{state:"ack",serial:"8000000000000000000",message:"测试回报"}
      };
      if(action === "confirm") window.tradeWrites.push(data);
      return {ok:true,json:async () => replies[action]};
    };
  });
  await page.click('[data-view="trade"]');
  await page.fill('#ticketForm [name=symbol]', "AAPL");
  await page.fill('#ticketForm [name=qty]', "3");
  await page.fill('#ticketForm [name=price]', "12.50");
  await page.click("#previewOrder");
  assert.match(await page.locator("#orderSummary").innerText(), /37.50/);
  assert.equal(await page.locator("#orderSummary div").filter({hasText:"本次附加止盈 / 止损"}).locator("dd").innerText(),"无");
  await page.click("#dismissOrder");
  assert.equal(await page.evaluate(() => tradeWrites.length),0);
  await page.click("#previewOrder");
  await page.fill("#tradePassword","fake-test");
  await page.click("#sendOrder");
  await page.waitForSelector("#realOrderRows button");
  assert.equal(await page.inputValue("#tradePassword"),"");
  assert.match(await page.locator("#realOrderRows").innerText(),/部分成交/);
  await page.locator("#realOrderRows").getByRole("button",{name:"撤单"}).click();
  assert.match(await page.locator("#orderSummary").innerText(),/尚未成交/);
  await page.fill("#tradePassword","fake-test");
  await page.click("#sendOrder");
  await page.waitForFunction(() => tradeWrites.length === 2);
});

test("account snapshots are read on demand, labeled by currency and cleared", async t => {
  const page = await openPanel(t);
  await page.click('[data-view="account"]');
  assert.equal(await page.evaluate(()=>pendingSignals.length),0);
  await page.click("#readAccount");
  assert.equal(await page.evaluate(()=>pendingSignals[0].url),"/account/read");
  await page.evaluate(()=>pendingSignals[0].respond({unused:true}));
  await page.waitForFunction(()=>!document.querySelector("#readAccount").disabled);
  await page.evaluate(()=>{
    window.fetch=async()=>({ok:true,json:async()=>({status:"ok",read_at:"2025-01-02T16:00:00Z",currency:"USD",
      totals:{totalAssetValue:"100",totalCashBalance:"0",totalMarketValue:"100"},incomplete:true,
      positions:[{book:"美股",symbol:"EXAMPLE",currency:"USD",quantity:"1",cost:null,value:"100",unrealized:"-2",today:"0"}]})});
  });
  await page.click("#readAccount");
  await page.waitForFunction(()=>!document.querySelector("#accountPositions").hidden);
  assert.match(await page.textContent("#accountRows"),/EXAMPLE/);
  assert.match(await page.textContent("#accountTotals"),/0 USD/);
  assert.match(await page.textContent("#accountNote"),/缺失/);
  await page.click("#clearAccount");
  assert.equal(await page.textContent("#accountRows"),"");
  assert.equal(await page.textContent("#accountTotals"),"");
});

async function respond(page, index, data) {
  await page.evaluate(([i, value]) => window.pendingSignals[i].respond(value), [index, data]);
}

test("night calendar appears without an Agent report and shows the 03:50 break", async t => {
  const page=await openPanel(t);
  await page.clock.setSystemTime(new Date("2026-11-30T08:49:59Z"));
  const keys=["OVERNIGHT","BREAK","PREMARKET","REGULAR","POSTMARKET"];
  const edges=["01:00","08:50","09:00","14:30","21:00"].map(h=>"2026-11-30T"+h+":00Z").concat("2026-12-01T01:00:00Z");
  const hours={trade_date:"2026-11-30",windows:keys.map((session,i)=>({session,start:edges[i],end:edges[i+1]}))};
  await page.evaluate(hours=>{window.fetch=async()=>({ok:true,json:async()=>({report:null,market_hours:hours})});},hours);
  await page.click('[data-view="signals"]');
  await page.waitForFunction(()=>document.querySelector("#marketNow").textContent.includes("夜盘"));
  assert.match(await page.textContent("#marketWindows"),/北京 09:00–16:50/);
  await page.clock.runFor(2000);
  assert.match(await page.textContent("#marketNow"),/夜盘后休息/);
  assert.equal(await page.locator(".current-session").count(),0);
});

test("extended minutes are observation only and expire on screen", async t => {
  const page=await openPanel(t);
  await page.click('[data-view="signals"]');
  const sample={...report("TQQQ","盘前已完成分钟线。"),action:"WAIT",status:"OBSERVATION",session:"PREMARKET"};
  await respond(page,0,sample);
  assert.equal(await page.textContent("#signalStatus"),"盘前行情观察");
  assert.equal(await page.textContent("#sellStatus"),"常规盘评估");
  assert.match(await page.textContent("#signalsTable"),/99.00/);
  await page.clock.runFor(91000);
  assert.match(await page.textContent("#signalStatus"),/已过期/);
  assert.match(await page.textContent("#signalDetails"),/存档/);
});

test("VCP waits for the user's stock and never substitutes an ETF", async t=>{
  const page=await openPanel(t);
  await page.click('[data-view="signals"]');
  await page.selectOption("#signalStrategy","vcp");
  assert.match(await page.textContent("#signalStatus"),/选择/);
  assert.equal(await page.locator("#signalSymbol").isVisible(),false);
  await page.fill("#vcpSymbol","TQQQ.US");await page.locator("#vcpSelect button").click();
  assert.match(await page.textContent("#vcpInputHint"),/ETF/);
  await page.fill("#vcpSymbol","AAPL.US");await page.locator("#vcpSelect button").click();
  assert.equal(await page.inputValue("#vcpSymbol"),"AAPL");
  assert.equal(await page.evaluate(()=>localStorage.getItem("vcp-stock")),"AAPL");
  assert.equal(await page.evaluate(()=>pendingSignals.at(-1).url),"/signal/AAPL?strategy=vcp");
  assert.match(await page.textContent("#signalStatus"),/AAPL/);
});

test("broker snapshots populate the selected holding and distinguish an old market price",async t=>{
  const page=await openPanel(t);
  await page.evaluate(()=>{
    window.fetch=async url=>({ok:true,json:async()=>url.startsWith("/account/live/")?{
      status:"running",account:{read_at:new Date().toISOString(),currency:"USD",totals:{totalAssetValue:"12",totalCashBalance:"0"},
      positions:[{symbol:"TQQQ",book:"美股",quantity:"2"}]},quotes:{TQQQ:{price:"6",as_of:"2024-12-30T16:00:00-05:00"}}}:{report:null}});
  });
  await page.click('[data-view="signals"]');
  await page.waitForFunction(()=>document.querySelector("#brokerPosition").textContent.includes("2 股"));
  assert.match(await page.textContent("#brokerQuote"),/历史报价/);
  assert.equal(await page.textContent("#liveSignalToggle"),"停止持续读取");
});

test("09:35 strategy shows forward results and hides expired account quantities", async t => {
  const page=await openPanel(t);
  await page.click('[data-view="signals"]');
  await page.selectOption("#signalStrategy","opening0935");
  assert.match(await page.evaluate(()=>pendingSignals[1].url),/strategy=opening0935/);
  const sample={...report("TQQQ","半仓"),strategy_id:"opening0935-v1",
    opening:{previous:1,target:.5,vxn:19,median:20,vxn_date:"2025-01-01",pre:"MISSING"},
    sizing:{status:"CHECKS_PASSED",held:65,available:60,validated_allocation:{delta_quantity:-30,target_quantity:35}},
    forward_events:[{signal:start.toISOString(),earliest:start.toISOString(),qty:35,fill:100,
      after15_result:{avoided:70,missed:0,fees:5,net:65}}]};
  await respond(page,1,sample);
  assert.match(await page.textContent("#sellNote"),/50.00%/);
  assert.match(await page.textContent("#sizingRows"),/-30/);
  assert.match(await page.textContent("#forwardRows"),/3,500.00/);
  assert.match(await page.textContent("#forwardRows"),/65.00/);
  await page.clock.runFor(91000);
  assert.doesNotMatch(await page.textContent("#sizingRows"),/-30/);
  assert.match(await page.textContent("#forwardRows"),/65.00/);
});

test("slow response survives a polling interval and expires on screen", async t => {
  const page = await openPanel(t);
  await page.click('[data-view="signals"]');
  await page.clock.runFor(11000);
  assert.equal(await page.evaluate(() => pendingSignals.length), 1);
  await respond(page, 0, report("TQQQ", "slow report"));
  assert.equal(await page.textContent("#signalReason"), "slow report");
  await page.clock.runFor(90000);
  assert.equal(await page.textContent("#signalStatus"), "已过期 · 等待新信号");
  assert.match(await page.textContent("#sellStatus"), /存档/);
});

test("a timed-out fetch releases its slot and the next poll recovers", async t => {
  const page = await openPanel(t);
  await page.evaluate(() => {
    window.fetch = (url, options) => url.startsWith("/chart/")?Promise.resolve({ok:true,json:async()=>({status:"unavailable"})}):url.startsWith("/account/live/")?
      Promise.resolve({ok:true,json:async()=>({status:"stopped"})}):new Promise((resolve, reject) => {
      options.signal.addEventListener("abort", () => reject(new Error("timeout")), {once:true});
      pendingSignals.push({url, respond: report => resolve({ok:true, json:async () => ({report})})});
    });
  });
  await page.click('[data-view="signals"]');
  await page.clock.runFor(41000);
  assert.equal(await page.evaluate(() => pendingSignals.length), 2);
  await respond(page, 1, report("TQQQ", "recovered"));
  assert.equal(await page.textContent("#signalReason"), "recovered");
});

test("switching ticker or importing a file supersedes an in-flight poll", async t => {
  const page = await openPanel(t);
  await page.click('[data-view="signals"]');
  await page.selectOption("#signalSymbol", "QQQ");
  await respond(page, 1, report("QQQ", "current"));
  await respond(page, 0, report("TQQQ", "stale"));
  assert.equal(await page.textContent("#signalReason"), "current");
  await page.locator("details").filter({has:page.locator("#resume")}).evaluate(d=>{d.open=true;});
  await page.click("#resume");
  await page.setInputFiles("#signalFile", {name:"latest.json", mimeType:"application/json", buffer:Buffer.from(JSON.stringify(report("QQQ","manual")))});
  await page.waitForFunction(() => document.querySelector("#signalReason").textContent === "manual");
  await respond(page, 2, report("QQQ", "superseded"));
  assert.equal(await page.textContent("#signalReason"), "manual");
  await page.click("#resume");
  await respond(page, 3, null);
  assert.match(await page.textContent("#signalSource"), /未找到/);
});

test("drawdown uses only past peaks, including peaks before the chart window", async t => {
  const page = await openPanel(t);
  assert.equal(await page.textContent("#maxdd"), "50.00%");
  assert.match(await page.textContent("#draw"), /25.00%/);
  await page.click('[data-value="dd"]');
  await page.click('[data-value="63"]');
  assert.match(await page.textContent("#chartReadout"), /-25.00%/);
  await page.fill("#date", "2025-01-01");
  await page.dispatchEvent("#date", "change");
  assert.equal(await page.textContent("#maxdd"), "0.00%");
  assert.match(await page.textContent("#chartReadout"), /策略 0.00%/);
});

test("chart pointer uses cached history and redraws once within the same session", async t => {
  const page = await openPanel(t);
  const result = await page.evaluate(() => {
    const canvas = document.getElementById("chart");
    let reads = 0, paints = 0;
    for (const account of [REPLAY.symbols.TQQQ[3], REPLAY.symbols.TQQQ[0]]) {
      for (const row of account.daily) {
        const value = row[0];
        Object.defineProperty(row, 0, { get() { reads++; return value; } });
      }
    }
    const ctx = canvas.getContext("2d"), clear = ctx.clearRect.bind(ctx);
    ctx.clearRect = (...args) => { paints++; clear(...args); };
    const clientX = canvas.getBoundingClientRect().left + Number(canvas.dataset.left) + 2;
    for (let i=0; i<20; i++) canvas.dispatchEvent(new PointerEvent("pointermove",{clientX}));
    return {reads, paints};
  });
  assert.deepEqual(result, {reads:0, paints:1});
});

test('hot & user symbols load different candles; a stale response cannot replace the selected stock',async t=>{
  const page=await openPanel(t); await page.evaluate(()=>{const prev=fetch;window.chartReplies={};window.fetch=(u,o)=>u.startsWith('/chart/')?new Promise(resolve=>window.chartReplies[u.slice(7)]=()=>resolve({ok:true,json:async()=>({symbol:u.slice(7),status:'ok',candles:[[1735833600,10,12,9,11,250]]})})):prev(u,o);});
  await page.click('[data-view="signals"]');await page.click('#hotList button:text-is("AAPL")');await page.fill('#minuteInput','AMD.US');await page.click('#minutePick button');
  await page.evaluate(()=>{chartReplies.AMD();chartReplies.AAPL();});await page.waitForSelector('#stockCandles:visible');assert.match(await page.textContent('#stockChartTitle'),/AMD/);assert.match(await page.textContent('#candleReadout'),/250/);
  assert.deepEqual(await page.evaluate(()=>JSON.parse(localStorage.getItem('desk-watch-v1'))),['AMD']);await page.click('#removeOwn');assert.doesNotMatch(await page.textContent('#ownList'),/AMD/);
});

test('only a current completed VCP entry with verified flat holdings navigates, with no broker order call',async t=>{
  const page=await openPanel(t);await page.evaluate(()=>{window.ordersSent=0;window.isFlat=false;window.newSignal=false;window.fetch=async u=>{
    if(u.startsWith('/trade/')){ordersSent++;throw Error('unexpected order action');}
    const v={symbol:'AAPL',status:'ok',rule:'vcp-close-entry-v3',fee_per_order:1,resistance:{price:104,date:'2024-12-01',crossed:false},next_full:true,state:'测试收盘',entry_kind:newSignal?'突破':null,entry_low:95,depths:[.1,.05],pivot:99,support:95,close:101,as_of:'2024-12-31',confirmed_at:'2024-12-31T21:30:00Z',expires_at:'2025-01-02T21:00:00Z',candles:[['2024-12-31',98,102,97,101,45]]};
    const r=u==='/account/live/state'?{status:'running',account:{read_at:new Date().toISOString(),currency:'USD',us_positions_verified:isFlat,incomplete:!isFlat,totals:{totalAssetValue:'7000',totalCashBalance:'6000'},positions:[]},quotes:{AAPL:{ask:'101',as_of:new Date().toISOString()}}}:u.includes('?strategy=vcp')?{report:null,vcp:v,market_hours:{windows:[{session:'REGULAR',start:'2025-01-02T14:30:00Z',end:'2025-01-02T21:00:00Z'}]}}:{status:'unavailable'};return {ok:true,json:async()=>r};};});
  await page.click('[data-view="signals"]');await page.selectOption('#signalStrategy','vcp');await page.fill('#vcpSymbol','AAPL');await page.click('#vcpSelect button');await page.waitForSelector('#stockCandles:visible');assert.equal(await page.locator('#entryNotice').isVisible(),false);
  await page.evaluate(()=>{newSignal=true;});await page.clock.runFor(11000);assert.match(await page.textContent('#entryInfo'),/待核实空仓/);assert.equal(await page.locator('#trade').isVisible(),false);
  await page.evaluate(()=>{isFlat=true;});await page.clock.runFor(1100);await page.waitForSelector('#vcpDraft:visible');assert.equal(await page.inputValue('[name=symbol]'),'AAPL');assert.equal(await page.inputValue('[name=side]'),'buy');assert.equal(await page.inputValue('[name=price]'),'101.0000');await page.fill('#riskBuffer','.10');assert.equal(await page.inputValue('[name=qty]'),'3');assert.equal(await page.evaluate(()=>ordersSent),0);
  assert.match(await page.textContent('#draftMath'),/0\.49R/);
  await page.fill('[name=price]','104');assert.equal(await page.inputValue('[name=qty]'),'');assert.match(await page.textContent('#draftMath'),/等回踩/);
  await page.selectOption('#exitPlan','trend');assert.equal(await page.inputValue('[name=qty]'),'2');assert.match(await page.textContent('#draftMath'),/持有突破计划/);
  await page.click('#resetDraft');await page.click('[data-view="signals"]');await page.clock.runFor(11000);assert.equal(await page.locator('#signals').isVisible(),true);assert.equal(await page.evaluate(()=>ordersSent),0);
});
test("account card distinguishes a competing reader, first snapshot, and failure",async t=>{
  const page=await openPanel(t);
  await page.evaluate(()=>{window.brokerState={status:"error",message:"另一个本机交易台已在持续读取，请使用正在运行的交易台。"};window.fetch=async()=>({ok:true,json:async()=>window.brokerState});});
  await page.click('[data-view="account"]');await page.clock.runFor(1000);
  assert.match(await page.textContent('#accountTitle'),/其他交易台正在读取/);
  assert.match(await page.textContent('#accountStatus'),/停止持续读取/);
  assert.equal(await page.locator('#readAccount').isDisabled(),true);
  assert.equal(await page.textContent('#liveAccountToggle'),'重试连接');
  await page.evaluate(()=>{brokerState={status:'running'};});await page.clock.runFor(1000);
  assert.match(await page.textContent('#accountTitle'),/已连接.*等待/);
  await page.evaluate(()=>{brokerState={status:'running',account:{read_at:'2025-01-02T16:00:00Z',currency:'USD',totals:{},positions:[]}};});
  await page.clock.runFor(1000);assert.match(await page.textContent('#accountTitle'),/持续读取中/);
  await page.evaluate(()=>{brokerState.account_error='模拟：账户更新超时';});await page.clock.runFor(1000);
  assert.match(await page.textContent('#accountTitle'),/更新中断/);assert.match(await page.textContent('#accountStatus'),/超时/);
});
test("minute chart includes the preceding day and lets the user choose a historical date",async t=>{
 const p=await openPanel(t);await p.evaluate(()=>{const orig=fetch;window.fetch=(u,o)=>u.startsWith('/chart/')?Promise.resolve({ok:true,json:async()=>({status:'ok',symbol:u.slice(7),candles:[[1735743600,9,10,8,9,12],[1735826400,10,12,9,11,5]]})}):orig(u,o);});
 await p.click('[data-view="signals"]');await p.waitForSelector('#stockCandles:visible');assert.match(await p.textContent('#chartMessage'),/2 根.*2 个日期/);
 const hover=await p.locator('#stockCandles').evaluate(cv=>{
   const ctx=cv.getContext('2d'),stroke=ctx.stroke.bind(ctx);let strokes=0;
   ctx.stroke=(...args)=>{strokes++;return stroke(...args);};
   const at=x=>cv.dispatchEvent(new PointerEvent('pointermove',{clientX:cv.getBoundingClientRect().left+x}));
   at(12);const first=strokes;at(13);const repeated=strokes;
   at(cv.clientWidth-73);const next=strokes;
   ctx.stroke=stroke;return {first,repeated,next};
 });
 assert.ok(hover.first>0);assert.equal(hover.repeated,hover.first);assert.ok(hover.next>hover.first);
 await p.selectOption('#minuteRange','2025-01-01');assert.match(await p.textContent('#chartMessage'),/1 根/);assert.match(await p.textContent('#candleReadout'),/量 12 股/);
});
test("HTML and malformed JSON replies never expose a parser error or erase the loaded chart",async t=>{
 const p=await openPanel(t);await p.evaluate(()=>{const orig=fetch;window.replyKind='ok';window.fetch=(u,o)=>!u.startsWith('/account/live/history')?orig(u,o):Promise.resolve(replyKind==='ok'?new Response(JSON.stringify({status:'ok',symbol:'AZTA',candles:[[1735743600,9,10,8,9,12]]}),{headers:{'Content-Type':'application/json'}}):new Response('<!DOCTYPE html>',{status:replyKind==='html'?403:200,headers:{'Content-Type':replyKind==='html'?'text/html':'application/json'}}));});
 await p.click('[data-view="signals"]');await p.fill('#minuteInput','AZTA');await p.click('#minutePick button');await p.selectOption('#minuteSource','broker');await p.waitForSelector('#stockCandles:visible');
 for(const [kind,reason] of [['html','拒绝'],['bad','未返回有效数据']]){await p.evaluate(k=>window.replyKind=k,kind);await p.click('#refreshHistory');await p.waitForFunction(t=>document.querySelector('#chartMessage').textContent.includes(t),reason);assert.equal(await p.locator('#stockCandles').isVisible(),true);assert.doesNotMatch(await p.textContent('#chartMessage'),/Unexpected|DOCTYPE/);}
});
test("VCP live prices follow fresh same-session quotes without turning ticks into buy signals",async t=>{
 const p=await openPanel(t);await p.evaluate(()=>{window.px=40;window.lag=0;const original=fetch;window.fetch=async(u,o)=>{
  const now=Date.now(),at=new Date(now-window.lag).toISOString();
  if(u==='/account/live/state')return {ok:true,json:async()=>({status:'running',quotes:{AZTA:{symbol:'AZTA',price:px,as_of:at}},quote_read_at:new Date(now).toISOString()})};
  if(u.includes('?strategy=vcp'))return {ok:true,json:async()=>({market_hours:{windows:[{session:'REGULAR',start:'2025-01-02T14:30:00Z',end:'2025-01-02T21:00:00Z'}]},vcp:{symbol:'AZTA',status:'ok',as_of:'2024-12-31',state:'只观察',pivot:41,depths:[],candles:[['2024-12-31',40,42,39,40,1000]]}})};
  return original(u,o);};});
 await p.click('[data-view="signals"]');await p.selectOption('#signalStrategy','vcp');await p.fill('#vcpSymbol','AZTA');await p.click('#vcpSelect button');await p.clock.runFor(1100);
 assert.match(await p.textContent('#vcpLiveBadge'),/本时段/);assert.match(await p.textContent('#vcpLivePrice'),/40.00/);
 const dailyRow=await p.locator('#signalDetails div').first().elementHandle();
 assert.match(await p.textContent('#vcpQuoteDistance'),/-2\.44%/);
 await p.evaluate(()=>px=42);await p.clock.runFor(1100);assert.match(await p.textContent('#vcpLivePrice'),/42.00/);
 assert.match(await p.textContent('#vcpQuoteDistance'),/\+2\.44%/);
 assert.equal(await dailyRow.evaluate(node=>node.isConnected),true);
 assert.equal(await p.locator('#vcpLiveTrace').isVisible(),true);assert.equal(await p.locator('#entryNotice').isVisible(),false);
 await p.evaluate(()=>lag=65000);await p.clock.runFor(1100);assert.match(await p.textContent('#vcpLiveBadge'),/历史/);assert.equal(await p.locator('#vcpLiveTrace').isVisible(),false);
 assert.equal(await p.locator('#vcpQuoteDetails').isVisible(),false);
 await p.fill('#vcpSymbol','XYZ');await p.click('#vcpSelect button');await p.clock.runFor(600);assert.equal(await p.textContent('#vcpLivePrice'),'—');
});

test("post-fill App card matches broker id, preserves VCP stop, handles partial and complete fills without placing exits",async t=>{
 const p=await openPanel(t);await p.evaluate(()=>{window.filledNow=0;window.tradeOps=[];window.chartDesk.targetPlan=(symbol,signal)=>symbol==="AZTA"&&signal==="AZTA:fixture"?{price:108,date:"2024-12-10",crossed:false}:null;const old=fetch,id='8100000000000000001',serial='8000000000000000001';window.fetch=async(u,o)=>{
 if(!u.startsWith('/trade/'))return old(u,o);let a=u.slice(7);tradeOps.push(a);
 const item={id,side:'buy',symbol:'AZTA',qty:'10',avg:filledNow===10?'101':'100',filled:filledNow,status:filledNow===10?'全部成交':'已报',price:'103',cancelable:false};
 const vcp={stop:'95',signal_id:'AZTA:fixture',exit_plan:'resistance',resistance:{price:108,date:'2024-12-10',crossed:false}};
 const value=a==='today'?{page:1,more:false,rows:[{...item,id:'8200000000000000001',filled:10},item]}:a==='journal'?{rows:[]}:a==='preview'?{...item,action:'place',token:'test',vcp}:{serial,state:'ack',broker_id:id,message:'测试已受理',vcp};return {ok:true,json:async()=>value};};});
 await p.click('[data-view="trade"]');await p.fill('[name=symbol]','AZTA');await p.fill('[name=qty]','10');await p.fill('[name=price]','103');await p.click('#previewOrder');await p.fill('#tradePassword','test');await p.click('#sendOrder');
 await p.waitForFunction(()=>document.querySelector('#exitNotice').textContent.includes('暂无已成交'));assert.equal(await p.locator('#exitBody').isVisible(),false);
 await p.evaluate(()=>filledNow=3);await p.clock.runFor(10500);assert.equal(await p.inputValue('#exitStop'),'95');assert.equal(await p.locator('#exitStop').isDisabled(),true);assert.match(await p.textContent('#exitText'),/累计成交 3 股/);assert.match(await p.textContent('#exitText'),/110.*不是止盈/);
 await p.fill('#exitRemaining','3');assert.equal(await p.locator('#exitTarget').isVisible(),false);
 assert.match(await p.textContent('#exitText'),/108.*2024-12-10.*1\.60R.*减 1 股，保留 2 股/);
 await p.click('#exitReduced');assert.match(await p.textContent('#exitText'),/已登记首次减仓/);
 await p.evaluate(()=>filledNow=10);await p.clock.runFor(10100);assert.equal(await p.inputValue('#exitRemaining'),'');assert.match(await p.textContent('#exitText'),/113.*不是止盈/);assert.equal(await p.evaluate(()=>tradeOps.filter(a=>a==='confirm').length),1);
});

test("journal restores broker fills and original VCP terms after clearing browser storage",async t=>{
  const p=await openPanel(t);
  await p.evaluate(()=>{
    localStorage.clear();
    const old=fetch;
    window.tradeOps=[];
    const order={serial:'8000000000000000001',broker_id:'8100000000000000001',side:'buy',action:'place',
      symbol:'AAPL',qty:5,filled:3,avg:'100.50',checked:1735833000,created:1735832900,note:'部分成交',
      signal:'AAPL:fixture',plan:{signal_id:'AAPL:fixture',exit_plan:'resistance',stop:'95',
      resistance:{price:111,date:'2024-12-10',crossed:false}}};
    window.fetch=async(u,o)=>{
      if(!u.startsWith('/trade/'))return old(u,o);
      tradeOps.push(u);
      return {ok:true,json:async()=>({rows:[order]})};
    };
  });
  await p.click('[data-view="trade"]');await p.click('#loadJournal');
  await p.click('#journalRows button:text("App 填单卡")');
  assert.equal(await p.inputValue('#exitStop'),'95');
  assert.equal(await p.locator('#exitStop').isDisabled(),true);
  assert.match(await p.textContent('#exitText'),/累计成交 3 股，均价 \$100.5/);
  assert.match(await p.textContent('#exitText'),/111.*2024-12-10/);
  await p.fill('#exitRemaining','3');await p.click('#exitReduced');
  await p.click('#journalRows button:text("App 填单卡")');
  assert.match(await p.textContent('#exitText'),/已登记首次减仓/);
  assert.equal(await p.evaluate(()=>tradeOps.includes('/trade/confirm')),false);
});

test("resistance uses only confirmed pre-breakout highs and records when a close has crossed",async t=>{
  const p=await openPanel(t);
  const result=await p.evaluate(()=>{
    const days=[98,99,110,99,100,97,99,106,97,99,150,180].map((h,i)=>["2024-12-"+String(i+1).padStart(2,"0"),95,h,90,95,500]);
    const signal={candles:days,pivot:100,breakout_date:"2024-12-11",as_of:"2024-12-11"};
    const before=chartDesk.resistance(signal);
    days[11][4]=170;
    const after=chartDesk.resistance(signal);
    days[10][4]=108;
    return [before,after,chartDesk.resistance(signal),chartDesk.resistance({...signal,pivot:120})];
  });
  assert.deepEqual(result,[{price:106,date:"2024-12-08",crossed:false},{price:106,date:"2024-12-08",crossed:false},{price:106,date:"2024-12-08",crossed:true},null]);
});

test("old closed report does not override the current open; a fresh warm-up explains its time",async t=>{
  const p=await openPanel(t);await p.clock.setSystemTime(new Date("2026-11-30T14:33:00Z"));
  await p.click('[data-view="signals"]');
  const result=await p.evaluate(()=>{
    const edges=["01:00","08:50","09:00","14:30","21:00"].map(h=>"2026-11-30T"+h+":00Z").concat("2026-12-01T01:00:00Z");
    liveHours={trade_date:"2026-11-30",windows:["OVERNIGHT","BREAK","PREMARKET","REGULAR","POSTMARKET"].map((session,i)=>({session,start:edges[i],end:edges[i+1]}))};
    const report={version:"intraday-v1",ticker:"TQQQ",status:"WAITING",action:"WAIT",generated_at:"2026-11-26T05:00:00Z",session:"CLOSED",reason:"当前休市",snapshots:[]};
    acceptSignal(report);renderSignal();const stale=$("sellNote").textContent;
    acceptSignal({...report,status:"READY",session:"REGULAR",action:"WATCH_RISK",valid_until:"2026-11-30T15:00:00Z"});
    renderSignal();const oldRisk=$("sellStatus").textContent;
    acceptSignal({...report,status:"INPUT_ERROR",session:"UNKNOWN",generated_at:"2026-11-30T14:32:30Z",reason:"合成测试：风控配置读取失败"});
    renderSignal();const input=[$("signalStatus").textContent,$("signalReason").textContent];
    acceptSignal({...report,status:"UNAVAILABLE",generated_at:"2026-11-30T14:32:30Z",session:"REGULAR",reason:"本交易日已完成分钟线不足 21 根，等待指标形成"});renderSignal();
    return [stale,$("signalStatus").textContent,$("signalReason").textContent,oldRisk,input];
  });
  assert.match(result[0],/已开盘/);assert.match(result[1],/等待分钟指标/);assert.match(result[2],/22:51/);
  assert.equal(result[3],"等待本时段报告");
  assert.deepEqual(result[4],["策略输入异常","合成测试：风控配置读取失败"]);
});

test("opening checks for a new run immediately and waits for its own first report", async t=>{
  const page=await openPanel(t);
  await page.clock.setSystemTime(new Date("2026-11-30T14:29:54Z"));
  await page.evaluate(()=>{
    const edges=["01:00","08:50","09:00","14:30","21:00"].map(h=>"2026-11-30T"+h+":00Z").concat("2026-12-01T01:00:00Z");
    const hours={trade_date:"2026-11-30",windows:["OVERNIGHT","BREAK","PREMARKET","REGULAR","POSTMARKET"].map((session,i)=>({session,start:edges[i],end:edges[i+1]}))};
    const stopped={version:"intraday-v1",ticker:"TQQQ",status:"STOPPED",action:"WAIT",session:"REGULAR",
      generated_at:"2026-11-27T15:00:00Z",reason:"旧监测已停止",snapshots:[]};
    window.signalReads=0;
    const original=window.fetch;
    window.fetch=(url,options)=>{
      if(url!=="/signal/TQQQ")return original(url,options);
      signalReads++;
      const reply=data=>({ok:true,json:async()=>({...data,market_hours:hours})});
      if(signalReads===1)return Promise.resolve(reply({report:stopped}));
      return new Promise(resolve=>{window.publishSignal=data=>resolve(reply(data));});
    };
  });
  await page.click('[data-view="signals"]');
  await page.waitForFunction(()=>$("marketNow").textContent.includes("盘前"));
  await page.clock.runFor(7000);
  assert.equal(await page.evaluate(()=>signalReads),2);
  assert.equal(await page.textContent("#signalStatus"),"常规盘 · 等待本轮报告");
  assert.equal(await page.textContent("#sellStatus"),"等待本时段报告");
  await page.evaluate(()=>publishSignal({report:null,awaiting_first_report:true}));
  await page.waitForFunction(()=>$("signalStatus").textContent==="等待本轮首份报告");
  assert.equal(await page.textContent("#signalDetails"),"");

  await page.clock.runFor(10000);
  await page.evaluate(()=>publishSignal({report:{version:"intraday-v1",ticker:"TQQQ",
    status:"UNAVAILABLE",action:"WAIT",session:"REGULAR",generated_at:new Date().toISOString(),
    reason:"分钟线不足 21 根",snapshots:[]}}));
  await page.waitForFunction(()=>$("signalStatus").textContent.includes("等待分钟指标"));
  assert.match(await page.textContent("#signalReason"),/22:51/);
});

test("account history presents verified statement P&L separately from unconfirmed cash flows",async t=>{
  const p=await browser.newPage();t.after(()=>p.close());
  const state={context:"test",observations:[
    {day:"2025-01-02",stamp:"2025-01-02T16:00:00Z",nav:700000},
    {day:"2025-01-03",stamp:"2025-01-03T16:00:00Z",start:"2025-01-02T16:00:00Z",nav:785000,flow:null}],
    statements:[{day:"2025-01-02",opening:700000,closing:779000,flow:80000,pnl:-1000}]};
  await p.route(origin+"/**",async route=>{
    const name=new URL(route.request().url()).pathname;
    if(name==="/state"||name==="/flow"){
      if(name==="/flow"){
        const body=route.request().postDataJSON();
        assert.equal(body.context,"test");assert.equal(body.amount,"800");
        Object.assign(state.observations[1],{flow:80000,pnl:5000});
      }
      return route.fulfill({json:state});
    }
    const file={"/":"账户盈亏.html","/history.js":"account_history.js","/terminal.css":"terminal.css"}[name];
    if(!file)return route.abort();
    return route.fulfill({path:path.join(panel,file),contentType:name==="/"?"text/html; charset=utf-8":name.endsWith(".js")?"text/javascript":"text/css"});
  });
  await p.goto(origin);await p.selectOption("#range","all");
  assert.match(await p.textContent("#total"),/尚无/);
  await p.fill('#rows input',"800");await p.click('#rows button');
  await p.waitForFunction(()=>document.querySelector("#total").textContent.includes("$50.00"));
  await p.clock.setFixedTime(new Date("2025-02-01T16:00:00Z"));
  await p.selectOption("#range","30");
  assert.match(await p.textContent("#total"),/尚无/);
  assert.equal(await p.locator("#rows tr").count(),1);
  assert.equal(await p.locator("#plot rect").count(),0);
  await p.selectOption("#range","all");
  await p.selectOption("#source","statements");assert.match(await p.textContent("#total"),/-\$10\.00/);
  assert.equal(await p.locator("#plot rect").count(),1);
});
