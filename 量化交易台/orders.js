"use strict";
(() => {
  const el = id => document.getElementById(id);
  const dialog = el("orderDialog"), form = el("ticketForm");
  let token = null, page = 1, busy = false, loadingToday = false, loadingJournal = false;
  let rotationPreview = false;
  const direction = side => ({buy:"买入", sell:"卖出"})[side] || "—";
  const note = (id, value) => { el(id).textContent = value; };
  async function call(action, payload) {
    let response;
    try {
      response = await fetch("/trade/" + action, {method:"POST", cache:"no-store",
        headers:{"Content-Type":"application/json", "X-Trade-Action":"manual"}, body:JSON.stringify(payload)});
    } catch {
      throw Error("与交易台的连接中断。已确认的请求请先查本机记录及券商委托。");
    }
    const result = await response.json().catch(() => ({}));
    if (!response.ok) throw Error(result.message || "交易服务不可用，请从新版启动交易台打开。");
    return result;
  }
  // A fill comes from the broker's order list or a reconciled broker detail.
  let previewPlan=null, tracked=null, lastFill=null, polling=false, journalById=new Map(), pendingPoll=false, readSequence=0;
  const orderId=v=>typeof v==="string"&&/^[1-9][0-9]{0,18}$/.test(v);
  const positive=v=>Number.isFinite(+v)&&+v>0;
  const whole=v=>v!=null&&typeof v!=="boolean"&&String(v).trim()!==""&&Number.isSafeInteger(Number(v))&&Number(v)>=0;
  const dollars=v=>Number(v.toFixed(6)).toString();
  function planKey(serial){return "exit-entry-plan-v1:"+serial;}
  function saved(serial){try{return JSON.parse(localStorage.getItem(planKey(serial)))||{};}catch{return {};}}
  function save(serial,value){try{localStorage.setItem(planKey(serial),JSON.stringify(value));}catch{}}
  function exitPlan(vcp, local={}){
    return {locked:true, stop:vcp.stop, signal:vcp.signal_id, resistance:vcp.resistance,
      exit_plan:vcp.exit_plan, reduced:local.reduced===true};
  }
  function restorePlan(order){
    if(!order)return {};
    const local=saved(order.serial);
    if(order.plan)return exitPlan(order.plan,local);
    if(order.signal&&!local.locked)return {locked:true,signal:order.signal};
    return local;
  }
  function begin(id,symbol,qty,serial,plan){
    tracked={id,symbol,qty:Number(qty),serial,plan:plan||{},page:1};lastFill=null;pendingPoll=true;readSequence++;
    el("exitBody").hidden=true;note("exitNotice",symbol+" 买单已记录，等待券商成交股数与均价。");
    el("exitStop").value=plan?.stop||"";el("exitStop").disabled=!!plan?.locked;
    el("exitTarget").value=plan?.locked?"":plan?.target||"";
    el("exitTarget").closest("label").hidden=el("exitTakeQty").closest("label").hidden=!!plan?.locked;
    el("exitRemaining").value=el("exitTakeQty").value="";note("exitCopyNote","");
  }
  function strategyExit(plan,avg,stop,remaining){
    const level=plan.resistance;
    if(remaining===0)return "已核实本笔剩余可安排数量为 0 股。";
    if(plan.reduced)return "已登记首次减仓。剩余仓位按原硬止损及已启用的 10 日线管理。";
    if(!(stop>0&&stop<avg))return "等待核实原始风险后再评估减仓。";
    if(!positive(level?.price)||!level.date)return "入场计划中没有可核实的上方阻力，持有，不预挂固定止盈。";
    const source="事前阻力 $"+dollars(Number(level.price))+"（"+level.date+" 美东日线前高）";
    if(plan.exit_plan==="trend")return source+"。持有观察突破：全天收在此价上方算突破，随后全天收回下方则复评。";
    if(level.crossed||avg>=level.price)return source+" 已被收盘价或成交均价达到，等新结构后再评估。";
    const ratio=(level.price-avg)/(avg-stop);
    const half=remaining===null?"在 App 核实剩余股数后计算":remaining<2?"剩余不足 2 股，按整股规则保留":"可考虑减 "+Math.floor(remaining/2)+" 股，保留 "+(remaining-Math.floor(remaining/2))+" 股";
    return source+"，距实际成交均价 "+ratio.toFixed(2)+"R。正常全天收盘核实急涨至阻力、途中未经窄幅整理时，首次减半（"+half+"）。阻力下横盘缩量且支撑完整则持有。此价只作观察，不预挂触价卖单。";
  }
  function renderExit(){
    if(!lastFill||!tracked)return;
    const {filled,avg}=lastFill, plan=tracked.plan,stop=Number(el("exitStop").value),target=Number(el("exitTarget").value);
    const available=el("exitRemaining").value,part=el("exitTakeQty").value;
    const qOK=whole(available)&&+available>0&&+available<=filled;
    const takeOK=qOK&&whole(part)&&+part>0&&+part<=+available;
    const stopOK=positive(stop)&&stop<avg,targetOK=positive(target)&&target>avg;
    const rows=[["美股 / 方向",tracked.symbol+" · 卖出"],["买单累计成交",filled+" / "+tracked.qty+" 股"],["实际成交均价","$"+dollars(avg)],["券商状态",lastFill.status||"见 App"],["本次核对时间",lastFill.stamp]];
    pairs(el("exitFill"),rows);
    const lines=[tracked.symbol+" · 美股卖出 · 盈立 App 手工设置（未提交）",
      "本笔累计成交 "+filled+" 股，均价 $"+dollars(avg)+"；回报核对 "+lastFill.stamp+"。",
      "止损：跌至 "+(stopOK?"$"+dollars(stop):"待核对低于实际成交均价的初始止损价")+"；数量 "+(qOK?+available+" 股":"待在 App 核实剩余可安排量（本笔上限 "+filled+" 股）")+"。",
      "止盈："+(plan.locked?strategyExit(plan,avg,stop,whole(available)&&+available<=filled?+available:null):targetOK?"自定涨至 $"+dollars(target)+"；数量 "+(takeOK?+part+" 股":"待填，不能超过剩余可安排股数"):target?"目标须高于成交均价，暂不生成。":"这笔手动买单没有关联策略目标，暂不挂固定止盈。")];
    const level=plan.resistance;
    el("exitReduced").hidden=!(tracked.serial&&plan.locked&&plan.exit_plan!=="trend"&&!plan.reduced&&level?.price>avg&&!level.crossed&&stopOK&&qOK&&+available>=2);
    if(stopOK){lines.push("每股初始风险 1R = $"+dollars(avg-stop)+"（未含费用）。");if(plan.locked)lines.push("VCP：全天收盘达到 $"+dollars(avg+2*(avg-stop))+"（+2R）后按 10 日线管理；此价不是止盈卖价。此后首次全天收盘低于当日 10 日线，下一常规盘开盘退出剩余仓位。半日市只观察，原硬止损优先。");}
    if(!stopOK&&plan.locked)lines.push("实际成交未高于原止损，原始 R 无效，请先核对买单和原策略。");
    lines.push("触发时段：常规盘；有效期、委托方式及限价（如选限价）在 App 确认。触发价不是保证成交价。",
      "两腿共用股数时请先核实 App 是否支持互斥；不能互斥就不要重复占用同一批股。任一腿或原买单再成交后，重新核对另一腿数量。");
    note("exitText",lines.join("\n"));note("exitCopyNote","");
  }
  el("exitReduced").onclick=()=>{
    if(!tracked?.serial||!tracked.plan.locked||el("exitReduced").hidden)return;
    tracked.plan.reduced=true;save(tracked.serial,tracked.plan);el("exitRemaining").value="";renderExit();
  };
  function showFill(item){
    if(!tracked||item.id!==tracked.id)return false;
    const bad=item.side!=="buy"||item.symbol!==tracked.symbol||!whole(item.qty)||Number(item.qty)!==tracked.qty||!whole(item.filled)||Number(item.filled)>tracked.qty;
    if(bad||!Number(item.filled)||!positive(item.avg)){
      lastFill=null;el("exitBody").hidden=true;
      note("exitNotice",bad?"成交明细与原买单不一致，未生成填单卡。":Number(item.filled)>0?"已收到成交数量，等待可靠的成交均价。":"暂无已成交股数；委托受理不等于成交。");
      if(!bad&&!Number(item.filled)&&/撤|废|拒|失效/.test(item.status||"")&&!item.cancelable)pendingPoll=false;
      return true;
    }
    const n=Number(item.filled),avg=Number(item.avg);
    if(!lastFill||lastFill.filled!==n||lastFill.avg!==avg){el("exitRemaining").value=el("exitTakeQty").value="";}
    lastFill={filled:n,avg,status:item.status,stamp:(item.checked?new Date(item.checked*1000):new Date()).toLocaleString("zh-CN",{timeZone:"Asia/Shanghai"})+" 北京"};
    note("exitNotice",n<tracked.qty?"本笔仅部分成交：以下只计已成交部分。":"本笔已全部成交；在 App 核实剩余持仓和已有智能单后填入。");
    el("exitBody").hidden=false;renderExit();pendingPoll=n<tracked.qty&&!(/撤|废|拒|失效/.test(item.status||"")&&!item.cancelable);
    return true;
  }
  async function openFill(item,pg,order){
    const seq=++readSequence;
    tracked=null;pendingPoll=false;lastFill=null;el("exitBody").hidden=true;
    let j=order||journalById.get(item.id);
    if(!j){
      try{const r=await call("journal",{broker_id:item.id});j=r.rows.find(x=>x.broker_id===item.id&&x.action==="place"&&x.side==="buy");}
      catch(err){if(seq===readSequence)note("exitNotice","无法核对原始买单计划。"+err.message);return;}
    }
    if(seq!==readSequence)return;
    if(j&&(j.symbol!==item.symbol||Number(j.qty)!==Number(item.qty))){
      note("exitNotice","原买单与成交明细不一致，请重新核对。");return;
    }
    begin(item.id,item.symbol,item.qty,j?.serial,restorePlan(j));tracked.page=pg;showFill(item);
    if(order)pendingPoll=false;
    el("exitNotice").scrollIntoView({block:"center"});
  }
  for(const id of ["exitStop","exitTarget","exitRemaining","exitTakeQty"])el(id).oninput=()=>{
    if(!tracked)return;
    if(id==="exitStop"&&!tracked.plan.locked)tracked.plan.stop=el(id).value;
    if(id==="exitTarget")tracked.plan.target=el(id).value;
    if(tracked.serial)save(tracked.serial,tracked.plan);renderExit();
  };
  el("exitCopy").onclick=async()=>{if(!lastFill||el("exitBody").hidden)return;try{await navigator.clipboard.writeText(el("exitText").textContent);note("exitCopyNote","已复制。");}catch{note("exitCopyNote","请选中上面的文字复制。");}};
  async function pollExit(){
    if(!pendingPoll||!tracked||polling||loadingToday||loadingJournal||busy||submitting||document.hidden||el("trade").hidden)return;
    const current=tracked,seq=readSequence;polling=true;
    try{
      const r=await call("today",{page:current.page});if(current!==tracked||seq!==readSequence)return;
      const item=r.rows.find(x=>x.id===current.id);
      if(item)showFill(item);
      else{lastFill=null;el("exitBody").hidden=true;note("exitNotice","当前页未找到该笔买单，等待回报；也可从今日委托选择对应订单。");current.page=r.more?Math.min(10000,current.page+1):1;}
    }catch{if(tracked===current){lastFill=null;el("exitBody").hidden=true;note("exitNotice","成交查询中断，等待下次核对。");}}
    finally{polling=false;}
  }
  setInterval(pollExit,10000);
  function button(label, fn) {
    const b = document.createElement("button");
    b.type = "button"; b.textContent = label; b.onclick = fn;
    return b;
  }
  function row(body, values) {
    const tr = body.insertRow();
    for (const value of values) {
      const td = tr.insertCell();
      if (value instanceof Node) td.append(value);
      else td.textContent = value ?? "—";
    }
  }
  function setBusy(value) {
    busy = value;
    for (const input of form.elements) input.disabled = value;
    if(!value)window.rotationDesk?.lockDraft();
  }
  async function preview(payload) {
    if (busy) return;
    setBusy(true);
    const statusId = payload.action === "cancel" ? "todayNote" : "tradeNote";
    note(statusId, "正在核对券商记录……");
    try {
      const r = await call("preview", payload);
      if (el("trade").hidden) {
        if(payload.rotation)note("tradeNote","已离开轮动草稿，预览失效。");
        setBusy(false); return;
      }
      if (payload.rotation && (!window.rotationDesk?.isCurrent(payload.rotation) ||
          !r.rotation || r.rotation.plan_id!==payload.rotation.plan_id ||
          r.rotation.symbol!==payload.rotation.symbol || r.side!==payload.side ||
          r.symbol!==payload.symbol || r.qty!==Number(payload.qty) || Number(r.price)!==Number(payload.price))) {
        throw Error("交易台未能复核本次轮动清单，未进入确认。请关闭旧服务并重试。");
      }
      rotationPreview=Boolean(r.rotation);
      token = r.token;
      previewPlan=r.action==="place"&&r.side==="buy"?{symbol:r.symbol,qty:r.qty}:null;
      const cancel = r.action === "cancel";
      note("orderDialogTitle", cancel ? "确认撤销实盘委托" : "确认实盘限价委托");
      const fields = [["正式账户", r.account],["交易时段","常规盘 · 当日有效"],
        ["委托", direction(r.side)+" "+r.symbol+" · "+r.qty+" 股"],["限价","$"+r.price]];
      if (cancel) fields.push(["原委托编号", r.broker_id],["撤销范围","原委托尚未成交的部分"]);
      else fields.push(["委托金额（未计费用）","$"+r.value],
        [r.side === "buy" ? "现金可买" : "持仓可卖",r.maximum+" 股"],
        ["本次附加止盈 / 止损","无"]);
      if(r.vcp) fields.push(["VCP 收盘信号",r.vcp.signal_id],["阻力处计划",r.vcp.exit_plan==="trend"?"持有观察突破":"急涨评估减半"],["到阻力的空间（卖一 / 限价）",r.vcp.rr_ask!=null?Number(r.vcp.rr_ask).toFixed(2)+"R / "+Number(r.vcp.rr_limit).toFixed(2)+"R":"无已核实阻力"],["复核卖一 / 每股计划风险","$"+r.vcp.ask+" / $"+r.vcp.per_share],["计划止损（未挂单）","$"+r.vcp.stop],["预计止损损失（含买卖手续费）","$"+r.vcp.estimated_loss]);
      if(r.vcp)fields.push(["买点 / 突破位",r.vcp.entry_kind+" / $"+r.vcp.pivot],
        ["止损依据低点 / 缓冲","$"+r.vcp.entry_low+" / $"+r.vcp.buffer],
        ["事前阻力",r.vcp.resistance?"$"+r.vcp.resistance.price+" · "+r.vcp.resistance.date:"无已核实阻力"],
        ["单笔风险预算 / 每单费用",r.vcp.risk_pct+"% / $"+r.vcp.fee_per_order]);
      if(r.rotation){
        const detail=r.rotation;
        fields.push(["月度轮动",detail.month+" · "+detail.label],
          ["策略预算 / 每单估费","$"+detail.budget+" / $"+detail.fee],
          ["持仓变化",detail.held+" 股 → "+detail.target+" 股"],
          ["买一 / 卖一","$"+detail.bid+" / $"+detail.ask],
          ["行情时间（美东）",eastern(detail.stamp)],
          ["信号日",detail.signal+(detail.late?" · 已过首日，按当前限价执行":"")],
          ["最晚确认（美东）",eastern(new Date(detail.valid_until*1000).toISOString())]);
      }
      pairs(el("orderSummary"), fields);
      note("sendOrder", cancel ? "提交实盘撤单" : "提交实盘委托");
      note(statusId, r.rotation ? "仅确认当前一笔，行情过期后需要重新生成。" : "预览有效期 60 秒。");
      dialog.showModal();
    } catch (err) { note(statusId, err.message); setBusy(false); }
  }
  form.onsubmit = event => {
    event.preventDefault();
    const rotation=window.rotationDesk?.ticket();
    if(rotation===false)return;
    if(rotation){
      preview({action:"place",...rotation});
      return;
    }
    const extra=window.chartDesk?.ticketContext(); if(extra===false)return;
    preview({action:"place", ...Object.fromEntries(new FormData(form)), ...(extra?{vcp:extra}:{})});
  };
  let submitting = false;
  el("dismissOrder").onclick = () => dialog.close();
  dialog.oncancel = event => { if (submitting) event.preventDefault(); };
  dialog.onclose = () => {
    token = null; previewPlan=null; rotationPreview=false;
    el("tradePassword").value = "";
    setBusy(false);
  };
  el("confirmOrderForm").onsubmit = async event => {
    event.preventDefault();
    if (!token || submitting) return;
    submitting = true;
    const buy=previewPlan;
    const fromRotation=rotationPreview;
    const payload = {token, password:el("tradePassword").value};
    token = null; el("tradePassword").value = "";
    el("sendOrder").disabled = el("dismissOrder").disabled = true;
    try {
      const r = await call("confirm", payload);
      note("tradeNote", r.message+"　本机流水 "+r.serial);
      if(buy&&orderId(r.serial)&&r.state!=="rejected"){
        const plan=r.vcp?exitPlan(r.vcp,saved(r.serial)):{};
        save(r.serial,plan);
        if(r.state!=="unknown"&&orderId(r.broker_id))begin(r.broker_id,buy.symbol,buy.qty,r.serial,plan);
        else{tracked=null;pendingPoll=false;lastFill=null;el("exitBody").hidden=true;note("exitNotice","委托结果待核对。请在本机记录查回，核实券商成交数量和均价后生成填单卡。");}
      }
    } catch (err) { note("tradeNote", err.message); }
    finally {
      submitting = false;
      if(fromRotation)window.rotationDesk?.submitted();
      el("sendOrder").disabled = el("dismissOrder").disabled = false;
      dialog.close();
    }
    await journal();
    await today(1);
  };
  async function today(nextPage) {
    if (loadingToday) return;
    loadingToday = true;
    const body = el("realOrderRows");
    body.replaceChildren();
    el("loadOrders").disabled = el("orderPrev").disabled = el("orderNext").disabled = true;
    note("todayNote","正在读取券商委托……"); note("orderPage","");
    try {
      const r = await call("today", {page:nextPage});
      page = r.page;
      for (const item of r.rows) {
        const cancel = item.cancelable ? button("撤单", () => preview({action:"cancel", id:item.id, page:r.page})) : "—";
        const ops=document.createElement("span");
        if(cancel!=="—")ops.append(cancel);
        if(item.side==="buy"&&orderId(item.id)&&whole(item.qty)&&Number(item.qty)>0)ops.append(button("App 填单卡",()=>openFill(item,r.page)));
        if(tracked&&showFill(item))tracked.page=r.page;
        row(body,[item.time,item.symbol,direction(item.side),item.qty,item.price,item.filled,item.avg,item.status,ops.childNodes.length?ops:"—"]);
      }
      note("todayNote", r.rows.length ? "已读取券商委托和成交回报。" : "券商未返回本页美股委托。");
      note("orderPage","第 "+page+" 页");
      el("orderPrev").disabled = page <= 1; el("orderNext").disabled = !r.more;
    } catch (err) { note("todayNote", err.message); }
    finally { loadingToday = false; el("loadOrders").disabled = false; }
  }
  async function journal() {
    if (loadingJournal) return;
    loadingJournal = true; el("loadJournal").disabled = true;
    const body = el("journalRows"); body.replaceChildren();
    try {
      const r = await call("journal", {});
      journalById=new Map(r.rows.filter(x=>x.action==="place"&&x.side==="buy"&&orderId(x.broker_id)).map(x=>[x.broker_id,x]));
      for (const order of r.rows) {
        const query = button("查回", async () => {
          query.disabled = true;
          try { const result = await call("reconcile", {serial:order.serial}); await journal(); note("journalNote", result.message); }
          catch (err) { note("journalNote", err.message); }
          finally { query.disabled = false; }
        });
        const ops=document.createElement("span");ops.append(query);
        if(order.action==="place"&&order.side==="buy"&&orderId(order.broker_id)&&order.filled>0&&positive(order.avg)){
          ops.append(button("App 填单卡",()=>openFill({id:order.broker_id,side:"buy",symbol:order.symbol,
            qty:order.qty,filled:order.filled,avg:order.avg,status:order.note,checked:order.checked},1,order)));
        }
        row(body,[new Date(order.created*1000).toLocaleString("zh-CN",{timeZone:"Asia/Shanghai"}),
          order.serial,order.action === "cancel" ? "撤单" : direction(order.side)+(order.rotation_month?" · 月轮动 "+order.rotation_month:""),order.symbol,order.qty,
          order.price,order.broker_id,order.filled,order.avg,order.note,ops]);
      }
      note("journalNote", r.rows.length ? "显示最近 "+r.rows.length+" 笔本机请求。" : "本账户尚无本机委托记录。");
    } catch (err) { note("journalNote", err.message); }
    finally { loadingJournal = false; el("loadJournal").disabled = false; }
  }
  el("loadOrders").onclick = async()=>{journalById.clear();await journal();await today(1);};
  el("orderPrev").onclick = () => today(page-1);
  el("orderNext").onclick = () => today(page+1);
  el("loadJournal").onclick = journal;
  if (hosted) {
    el("previewOrder").disabled = el("loadOrders").disabled = el("loadJournal").disabled = false;
    note("tradeNote","");
  } else {
    setBusy(true); el("loadOrders").disabled = el("loadJournal").disabled = true;
    note("tradeNote","请双击「启动交易台.cmd」打开本机交易服务。");
  }
})();
