"use strict";
const $ = id => document.getElementById(id);
const money = value => value.toLocaleString("en-US",{style:"currency",currency:"USD"});
const pct = value => (value*100).toFixed(2)+"%";
const signed = (v,fmt) => (v>0?"+":"")+fmt(v);
const notes = ["首日以可用整股买入，后续持有，现金分红留在账户。",
 "TQQQ 和 QQQ 的均价、均线及五分钟动量同时走弱时观察卖出，同时转强时买回。",
 "早盘部分按前日 VXN 相对中位数调仓，突破部分等待 QQQ 同向突破并放量。两部分独立使用现金。",
 "前日 VXN 与此前20日中位数之比达到90%时目标半仓，超过100%时目标空仓；减仓同时检查盘前条件。",
 "沿用早盘规则。收盘前10分钟若 QQQ 含息跌幅达到1%且低于日内均价，减掉约一半现有股数。"];
const data = window.REPLAY;
if (data) $("replayOrderFee").textContent=String(data.order_fee ?? 5);
const state = {day:0,metric:"nav",range:"all",page:0,hover:null,view:"replay"};
const signalState = {manual:false,payload:null,note:"",sequence:0,request:null,awaitingFirst:false,
  nextBoundary:Infinity,sessionBoundary:Infinity};
const hosted = location.protocol==="http:" && location.hostname==="127.0.0.1";
// Reversible desk-only switch. Existing data, CLI rules and saved reports remain intact.
const archivedStrategies = localStorageFlag("ky-show-archived-strategies");
function localStorageFlag(key){try{return localStorage.getItem(key)==="1";}catch{return false;}}
$("toggleArchived").textContent=archivedStrategies?"隐藏旧策略":"恢复旧策略";
$("toggleArchived").onclick=()=>{
  try{
    if(archivedStrategies)localStorage.removeItem("ky-show-archived-strategies");
    else localStorage.setItem("ky-show-archived-strategies","1");
    location.reload();
  }catch{$("toggleArchived").textContent="无法保存设置，请允许本机存储。";}
};
if(!archivedStrategies){
  const replay=$("strategy"),mode=$("signalStrategy");
  for(const option of [...replay.options])if(!["0","5"].includes(option.value))option.remove();
  replay.value="0";
  mode.querySelector('[value="opening0935"]').remove();
  mode.querySelector('[value="intraday"]').textContent="分钟 K 线";
  $("signalFile").closest("details").hidden=true;
}
let vcpSymbol="";
function vcpTicker(value){
  const symbol=value.trim().toUpperCase().replace(/\.US$/,"").replace(".","-");
  return /^[A-Z]{1,6}(?:-[A-Z])?$/.test(symbol)?symbol:"";
}
try{
  const saved=vcpTicker(localStorage.getItem("vcp-stock")||"");
  if(!["TQQQ","QQQ"].includes(saved))vcpSymbol=saved;
}catch{}
$("vcpSymbol").value=vcpSymbol;
const signalTicker=()=>$("signalStrategy").value==="vcp"?vcpSymbol:$("signalSymbol").value;
let snapshotLive=false, showingLiveStatus=false;
let accountSnapshot=null,liveBroker={status:"stopped"},liveBusy=false,liveVersion=0,oneShotBusy=false;
function clearAccountSnapshot(){
  accountSnapshot=null;snapshotLive=false;showingLiveStatus=false;
  $("accountTitle").textContent="账户尚未连接";
  $("accountStatus").textContent=hosted?"点击读取打开本机窗口，已加密保存的资料会自动填入。":"请双击“启动交易台.cmd”，在本地服务中读取正式账户。";
  $("accountTotals").replaceChildren();
  $("accountRows").replaceChildren();
  $("accountPositions").hidden=true;
  $("clearAccount").hidden=true;
  document.querySelector(".connection").lastChild.textContent="uSMART 未连接";
}
$("clearAccount").onclick=()=>{clearAccountSnapshot();renderSignal();};
$("readAccount").disabled=!hosted;
clearAccountSnapshot();
$("readAccount").onclick=async()=>{
  oneShotBusy=true;
  clearAccountSnapshot();
  const button=$("readAccount");
  button.disabled=true;
  $("accountStatus").textContent="请在弹出的本机窗口完成一次只读查询。";
  try{
    const res=await fetch("/account/read",{method:"POST",headers:{"X-Account-Action":"local-dialog"},cache:"no-store"});
    if(!res.ok)throw Error(res.status===409?"已有账户输入窗口，请先完成或关闭它。":"无法打开账户读取窗口，请重新启动交易台。");
    const data=await res.json();
    if(data.status==="cancelled"){$("accountStatus").textContent="已取消读取。";return;}
    if(data.status!=="ok")throw Error(data.message||"未能读取账户。");
    presentAccount(data,false);renderSignal();
  }catch(err){clearAccountSnapshot();$("accountStatus").textContent=err.message||"本次读取未完成。";}
  finally{oneShotBusy=false;renderSignal();}
};
function presentAccount(data,continuous){
    accountSnapshot=data;snapshotLive=continuous;
    $("accountRows").replaceChildren();
    $("accountTitle").textContent="账户资产";
    $("accountStatus").textContent="盈立查询时间 "+formatTime(data.read_at)+"（北京）";
    const unit=data.currency||"币种未返回";
    const num=v=>v==null?"—":String(v);
    pairs($("accountTotals"),[["净资产",num(data.totals.totalAssetValue)+" "+unit],
      ["现金余额",num(data.totals.totalCashBalance)+" "+unit],["证券市值",num(data.totals.totalMarketValue)+" "+unit]]);
    for(const p of data.positions)tableRow($("accountRows"),[p.book,p.symbol,p.currency||"—",num(p.quantity),num(p.cost),num(p.value),num(p.unrealized),num(p.today)]);
    if(!data.positions.length)emptyRow($("accountRows"),8,data.incomplete?"持仓明细未完整返回":"未返回美股持仓");
    $("accountNote").textContent=data.incomplete?"部分持仓明细缺失，请与盈立 App 核对。":"账户合计包含券商汇总的各市场资产。表中仅列美股市场持仓。";
    $("accountPositions").hidden=false;
    $("clearAccount").hidden=continuous;
    document.querySelector(".connection").lastChild.textContent=continuous?"uSMART 持续读取":"uSMART 已读取快照";
}
window.addEventListener("pagehide",clearAccountSnapshot);
const pageSize=8;
let playback=null;

function pairs(container,items){
  while(container.childElementCount>items.length)container.lastElementChild.remove();
  for(const [index,[label,value]] of items.entries()){
    let row=container.children[index];
    if(!row){
      row=document.createElement("div");
      row.append(document.createElement("dt"),document.createElement("dd"));
      container.append(row);
    }
    const detail=String(value??"");
    if(row.firstChild.textContent!==label)row.firstChild.textContent=label;
    if(row.lastChild.textContent!==detail)row.lastChild.textContent=detail;
  }
}
function tableRow(body,values){
  const row=body.insertRow();
  for(const value of values) row.insertCell().textContent=value;
  return row;
}
function emptyRow(body,count,message){
  const cell=body.insertRow().insertCell();cell.colSpan=count;cell.className="empty";cell.textContent=message;
}
function colored(node,value,formatted){
  node.textContent=formatted;node.classList.toggle("up",value>0);node.classList.toggle("down",value<0);
}
function activeAccount(){return data.symbols[$("symbol").value][$("strategy").value];}
const replaySeries = new WeakMap();
function accountSeries(account){
  if(replaySeries.has(account))return replaySeries.get(account);
  const series={nav:[],dd:[],maxDrawdown:[]};
  let peak=account.units?1:data.initial;
  let worst=0;
  for(const [i,[equity]] of account.daily.entries()){
    const level=account.units?account.units[i]:equity;
    peak=Math.max(peak,level);
    const drawdown=level/peak-1;
    worst=Math.max(worst,-drawdown);
    series.nav.push(equity);
    series.dd.push(drawdown);
    series.maxDrawdown.push(worst);
  }
  replaySeries.set(account,series);
  return series;
}
function dayIndex(value){
  let lo=0,hi=data.dates.length;
  while(lo<hi){const mid=(lo+hi)>>1;if(data.dates[mid]<=value)lo=mid+1;else hi=mid;}
  return Math.max(0,lo-1);
}
function drawOrders(){
  const side=$("side").value;
  const eligible=activeAccount().orders.filter(o=>o[0]<=state.day&&(side==="all"||(side==="buy"?o[2]>0:o[2]<0))).reverse();
  const pages=Math.max(1,Math.ceil(eligible.length/pageSize));
  state.page=Math.min(state.page,pages-1);
  const body=$("orders");body.replaceChildren();
  for(const [day,time,qty,price,fee,pnl] of eligible.slice(state.page*pageSize,(state.page+1)*pageSize)){
    const rule=Number($("strategy").value);
    let trigger="早盘 VXN 调仓";
    if(rule===5)trigger="每月首个交易日定投";
    else if(day===0&&time==="09:30")trigger="初始建仓";
    else if(rule===1)trigger=qty>0?"双标的转强":"双标的走弱";
    else if(rule===2&&time!=="09:35")trigger=qty>0?"放量向上突破":"放量向下突破";
    else if(rule===4&&time!=="09:35")trigger="尾盘风险减半";
    const row=tableRow(body,[data.dates[day]+" "+time,qty>0?"买入":"卖出",trigger,Math.abs(qty),money(price),
                             money(Math.abs(qty)*price),money(fee),pnl===null?"—":signed(pnl,money)]);
    if(pnl!==null)colored(row.cells[7],pnl,signed(pnl,money));
  }
  if(!eligible.length)emptyRow(body,8,"截至所选日期没有符合条件的模拟成交");
  $("orderCount").textContent=eligible.length+" 笔 · 第 "+(state.page+1)+" / "+pages+" 页";
  $("newer").disabled=state.page===0;$("older").disabled=state.page+1>=pages;
}
function drawChart(){
  if(!data||state.view!=="replay")return;
  const canvas=$("chart"),rect=canvas.getBoundingClientRect(),ctx=canvas.getContext("2d");
  if(rect.width<20)return;
  const w=rect.width,h=rect.height,scale=window.devicePixelRatio||1;
  const width=Math.round(w*scale),height=Math.round(h*scale);
  if(canvas.width!==width)canvas.width=width;
  if(canvas.height!==height)canvas.height=height;
  ctx.setTransform(scale,0,0,scale,0,0);ctx.clearRect(0,0,w,h);ctx.lineWidth=1;
  const first=state.range==="all"?0:Math.max(0,state.day-Number(state.range)+1);
  const hold=data.symbols[$("symbol").value][0];
  const account=activeAccount(),cashBenchmark=account.principal;
  const reference=cashBenchmark?(state.metric==="nav"?cashBenchmark:cashBenchmark.map(()=>0)):accountSeries(hold)[state.metric];
  const series=[accountSeries(account)[state.metric],reference];
  const format=state.metric==="nav"?money:pct;
  let min=Infinity,max=-Infinity;
  for(let i=first;i<=state.day;i++){
    min=Math.min(min,series[0][i],series[1][i]);
    max=Math.max(max,series[0][i],series[1][i]);
  }
  const pad=(max-min)*.08||(state.metric==="nav"?1:.01);min-=pad;max+=pad;
  if(state.metric==="dd")max=0;
  const left=w<480?54:66,right=w-10,top=11,bottom=h-28,span=state.day-first;
  const x=i=>left+(right-left)*(span?i/span:0);
  const y=v=>bottom-(bottom-top)*(v-min)/(max-min||1);
  ctx.font="12px 'Microsoft YaHei',sans-serif";ctx.textAlign="right";
  for(let i=0;i<5;i++){
    const value=min+(max-min)*i/4,py=y(value);
    ctx.strokeStyle="#e1e9eb";ctx.beginPath();ctx.moveTo(left,py);ctx.lineTo(right,py);ctx.stroke();
    ctx.fillStyle="#526872";ctx.fillText(state.metric==="nav"?"$"+Math.round(value).toLocaleString("en-US"):(value*100).toFixed(1)+"%",left-6,py+4);
  }
  for(const k of [1,0]){
    ctx.strokeStyle=k?"#778ca2":"#007966";ctx.fillStyle=ctx.strokeStyle;ctx.lineWidth=k?1.6:2.2;ctx.setLineDash(k?[5,3]:[]);
    ctx.beginPath();ctx.moveTo(x(0),y(series[k][first]));
    for(let i=first+1;i<=state.day;i++)ctx.lineTo(x(i-first),y(series[k][i]));
    ctx.stroke();
    if(!span){ctx.beginPath();ctx.arc(left,y(series[k][first]),3,0,Math.PI*2);ctx.fill();}
  }
  ctx.setLineDash([]);ctx.fillStyle="#50656e";ctx.textAlign="left";ctx.fillText(data.dates[first],left,h-5);
  if(span){ctx.textAlign="right";ctx.fillText(data.dates[state.day],right,h-5);}
  const focus=state.hover===null?state.day:Math.min(state.day,Math.max(first,state.hover));
  if(state.hover!==null){
    const px=x(focus-first);ctx.strokeStyle="#57737e";ctx.lineWidth=1;ctx.beginPath();ctx.moveTo(px,top);ctx.lineTo(px,bottom);ctx.stroke();
  }
  const benchmark=cashBenchmark?"累计投入本金":"直接持有";
  $("benchmarkName").textContent=benchmark;
  $("chartReadout").textContent=data.dates[focus]+"　策略 "+format(series[0][focus])+"　"+benchmark+" "+format(series[1][focus]);
  canvas.dataset.first=first;canvas.dataset.left=left;canvas.dataset.right=right;
  canvas.setAttribute("aria-label","所选策略和"+benchmark+"的"+(state.metric==="nav"?"收盘净值":"收盘回撤")+"，截至 "+data.dates[state.day]);
}
function draw(){
  const rule=Number($("strategy").value),account=activeAccount(),i=state.day;
  const [equity,cash,qty,close,owed,unrealized]=account.daily[i];
  const dca=rule===5,prev=i?account.daily[i-1][0]:dca?0:data.initial;
  const principal=dca?account.principal[i]:data.initial,profit=equity-principal;
  const dailyProfit=equity-prev-(dca?account.flows[i]:0);
  const dailyReturn=dca?account.units[i]/(i?account.units[i-1]:1)-1:equity/prev-1;
  const series=accountSeries(account);
  const [vxn,median,pre,prefix,minutes]=data.market[i],targets=dca?[1]:account.targets[i];
  $("equity").textContent=money(equity);
  colored($("net"),profit,dca?"累计盈亏 "+signed(profit,money):"累计 "+signed(equity/data.initial-1,pct));
  colored($("dayPnl"),dailyProfit,signed(dailyProfit,money));$("dayPct").textContent="当日 "+signed(dailyReturn,pct);
  $("exposure").textContent=pct(qty*close/equity);$("shares").textContent=qty+" 股 · "+$("symbol").value;
  $("maxdd").textContent=pct(series.maxDrawdown[i]);$("draw").textContent="当前回撤 "+pct(Math.abs(series.dd[i]));
  $("logic").textContent=dca?"无额外初始本金。每月首个交易日开盘前投入 800 美元，按开盘价尽量买入整股。现金余款与已到账分红留到下次定投。":notes[rule];
  const target=rule===2?"早盘 "+pct(targets[0])+" ／ 突破 "+pct(targets[1]):pct(targets[0]);
  const fields=[["规则目标仓位",target],["可用模拟现金",money(cash)],["收盘价 ／ 持仓市值",money(close)+" ／ "+money(qty*close)],["持仓浮动盈亏（含息）",signed(unrealized,money)]];
  if(owed>0)fields.push(["应收分红",money(owed)]);
  if(dca)fields.unshift(["累计投入本金",money(principal)],["今日入金",money(account.flows[i])],["净盈亏 / 累计本金",signed(profit/principal,pct)]);
  if(!dca&&rule>=2)fields.push(["前日 VXN ／ 中位数",vxn.toFixed(2)+" ／ "+median.toFixed(2)]);
  if(!dca&&rule>0)fields.push(["盘前筛选",pre==="MISSING"?"缺数据，用常规盘规则":pre==="WEAK"?"双标的同跌":"已核验，非双跌"]);
  if(!dca&&prefix<minutes)fields.push(["常规盘连续分钟",prefix+" / "+minutes]);
  $("dcaStats").hidden=!dca;
  if(dca&&account.stats){
    const s=account.stats;
    pairs($("dcaMeasures"),[["覆盖","全区间 "+data.dates[0]+" 至 "+data.dates.at(-1)+"，"+data.dates.length+" 个交易日"],
      ["入金 / 模拟成交 / 手续费",s.deposits+" 次 / "+s.orders+" 单 / "+money(s.fee)],
      ["胜率、平均盈利、平均亏损、单笔净期望","全程买入持有，无已平仓交易可配对"],
      ["同现金流持有基准","本策略即每月买入同标的并持有，按同口径主动超额为 0"],
      ["样本外 / 收益", "独立样本外尚无样本。区间时间加权收益 "+pct(s.twr)],
      ["最大回撤 · 收盘单位净值",pct(s.maxdd)+"，"+s.peak+" → "+s.trough],
      ["恢复前高", (s.recovery||"期末尚未恢复")+"；距峰值 "+s.duration+" 天"],
      ["最差单日",s.worst_day+" "+pct(s.worst)],["夏普（日收益 × √252，无风险利率 0）",s.sharpe?.toFixed(2)??"—"],
      ...Object.entries(s.years).map(([y,n])=>[y+" 区间收益",pct(n)]),
      ["收益集中度",s.top5===null?"无上涨日":"最大五个上涨日占全部正日收益之和 "+pct(s.top5)],
      ["累计单边换手 / 平均收盘净资产",pct(s.turnover)],
      ["执行与参数敏感性","固定月历，主情形按分钟开盘成交。延迟 1 分钟并增加单边 5 基点滑点，期末净值差 "+signed(s.stress_net_difference,money)+"（"+s.stress_orders+" 单）。共两种执行情形。"],
      ["成交与价差",data.demo?"合成演示使用虚构开盘价。没有真实成交或买卖价差记录。":"主情形无额外滑点，历史买卖价差缺失，实际成交率未验证。"]]);
  }
  pairs($("position"),fields);
  $("date").value=data.dates[i];$("prev").disabled=i===0;$("next").disabled=i===data.dates.length-1;$("last").disabled=$("next").disabled;
  drawOrders();drawChart();
}
function stopPlayback(){
  clearInterval(playback);playback=null;$("play").textContent="播放";$("play").setAttribute("aria-pressed","false");
}
function setDay(i,manual=true){
  if(manual||i>=data.dates.length-1)stopPlayback();
  state.day=Math.min(data.dates.length-1,Math.max(0,i));state.page=0;state.hover=null;draw();
}
function groupSwitch(id,key){
  for(const button of $(id).querySelectorAll("button"))button.onclick=()=>{
    state[key]=button.dataset.value;state.hover=null;
    for(const item of $(id).querySelectorAll("button"))item.setAttribute("aria-pressed",String(item===button));
    drawChart();
  };
}

const actions={WAIT:"等待",WATCH_LONG:"观察买入条件",WATCH_RISK:"观察减仓／退出条件"};
const beijingTime=new Intl.DateTimeFormat("zh-CN",{timeZone:"Asia/Shanghai",hour12:false,
  year:"numeric",month:"numeric",day:"numeric",hour:"numeric",minute:"numeric",second:"numeric"});
function formatTime(value){
  const date=new Date(value);
  return Number.isFinite(date.getTime())?beijingTime.format(date):"未知";
}
const sessionNames={OVERNIGHT:"夜盘",BREAK:"夜盘后休息",PREMARKET:"盘前",REGULAR:"常规盘",POSTMARKET:"盘后",CLOSED:"休市"};
const sessionET=new Intl.DateTimeFormat("zh-CN",{timeZone:"America/New_York",hour:"2-digit",minute:"2-digit",hourCycle:"h23"});
const sessionBJ=new Intl.DateTimeFormat("zh-CN",{timeZone:"Asia/Shanghai",hour:"2-digit",minute:"2-digit",hourCycle:"h23"});
const etOffset=new Intl.DateTimeFormat("en-US",{timeZone:"America/New_York",timeZoneName:"shortOffset"});
const extendedSessions=new Set(["OVERNIGHT","PREMARKET","POSTMARKET"]);
let liveHours=null;

function drawHours(hours,now){
  const windows=Array.isArray(hours?.windows)?hours.windows.filter(w=>w&&Object.hasOwn(sessionNames,w.session)&&
    Number.isFinite(Date.parse(w.start))&&Date.parse(w.end)>Date.parse(w.start)):[];
  const dated=windows.length===5&&now<Date.parse(windows.at(-1).end);
  const currentWindow=dated?windows.find(w=>Date.parse(w.start)<=now&&now<Date.parse(w.end)):null;
  const current=dated?(currentWindow?.session||"CLOSED"):null;
  $("marketNow").textContent=current?"当前 · "+sessionNames[current]:"常规交易日参考";
  const node=$("marketWindows");node.replaceChildren();
  let rows;
  if(dated){
    rows=windows.filter(w=>w.session!=="BREAK").map(w=>{
      const a=Date.parse(w.start),b=Date.parse(w.end);
      const span=fmt=>{const from=fmt.format(a),to=fmt.format(b);return from+"–"+(from>to?"次日":"")+to;};
      return [w.session,span(sessionET),span(sessionBJ)];
    });
  }else{
    const winter=etOffset.formatToParts(now).find(p=>p.type==="timeZoneName")?.value==="GMT-5";
    rows=[["OVERNIGHT","20:00–次日03:50",winter?"09:00–16:50":"08:00–15:50"],
      ["PREMARKET","04:00–09:30",winter?"17:00–22:30":"16:00–21:30"],
      ["REGULAR","09:30–16:00",winter?"22:30–次日05:00":"21:30–次日04:00"],
      ["POSTMARKET","16:00–20:00",winter?"05:00–09:00":"04:00–08:00"]];
  }
  for(const [key,et,bj] of rows){
    const card=document.createElement("div"),title=document.createElement("strong"),times=document.createElement("small");
    if(key===current)card.classList.add("current-session");
    title.textContent=sessionNames[key];times.textContent="美东 "+et;card.append(title,document.createTextNode("北京 "+bj),times);node.append(card);
  }
  const note=$("signalStrategy").value==="opening0935"?"此策略只在常规盘 09:35 判断。":
    current==="OVERNIGHT"?"当前 Yahoo 分钟源尚无已核验的夜盘报价。":"延长时段仅观察行情。";
  $("marketHoursNote").textContent=(dated?"美东交易日 "+hours.trade_date+"。":"")+"美东 03:50–04:00 休息。"+note;
  const next=dated?Math.min(...windows.flatMap(w=>[Date.parse(w.start),Date.parse(w.end)]).filter(t=>t>now)):Infinity;
  return {current,start:currentWindow?Date.parse(currentWindow.start):null,next};
}
const riskFields={max_position_weight:"单标的仓位上限",max_daily_exposure_weight:"每日杠杆敞口上限",
  max_stop_scenario_loss_fraction:"单笔止损风险预算",min_cash_weight:"最低现金比例",
  slippage_bps:"预估滑点",fee_per_order:"每单手续费",quantity_step:"交易股数步长"};

function showSellRisk(report,active){
  const body=$("sellRows"),history=$("sellHistory"),status=$("sellStatus"),note=$("sellNote"),preNote=$("preNote");
  body.replaceChildren();history.hidden=true;preNote.hidden=true;
  if(!report){status.textContent="等待报告";note.textContent="读取盘中报告后展示本轮风险观察。";return;}
  if(report.strategy_id!=="opening0935-v1"&&extendedSessions.has(report.session)){
    status.textContent="常规盘评估";note.textContent="该时段只观察行情，卖出风险在常规盘评估。";return;
  }
  if(report.strategy_id==="opening0935-v1"){
    const decision=report.opening;
    status.textContent=(active?"":"存档 · ")+(decision?"09:35 目标":"等待判断");
    note.textContent=decision?`参考目标 ${pct(decision.previous)} → ${pct(decision.target)}；${decision.vxn_date} VXN ${decision.vxn}，此前 20 日中位数 ${decision.median}。盘前 ${({WEAK:"双弱",MISSING:"缺失，按回退规则",STRONG:"双强",MIXED:"方向不一致"})[decision.pre]||"未知"}。`:report.reason;
    return;
  }
  const archived=active?"":"存档 · ";
  if(report.status!=="READY"){
    status.textContent="等待判断";note.textContent=report.reason||"等待完整且同步的分钟行情。";return;
  }
  if(report.action!=="WATCH_RISK"){
    status.textContent=archived+"未触发";note.textContent="这轮报告没有确认卖出风险观察。";return;
  }
  const pre=report.premarket_context?.premarket;
  if(pre){
    const text=pre.status==="AVAILABLE"?({WEAK:"两只 ETF 同跌",STRONG:"两只 ETF 同涨",MIXED:"两只 ETF 方向不一致"}[pre.direction]):pre.reason;
    if(text){preNote.textContent="盘前背景："+text;preNote.hidden=false;}
  }
  status.textContent=archived+"风险观察";
  if(report.ticker!=="TQQQ"){note.textContent="本轮已触发风险观察。卖出避损的历史测算仅覆盖 TQQQ。";return;}
  const impact=report.analysis?.sell_impact;
  const rows=Array.isArray(impact?.rows)?impact.rows.filter(row=>row&&row.n>0&&row.horizon!=null):[];
  if(impact?.status!=="HISTORICAL"||!rows.length||!Number.isFinite(impact.unit_usd)){
    note.textContent=impact?.reason||"本轮报告没有附带可比历史样本。";return;
  }
  const fee=Number.isFinite(impact.sale_fee_usd)?"每单费用 "+money(impact.sale_fee_usd):
    Number.isFinite(impact.cost_bps)?"存档卖出费率 "+pct(impact.cost_bps/10000):"存档未列费用";
  const cohort=impact.anchor?"按美东 "+impact.anchor+" 触发时段对照。":"触发起点未知，参考全部时段。";
  const period=impact.sample_start&&impact.sample_end?"历史样本 "+impact.sample_start+" 至 "+impact.sample_end+"。":"";
  note.textContent=cohort+period+"模拟卖出 "+money(impact.unit_usd)+"，"+fee+"。";
  const dollars=value=>Number.isFinite(value)?signed(value,money):"—";
  for(const row of rows){
    const horizon=row.horizon==="收盘"?"收盘":row.horizon+" 分钟";
    tableRow(body,[horizon,row.n,dollars(row.down_saved),dollars(row.rebound_missed),dollars(row.average_net),
                   row.n>0&&Number.isFinite(row.profitable)?pct(row.profitable/row.n):"—"]);
  }
  history.hidden=false;
}

function showSizing(report,active){
  const sizing=report?.sizing;
  if(report&&report.strategy_id!=="opening0935-v1"&&extendedSessions.has(report.session)){
    $("sizingStatus").textContent="常规盘评估";$("sizingNote").textContent="延长时段没有仓位调整目标。";$("sizingRows").replaceChildren();return;
  }
  const labels={NEEDS_INPUT:"待补资料",UNSUPPORTED:"暂不支持",BLOCKED:"未通过",CHECKS_PASSED:"快照校验通过",NO_CHANGE:"无需调整",WAITING:"等待有效目标"};
  $("sizingStatus").textContent=!report?"等待报告":(active?"":"存档 · ")+(labels[sizing?.status]||"无可用校验结果");
  $("sizingNote").textContent=report?(sizing?.reason||"这份报告未提供盘中仓位校验说明。"):"读取盘中报告后展示账户及风险参数的校验状态。";
  const missing=Array.isArray(sizing?.missing)?sizing.missing.filter(v=>typeof v==="string").map(v=>
    accountSnapshot&&v.includes("账户持仓")?"与策略同步的可卖数量和账户校验":riskFields[v]||v):[];
  if(accountSnapshot&&sizing?.status==="NEEDS_INPUT")
    $("sizingNote").textContent="下方显示券商账户快照。数量校验还需要风险参数、同一时点的策略目标与可卖数量。";
  const fields=missing.length?[["待补项目",missing.join("、")]]:[];
  const alloc=sizing?.validated_allocation;
  if(active&&sizing?.status==="CHECKS_PASSED"&&alloc){
    fields.push(["快照持有／可卖",sizing.held+" ／ "+sizing.available+" 股"],["拟变动／变动后",alloc.delta_quantity+" ／ "+alloc.target_quantity+" 股"]);
  }
  pairs($("sizingRows"),fields);
}

const etFormatter=new Intl.DateTimeFormat("zh-CN",{timeZone:"America/New_York",month:"2-digit",day:"2-digit",hour:"2-digit",minute:"2-digit",second:"2-digit",hour12:false});
const eastern=value=>Number.isFinite(Date.parse(value))?etFormatter.format(Date.parse(value)):"—";
function showForward(report){
  const body=$("forwardRows");body.replaceChildren();
  const events=Array.isArray(report?.forward_events)?report.forward_events:[];
  $("forwardNote").textContent=report?.forward_note||"";
  const outcome=r=>r&&[r.avoided,r.missed,r.fees,r.net].every(Number.isFinite)?
    `少亏 ${money(r.avoided)} ／ 少赚 ${money(r.missed)} ／ 费用 ${money(r.fees)} ／ 净差 ${signed(r.net,money)}`:"待核对";
  for(const e of events.filter(e=>e&&typeof e==="object")){
    tableRow(body,[eastern(e.signal),eastern(e.earliest),e.qty??"—",Number.isFinite(e.fill)?money(e.fill):"—",
      Number.isFinite(e.qty)&&Number.isFinite(e.fill)?money(e.qty*e.fill):"—",
      Number.isFinite(e.buy_price)?money(e.buy_price):"—",e.short_horizon?"收盘前不足 15 分钟":e.after15_result?outcome(e.after15_result):e.gap||"待核对",
      e.closing_result?outcome(e.closing_result):e.gap||"待核对"]);
  }
  if(!body.rows.length)emptyRow(body,8,"暂无已记录的前向减仓事件。策略产生减仓提示后才会登记模拟结果。");
}

function renderBroker(hours){
  const running=["running","connecting"].includes(liveBroker.status);
  const occupied=liveBroker.status==="error"&&(liveBroker.error_code==="reader_in_use"||liveBroker.message?.includes("另一个本机交易台"));
  const write=(id,value)=>{if($(id).textContent!==value)$(id).textContent=value;};
  const liveIssue=liveBroker.status==="error"||Boolean(liveBroker.account_error);
  if(hosted&&!oneShotBusy){
    const first=running&&!liveBroker.account;
    let title,detail,connection;
    if(occupied){
      title="其他交易台正在读取";detail="先在旧交易台点击「停止持续读取」，再回到这里重试。无需重新填写账户资料。";connection="uSMART 读取被占用";
    }else if(liveIssue){
      title=accountSnapshot?"账户快照 · 更新中断":"账户读取未成功";detail=liveBroker.account_error||liveBroker.message||"连接异常，请重试。";connection="uSMART 读取异常";
    }else if(first){
      title=liveBroker.status==="connecting"?"正在连接盈立":"已连接 · 等待账户数据";detail="首次账户数据返回后，这里会显示资产和持仓。";connection="uSMART "+title;
    }else if(snapshotLive&&liveBroker.account){
      title="账户资产 · 持续读取中";detail="最近更新："+formatTime(accountSnapshot.read_at)+"（北京）";connection="uSMART 持续读取";
    }else if(showingLiveStatus&&!accountSnapshot){
      title="持续读取未开启";detail="点击「开启持续读取」查看最新账户数据。";connection="uSMART 未连接";
    }
    if(title){
      write("accountTitle",title);write("accountStatus",detail);
      const badge=document.querySelector(".connection").lastChild;
      if(badge.textContent!==connection)badge.textContent=connection;
      showingLiveStatus=running||liveIssue;
    }
  }
  $("readAccount").disabled=!hosted||running||occupied||oneShotBusy;
  const note=!hosted?"双击「启动交易台.cmd」打开本机服务后可持续读取。":
    liveBroker.message||({stopped:"可持续读取所选标的的券商报价和账户持仓。",connecting:"正在建立盈立只读会话。",
      running:"报价目标每 0.5 秒一次，账户每 30 秒查询一次。关闭网页后本机服务仍会运行。"}[liveBroker.status]||"等待连接。");
  for(const id of ["liveSignalToggle","liveAccountToggle"]){
    $(id).disabled=!hosted||liveBusy||oneShotBusy;$(id).textContent=running?"停止持续读取":occupied?"重试连接":"开启持续读取";
  }
  write("liveAccountNote",liveIssue?"":note);
  const rate=liveBroker.status==="running"&&Number.isInteger(liveBroker.quote_requests_60s)?
    "近 60 秒发出 "+liveBroker.quote_requests_60s+" 次报价请求，已成功 "+liveBroker.quote_ok_60s+" 次。":"";
  $("liveSignalNote").textContent=[note,rate,liveBroker.quote_error,liveBroker.account_error].filter(Boolean).join(" ");
  const warm=$("signalWarmQuotes"),regular=liveHours?.windows?.find(w=>w.session==="REGULAR");
  const showQuotes=hours.current==="REGULAR"&&$("signalStrategy").value==="intraday"&&state.view==="signals"&&
    (signalState.payload?.status!=="READY"||Date.parse(signalState.payload?.valid_until)<=Date.now());
  const watched=showQuotes?[...new Set([signalTicker(),"QQQ"])].filter(Boolean):[];
  const quotes=[];
  for(const symbol of watched){
    const q=liveBroker.quotes?.[symbol],stamp=Date.parse(q?.as_of),age=Date.now()-stamp;
    if(liveBroker.status==="running"&&!liveBroker.quote_error&&Number(q?.price)>0&&regular&&
      stamp>=Date.parse(regular.start)&&stamp<Date.parse(regular.end)&&age>=0&&age<60000)
      quotes.push(symbol+" $"+Number(q.price).toFixed(2)+"（"+eastern(q.as_of)+" 美东）");
  }
  warm.hidden=!quotes.length;
  if(quotes.length)write("signalWarmQuotes","盈立最新报价　"+quotes.join("　"));
  const ticker=signalTicker(),q=liveBroker.quotes?.[ticker];
  if(!ticker){$("brokerQuote").replaceChildren();$("brokerPosition").replaceChildren();return;}
  const rows=[];
  if(q){
    const stamp=Date.parse(q.as_of),age=Date.now()-stamp;
    const w=liveHours?.windows?.find(w=>w.session===hours.current);
    const current=w&&["PREMARKET","REGULAR","POSTMARKET","OVERNIGHT"].includes(hours.current)
      &&stamp>=Date.parse(w.start)&&stamp<Date.parse(w.end)&&age>=0&&age<60000&&Number(q.price)>0;
    rows.push(["券商最新返回 · "+ticker,q.price==null?"未返回":q.price+" USD"],
      ["行情时间（美东）",eastern(q.as_of)],["行情时效",current?"本时段 · 最近 60 秒内":"时间未核实或历史报价"],
      ["买一 / 卖一（USD）",(q.bid??"—")+" / "+(q.ask??"—")]);
  }else if(liveBroker.status==="running")rows.push(["券商报价 · "+ticker,liveBroker.quote_error?"本轮不可用":"等待返回"]);
  pairs($("brokerQuote"),rows);
  const pos=$("brokerPosition"),snap=accountSnapshot;
  if(!snap){pairs(pos,[]);return;}
  const when=Date.parse(snap.read_at),age=Date.now()-when;
  const recent=Number.isFinite(when)&&age>=0&&age<90000&&!liveBroker.account_error;
  const details=[["盈立账户查询（北京）",(Number.isFinite(when)?formatTime(when):"未知")+(recent?"":" · 历史快照")]];
  const held=snap.positions.filter(p=>p.symbol===ticker);
  for(const p of held)details.push([ticker+" · "+p.book,(p.quantity??"未知")+" 股"]);
  if(!held.length)details.push([ticker+" 持仓",snap.incomplete?"明细不完整":"账户未返回该标的持仓"]);
  details.push(["账户现金 / 净资产（"+(snap.currency||"币种未知")+"）",(snap.totals.totalCashBalance??"—")+" / "+(snap.totals.totalAssetValue??"—")]);
  pairs(pos,details);
}

async function brokerCall(action){
  if(!hosted||liveBusy&&action==="state")return;
  const version=action==="state"?liveVersion:++liveVersion;
  let updateDecision=action!=="state";
  if(action!=="state"){liveBusy=true;renderSignal();}
  try{
    const response=await fetch("/account/live/"+action,{method:"POST",headers:{"X-Account-Action":"local-dialog"},cache:"no-store",signal:AbortSignal.timeout(6000)});
    if(!response.ok)throw Error();
    const next=await response.json();
    if(version!==liveVersion)return;
    if(!["stopped","running","connecting","error"].includes(next.status))throw Error();
    updateDecision ||= next.status!==liveBroker.status||Boolean(next.account)!==Boolean(liveBroker.account);
    if(next.account&&next.account.read_at!==accountSnapshot?.read_at)presentAccount(next.account,true);
    else if(!next.account&&["connecting","running"].includes(liveBroker.status)&&next.status!=="running")clearAccountSnapshot();
    liveBroker=next;
  }catch{
    if(version!==liveVersion)return;
    liveBroker={status:"error",message:"无法读取持续连接状态，请从新版启动交易台打开。"};
  }finally{if(version===liveVersion){
    liveBusy=false;
    const current=liveHours?.windows?.find(w=>Date.parse(w.start)<=Date.now()&&Date.now()<Date.parse(w.end))?.session;
    if(updateDecision)renderSignal();
    else{
      renderBroker({current});
      window.chartDesk?.updateLive();
      window.chartDesk?.checkEntry();
    }
    window.chartDesk?.updateDraft();
  }}
}
function renderSignal(){
  const report=signalState.payload;
  const now=Date.now(),stamp=Date.parse(report?.generated_at),stampAge=now-stamp;
  window.chartDesk?.sync();
  const hours=drawHours(liveHours||(stampAge>=0&&stampAge<180000?report?.market_hours:null),now);
  renderBroker(hours);
  signalState.nextBoundary=hours.next;
  signalState.sessionBoundary=hours.next;
  showForward(report);
  $("signalSource").textContent=signalState.note;
  const waiting=$("signalStrategy").value==="intraday"&&extendedSessions.has(hours.current)?
    sessionNames[hours.current]+" · 等待新报告":"等待信号";
  $("signalStatus").textContent=waiting;$("signalReason").textContent="";$("signalDetails").replaceChildren();
  const body=$("signalsTable");body.replaceChildren();
  const vcpSelected=$("signalStrategy").value==="vcp";
  const chartOnly = !archivedStrategies && !vcpSelected;
  $("signalStatus").closest("section").hidden=chartOnly;
  $("sellNote").closest(".decision-branches").hidden=chartOnly;
  $("vcpSelect").hidden=!vcpSelected;
  $("signalSymbol").closest("label").hidden=vcpSelected;
  $("vcpRules").hidden=!vcpSelected;
  body.closest(".tablewrap").hidden=vcpSelected;
  $("forwardRows").closest("section").hidden=vcpSelected||chartOnly;
  if(chartOnly)return;
  if(vcpSelected){
    const v=signalState.vcp, symbol=vcpSymbol;
    $("signalStatus").textContent=!symbol?"选择要观察的美股":v?.status==="ok"?symbol+" · "+v.state:"等待 "+symbol+" 的 VCP 日线";
    $("signalReason").textContent=v?.status==="ok"?"按最近已收盘日线评估 "+symbol+" 的趋势、回调和量能。":v?.reason||signalState.note;
    const f=n=>Number.isFinite(n)?n.toFixed(2):"—", ratio=n=>Number.isFinite(n)?f(n)+" 倍":"—";
    if(v?.status==="ok"){
      const rows=[["标的 / 最近收盘日",symbol+" / "+v.as_of],["收盘价（USD）",f(v.close)],
        ["趋势 / 50、200 日均线", (v.trend?"通过":"未通过")+" / "+f(v.ma50)+"、"+f(v.ma200)],
        ["回调幅度 / 是否依次变浅",v.depths.map(n=>pct(n)).join(" → ")+" / "+(v.contracts?"通过":"未通过")],
        ["末段回调量 / 前 20 日均量",ratio(v.volume_ratio)],["突破观察价（USD）",f(v.pivot)],
        ["最近收盘日量 / 前 20 个全天日均量",ratio(v.breakout_volume_ratio)+(v.strong_volume?" · 强放量":"")],["已确认突破日",v.breakout_date||"尚无"]];
      const level=window.chartDesk?.resistance(v);
      rows.push(["策略止盈观察位",level?"$"+f(level.price)+" · "+level.date+" 前高"+(level.crossed?"，收盘已达到，等待新结构":"，结合急涨或收紧再评估"):"当前窗口无可核实上方阻力，不设固定止盈"]);
      pairs($("signalDetails"),rows);
    }
    $("sellStatus").textContent="形态风险参考";$("sellNote").textContent=v?.status==="ok"&&v.support?
      "末段回调低点 "+f(v.support)+" USD。跌破支撑需重新评估形态。":"等待形态与支撑数据。";
      $("sellRows").replaceChildren();$("sellHistory").hidden=true;$("preNote").hidden=true;
    $("sizingStatus").textContent="观察模式";$("sizingNote").textContent="VCP 当前提供形态与价格观察，尚无经验证的数量目标。";
    $("sizingRows").replaceChildren();return;
  }
  const until=Date.parse(report?.valid_until);
  const samePeriod=!hours.current||(hours.current===report?.session&&(hours.start===null||stamp>=hours.start));
  const currentWait=samePeriod&&stampAge>=0&&stampAge<180000;
  const monitorHint=signalTicker()==="TQQQ"&&$("signalStrategy").value==="intraday"?
    "请确认「启动TQQQ分钟监测.cmd」正在运行。":"请确认股票 Agent 已运行所选策略和标的。";
  const inputError=report?.status==="INPUT_ERROR"&&stampAge>=0&&stampAge<180000&&
    (hours.start===null||stamp>=hours.start);
  function decisionCards(fresh){
    const current=hours.current;
    if(!fresh&&current&&current!=="REGULAR"){
      showSellRisk(null,false);showSizing(null,false);
      $("sellStatus").textContent="常规盘评估";$("sellNote").textContent="当前"+sessionNames[current]+"，常规盘策略尚无本时段卖出判断。";
      $("sizingStatus").textContent="等待策略目标";$("sizingNote").textContent=accountSnapshot?"持仓见下方。生成数量还需要有效目标、风险参数及同一时点可卖数量。":"读取账户后可查看持仓。生成数量还需要有效策略目标和风险参数。";
    }else{
      const oldWait=report&&!fresh&&current==="REGULAR"&&!currentWait&&!inputError;
      showSellRisk(oldWait?null:report,fresh);showSizing(oldWait?null:report,fresh);
      if(oldWait){$("sellStatus").textContent="等待本时段报告";$("sellNote").textContent="美股常规盘已开盘。上一份报告已归档，等待当前策略和标的的更新。";}
      if(accountSnapshot&&!fresh){
        $("sizingRows").replaceChildren();$("sizingStatus").textContent="等待策略目标";$("sizingNote").textContent="已读取账户快照，等待当期策略目标与风控校验。";
      }
    }
  }
  if(!report){
    if(signalState.awaitingFirst){
      $("signalStatus").textContent="等待本轮首份报告";
      $("signalReason").textContent="已发现新的监测记录，尚未收到这一轮的分钟报告。"+monitorHint;
    }else if(hours.current==="REGULAR"&&!signalState.manual){
      $("signalStatus").textContent="常规盘 · 等待报告";
      $("signalReason").textContent=signalState.note.includes("失败")?signalState.note:
        "当前尚未读到本轮策略报告。"+monitorHint;
    }
    emptyRow(body,7,"暂无可读取的分钟行情");decisionCards(false);return;
  }
  signalState.nextBoundary=Math.min(hours.next,stamp>now?stamp:until>now?until:Infinity);
  const active=samePeriod&&report.status==="READY"&&report.session==="REGULAR"&&stamp<=now&&until>now;
  const expired=Number.isFinite(until)&&(until<=now||!samePeriod);
  decisionCards(active);
  const extended=$("signalStrategy").value==="intraday"&&extendedSessions.has(report.session);
  const observation=extended&&samePeriod&&report.status==="OBSERVATION"&&stamp<=now&&until>now;
  if((currentWait||inputError)&&!Number.isFinite(until))signalState.nextBoundary=Math.min(signalState.nextBoundary,stamp+180000);
  const label=sessionNames[report.session]||"未知时段";
  let headline="等待",reason=report.reason;
  if(inputError)headline="策略输入异常";
  else if(active)headline=actions[report.action];
  else if(hours.current==="REGULAR"&&!samePeriod){
    headline="常规盘 · 等待本轮报告";reason="美股常规盘已开盘。下方是先前的报告。"+monitorHint;
  }
  else if(expired){headline="已过期 · 等待新信号";reason="上次行情已过期，等待下一轮更新。";}
  else if(observation)headline=label+"行情观察";
  else if(report.status==="STOPPED"&&samePeriod&&stamp<=now)headline="监测已停止";
  else if(!currentWait){headline=waiting==="等待信号"?"等待新报告":waiting;reason="上次报告已存档。"+monitorHint;}
  else if(report.status==="UNAVAILABLE"&&report.session==="REGULAR"&&report.reason?.includes("分钟线不足")){
    headline="常规盘 · 等待分钟指标";const regular=liveHours?.windows?.find(w=>w.session==="REGULAR");
    const needed=Number(report.reason.match(/分钟线不足\s*(\d+)\s*根/)?.[1]);
    if(regular&&needed>0)reason+=" 最早评估时间为北京 "+sessionBJ.format(Date.parse(regular.start)+needed*60000)+"，以两只标的实际到齐为准。";
  }
  else if(extended)headline=label+" · 等待行情";
  else if(report.session==="BREAK"||report.session==="CLOSED")headline=label;
  $("signalStatus").textContent=headline;$("signalReason").textContent=reason;
  pairs($("signalDetails"),[["报告标的",report.ticker],["生成时间（北京时间）",formatTime(stamp)],
      ["报告时段",label],["有效至（北京时间）",Number.isFinite(until)?formatTime(until):"—"],
      ["分钟数据",observation?"Yahoo Finance · 当期已完成分钟":active?"报告有效期内":report.snapshots.length?"存档快照":"暂无"]]);
  const num=v=>typeof v==="number"&&Number.isFinite(v)?v.toFixed(2):"—";
  for(const s of report.snapshots)tableRow(body,[s.ticker,eastern(s.bar_end),num(s.price),num(s.vwap),num(s.ema9),num(s.ema20),num(s.momentum5_pct)+(Number.isFinite(s.momentum5_pct)?"%":"")]);
  if(!report.snapshots.length)emptyRow(body,7,"本轮信号没有完整行情");
}
function acceptSignal(r){
  if(!r||r.version!=="intraday-v1"||r.ticker!==$("signalSymbol").value||!Object.hasOwn(actions,r.action)||
     !Array.isArray(r.snapshots)||!r.snapshots.every(s=>s&&typeof s.ticker==="string")||
     !Number.isFinite(Date.parse(r.generated_at)))throw Error();
  signalState.payload=r;
}
async function refreshSignal(){
  if(state.view!=="signals"||signalState.manual||signalState.request)return;
  if(!hosted){signalState.note="直接打开模式 · 可在下方选择 Agent 的 latest.json 文件";renderSignal();return;}
  const serial=signalState.sequence,symbol=signalTicker();
  if(!symbol){signalState.note="输入你选好的美股个股代码。";renderSignal();return;}
  const request=new AbortController();
  signalState.request=request;
  const timeout=setTimeout(()=>request.abort(),30000);
  try{
    const strategy=$("signalStrategy").value;
    const query=strategy==="intraday"?(archivedStrategies?"":"?strategy=chart"):"?strategy="+strategy;
    const response=await fetch("/signal/"+encodeURIComponent(symbol)+query,{cache:"no-store",signal:request.signal});
    if(!response.ok)throw Error();
    const result=await response.json();if(serial!==signalState.sequence)return;
    liveHours=result.market_hours||null;
    signalState.vcp=result.vcp?.symbol===symbol||result.vcp?.status==="unavailable"?result.vcp:null;
    signalState.payload=null;
    signalState.awaitingFirst=result.awaiting_first_report===true&&!result.report&&strategy!=="vcp";
    if(result.report && archivedStrategies)acceptSignal(result.report);
    signalState.note=strategy==="vcp"?"Yahoo 美股日线 · 每 10 秒检查面板，收盘日线用于确认形态":result.report||signalState.awaitingFirst?"本地自动读取 · 每 10 秒检查":"本地自动读取 · 未找到该标的已完成的盘中报告";
  }catch{if(serial!==signalState.sequence)return;signalState.payload=null;signalState.vcp=null;signalState.awaitingFirst=false;signalState.note="本轮读取失败，等待下一次刷新。";}
  finally{
    clearTimeout(timeout);
    if(signalState.request===request)signalState.request=null;
  }
  renderSignal();
}
function supersedeSignalRead(){
  signalState.sequence++;
  signalState.awaitingFirst=false;
  signalState.request?.abort();
  signalState.request=null;
}
function autoSignal(){
  supersedeSignalRead();signalState.manual=false;signalState.payload=null;signalState.vcp=null;signalState.note="正在检查本地报告";
  $("signalFile").value="";renderSignal();refreshSignal();
}
for(const button of document.querySelectorAll("nav button"))button.onclick=()=>{
  stopPlayback();
  state.view=button.dataset.view;
  const frame=$("historyFrame");
  if(state.view==="account"&&hosted&&!frame.hasAttribute("src"))frame.src="http://127.0.0.1:58967/";
  if(state.view!=="account"&&frame.hasAttribute("src"))frame.removeAttribute("src");
  if(state.view!=="signals"&&signalState.request)supersedeSignalRead();
  for(const item of document.querySelectorAll("nav button")){
    const selected=item===button;item.setAttribute("aria-pressed",String(selected));$(item.dataset.view).hidden=!selected;
  }
  if(state.view==="signals"){renderSignal();refreshSignal();}else if(window.chartDesk){window.chartDesk.leave(); if(state.view==="replay")drawChart();}else if(state.view==="replay")drawChart();
  window.rotationDesk?.navigate(state.view);
};
async function syncWatch(){
  if(!hosted)return;
  const picked=signalTicker(); const symbol=["TQQQ","QQQ"].includes(picked)?"":picked;
  try{await fetch("/account/live/watch?symbol="+encodeURIComponent(symbol),{method:"POST",headers:{"X-Account-Action":"local-dialog"}});}
  catch{}
}
$("vcpSelect").onsubmit=e=>{
  e.preventDefault();
  const symbol=vcpTicker($("vcpSymbol").value);
  if(!symbol){$("vcpInputHint").textContent="请输入美股个股代码，例如 AAPL 或 AAPL.US。";return;}
  if(["TQQQ","QQQ"].includes(symbol)){$("vcpInputHint").textContent="VCP 仅观察个股，QQQ 和 TQQQ 属于 ETF。";return;}
  $("vcpInputHint").textContent="";vcpSymbol=symbol;$("vcpSymbol").value=symbol;
  try{localStorage.setItem("vcp-stock",symbol);}catch{}
  window.chartDesk?.remember(symbol);autoSignal();syncWatch();
};
$("signalSymbol").onchange=()=>{autoSignal();syncWatch();};$("signalStrategy").onchange=()=>{autoSignal();syncWatch();};$("resume").onclick=autoSignal;
if(["#account","#signals","#trade","#rotation"].includes(location.hash))document.querySelector('button[data-view="'+location.hash.slice(1)+'"]').click();
else if(hosted && !location.hash && !archivedStrategies)document.querySelector('[data-view="rotation"]').click();
if(location.hash==="#vcp"){
  $("signalStrategy").value="vcp";
  document.querySelector('button[data-view="signals"]').click();
  if(vcpSymbol)syncWatch();
}
$("signalFile").onchange=async event=>{
  if(!archivedStrategies)return;
  const file=event.target.files[0];if(!file)return;
  supersedeSignalRead();
  const serial=signalState.sequence;signalState.manual=true;signalState.payload=null;
  signalState.note="正在读取本地报告";renderSignal();
  try{
    if(file.size>2_000_000)throw Error();
    const value=JSON.parse(await file.text());if(serial!==signalState.sequence)return;
    acceptSignal(value);$("signalStrategy").value=value.strategy_id==="opening0935-v1"?"opening0935":"intraday";signalState.note="手动读取 · "+file.name;
  }catch{if(serial!==signalState.sequence)return;signalState.note="请选择与标的一致的 Agent 盘中 JSON 报告。";}
  renderSignal();
};
for(const id of ["liveAccountToggle","liveSignalToggle"])$(id).onclick=()=>{
  brokerCall(["running","connecting"].includes(liveBroker.status)?"stop":"start");
};
let brokerPolling=false;
async function pollBroker(){
  if(brokerPolling||liveBusy||!hosted||(!["account","signals"].includes(state.view)&&!(state.view==="trade"&&window.chartDesk?.hasDraft())))return;
  brokerPolling=true;
  try{await brokerCall("state");}finally{brokerPolling=false;}
}
if(hosted){setInterval(refreshSignal,10000);setInterval(pollBroker,500);pollBroker();}
for(const b of document.querySelectorAll("nav button"))b.addEventListener("click",pollBroker);
if(!hosted)renderBroker({current:null});
setInterval(()=>{
  if(state.view!=="signals"||Date.now()<signalState.nextBoundary)return;
  const sessionChanged=Date.now()>=signalState.sessionBoundary;
  renderSignal();
  if(sessionChanged&&hosted)refreshSignal();
},1000);
if(data){
  const dcaOption=$("strategy").querySelector('[value="5"]');
  dcaOption.disabled=!["TQQQ","QQQ"].every(symbol=>data.symbols[symbol]?.[5]?.stats);
  if(location.hash==="#dca"&&!dcaOption.disabled)$("strategy").value="5";
  state.day=data.dates.length-1;
  $("coverage").textContent=data.dates[0]+" 至 "+data.dates.at(-1)+"　·　"+data.dates.length.toLocaleString()+" 个交易日";
  if(data.demo){
    document.querySelector("#replay .heading .badge").textContent="合成演示";
    $("dcaStats").querySelector("summary").textContent="定投全区间评估（合成演示）";
    $("coverage").textContent+="　·　虚构行情，用于演示界面";
  }
  $("date").min=data.dates[0];$("date").max=data.dates.at(-1);
  $("date").onchange=()=>{if($("date").value)setDay(dayIndex($("date").value));else draw();};
  $("prev").onclick=()=>setDay(state.day-1);$("next").onclick=()=>setDay(state.day+1);$("last").onclick=()=>setDay(data.dates.length-1);
  $("play").onclick=()=>{
    if(playback){stopPlayback();return;}
    if(state.day===data.dates.length-1)setDay(0);
    $("play").textContent="暂停";$("play").setAttribute("aria-pressed","true");
    playback=setInterval(()=>setDay(state.day+1,false),750);
  };
  for(const id of ["symbol","strategy"])$(id).onchange=()=>setDay(state.day);
  $("side").onchange=()=>{state.page=0;drawOrders();};$("newer").onclick=()=>{state.page--;drawOrders();};$("older").onclick=()=>{state.page++;drawOrders();};
  groupSwitch("range","range");groupSwitch("metric","metric");
  $("chart").onpointermove=e=>{
    const c=$("chart"),a=Number(c.dataset.first),left=Number(c.dataset.left),right=Number(c.dataset.right);
    const hover=Math.min(state.day,Math.max(a,a+Math.round((e.clientX-c.getBoundingClientRect().left-left)/(right-left)*(state.day-a))));
    if(hover!==state.hover){state.hover=hover;drawChart();}
  };
  $("chart").onpointerleave=()=>{state.hover=null;drawChart();};
  new ResizeObserver(drawChart).observe($("chart"));draw();
}else{$("error").hidden=false;$("error").textContent="回放数据未载入，请从量化交易台目录重新打开面板。";}
