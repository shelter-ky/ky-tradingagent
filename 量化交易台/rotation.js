"use strict";
(() => {
  const $ = id => document.getElementById(id);
  const nav = name => document.querySelector('nav button[data-view="'+name+'"]').click();
  const form = $("ticketForm"), field = key => form.elements.namedItem(key);
  const text = (id, value) => { $(id).textContent = value; };
  const make = (tag, label, cls) => {
    const n=document.createElement(tag);
    if(label!=null)n.textContent=label;
    if(cls)n.className=cls;
    return n;
  };
  const btn = (label, action, cls="") => {
    const n=make("button",label,cls);
    n.type="button"; n.onclick=action; return n;
  };
  const price = value => value==null?"—":money(Number(value));
  const stamp = iso => iso?new Date(iso).toLocaleString("zh-CN",{timeZone:"America/New_York",
    month:"2-digit",day:"2-digit",hour:"2-digit",minute:"2-digit",second:"2-digit",hour12:false}):"—";
  const sign = q => q>0?"+":"";
  const csvPrice = value => value==null?"":Number(value).toFixed(Number(value)<1?4:2);
  const op = {buy:"买入",sell:"卖出",hold:"不变",protected:"保留"};
  let snapshot=null, rule="all6x", book=null, plan=null, draft=null;
  let deadline=0, mode="research", sequence=0, timer=null, fetching=false, busy=false, accLoading=false;
  let preferredRequest=0, recheck=null;
  const changeTypes=[["entered","新入选"],["kept","连续入选"],["left","移出名单"]];
  const selected = () => snapshot?.selection?.strategies?.find(r=>r.id===rule);
  const chosen = () => [...$("rotationOwned").querySelectorAll("input:checked")].map(x=>x.value);
  const current = () => state.view==="rotation";
  async function request(path,payload) {
    if(!hosted)throw Error("请双击「启动交易台.cmd」使用月度选股。");
    const settings={cache:"no-store",signal:AbortSignal.timeout(12000)};
    if(payload!=null)Object.assign(settings,{method:"POST",headers:{"Content-Type":"application/json","X-Rotation-Action":"desk"},body:JSON.stringify(payload)});
    let response;
    try{response=await fetch("/rotation/"+path,settings);}
    catch{throw Error("本机交易台连接超时，请检查服务是否仍在运行。");}
    const result=await response.json().catch(()=>null);
    if(!result)throw Error("服务未返回可识别数据，请重新双击「启动交易台.cmd」打开新版。");
    if(!response.ok)throw Error(result.message||"月度轮动读取失败。");
    return result;
  }

  function notify(msg="") { text("rotationFeedback",msg); }
  function buttons() {
    const real=mode==="account";
    $("rotationBuild").disabled=busy||accLoading||!selected()||(real&&!book)||!!draft;
    $("rotationRead").disabled=accLoading||busy;
    text("rotationBuild",busy?"正在核对…":real?"生成调仓清单":"生成试算清单");
    $("rotationResearch").setAttribute("aria-pressed",String(!real));
    $("rotationReal").setAttribute("aria-pressed",String(real));
    $("rotationHoldings").hidden=!real;
    $("rotationReference").disabled=busy||!book||!!draft;
  }
  function clearDraft(){
    if(!draft)return;
    draft=null;
    $("rotationDraft").hidden=true;
    field("symbol").readOnly=field("qty").readOnly=field("price").readOnly=false;
    field("side").disabled=false;
    form.reset();
    buttons();
  }
  function invalidate(msg=""){
    ++sequence; plan=null; busy=false; deadline=0; clearDraft();
    $("rotationList").hidden=true; $("rotationRows").replaceChildren();
    $("rotationReference").hidden=true; notify(msg); buttons();
  }
  function updateAllocation(){
    const raw=$("rotationBudget").value.trim(), n=Number(raw);
    const ok=/^\d{1,11}(?:\.\d{1,2})?$/.test(raw)&&n>0;
    text("rotationAllocation",ok?"每只目标 "+price(n/5)+"。预算包含纳入持仓和预估费用。":"总预算含纳入持仓，每只目标 20%，按整股取整。");
    return ok;
  }
  function showMethod(){
    const group=selected(), list=snapshot.selection;
    if(!group)return;
    for(const item of $("rotationChoices").children)item.setAttribute("aria-pressed",String(item.dataset.rule===rule));
    text("rotationLabel",group.label+" · 前五");
    text("rotationMethod",group.start+" 至 "+group.end+"　·　"+group.lookback+" 日回看"+(group.skip?"，跳过最近 21 个交易日":"，包含最近一个月"));
    const body=$("rotationPicks");body.replaceChildren();
    const overlap=[];
    for (const pick of group.picks) {
      const howMany=list.strategies.filter(r=>r.picks.some(x=>x.symbol===pick.symbol)).length;
      if(howMany>1)overlap.push(pick.symbol+" ×"+howMany);
      const r=body.insertRow(),sym=r.insertCell();
      const view=btn(pick.symbol,()=>{
        $("signalStrategy").value="intraday";
        const options=$("signalSymbol");
        if(![...options.options].some(o=>o.value===pick.symbol))options.add(new Option(pick.symbol,pick.symbol));
        options.value=pick.symbol;options.dispatchEvent(new Event("change"));
        nav("signals");
      },"rot-link ticker");
      view.title="查看 "+pick.symbol+" 分钟 K 线";
      sym.append(make("span",String(pick.rank).padStart(2,"0"),"rot-rank"),view);
      const perf=r.insertCell();perf.textContent=sign(pick.momentum)+pct(pick.momentum);
      perf.className=pick.momentum<0?"down":"up";
      const volume=r.insertCell();volume.textContent="#"+pick.liquidity_rank;
      volume.title="日成交额中位数 "+price(pick.turnover);
      r.insertCell().textContent=pick.close<1?"$"+csvPrice(pick.close):price(pick.close);
      r.insertCell().textContent=pct(pick.weight).replace(".00%","%");
    }
    const joint=$("rotationOverlap");joint.replaceChildren();
    const head=make("span",overlap.length?"多套入选":"本套与其他方案无重合");
    joint.append(head,...overlap.map(s=>make("span",s,"rot-tag")),make("span","点代码看分钟 K 线","rot-guide"));
    const prior=snapshot.changes, changes=prior?.groups?.[rule];
    $("rotationChanges").hidden=!changes;
    if(changes){
      text("rotationChangeTitle","较 "+prior.month+" 名单"+(prior.historical?"（历史复算）":""));
      const rows=$("rotationChangeRows");rows.replaceChildren();
      for(const [key,name] of changeTypes){
        const line=make("div");line.append(make("span",name),changes[key].join("  ·  ")||"无");
        rows.append(line);
      }
    }
    pairs($("rotationFacts"),[
      ["月末 / 月首成分",list.prior+" / "+list.opening+" 只"],
      ["交集 / 成交额有效",list.universe+" / "+list.eligible+" 只"],
      ["成交额区间",list.liquidity_first+" 至 "+list.liquidity_last],
      ["候选 / 有效动量",group.candidates+" / "+group.eligible+" 只"],
      ["上市历史不足",[...new Set([...list.short,...group.short])].join("、")||"无"],
      ["纳入 / 移出成分",(list.added.join("、")||"无")+" / "+(list.removed.join("、")||"无")],
      ["本机生成（美东）",stamp(snapshot.created)]
    ]);
    buttons();
  }
  function showSelection(){
    const wrap=$("rotationChoices");wrap.replaceChildren();
    snapshot.selection.strategies.forEach((r,i)=>{
      const card=btn("",()=>{
        if(rule===r.id)return;
        rule=r.id;recheck=null;
        const hadScope=chosen().length>0;
        for(const box of $("rotationOwned").querySelectorAll("input"))box.checked=false;
        invalidate(hadScope?"切换方案后已清空勾选，请重新指定纳入的持仓。":"");showMethod();
      },"rot-choice");
      card.dataset.rule=r.id;
      const title=make("span",null,"rot-title");
      title.append(make("strong",r.label));
      if(i===0)title.append(make("span","优先","rot-priority"));
      card.append(title,make("span",r.picks.map(v=>v.symbol).join("  ·  "),"rot-names"));
      wrap.append(card);
    });
    showMethod();
  }
  async function preset(action){
    const sel=snapshot?.selection;
    if(!sel||!current())return;
    const id=++preferredRequest, seq=sequence;
    const payload=action==="save"?{selection:sel.id,rule,budget:$("rotationBudget").value.trim()}:
      action==="clear"?{clear:true}:{};
    if(action==="save"&&!updateAllocation()){notify("请先指定有效美元预算。");return;}
    try{
      const result=await request("reference",payload);
      if(id!==preferredRequest||sel.id!==snapshot?.selection?.id)return;
      $("forgetRotation").hidden=!result.saved;
      const ref=result.reference;
      text("rotationPresetNote",result.saved?("本机已记住 "+ref.label+" · "+price(ref.budget)+"。每月自动试算，不保存持仓选择。"):
        "可选。仅在本机保存方案和金额，每月自动试算，持仓需重新勾选。");
      if(ref&&ref.selection===sel.id&&current()&&seq===sequence&&mode==="research"&&!draft&&action!=="clear"){
        rule=ref.rule;
        $("rotationBudget").value=ref.budget;
        updateAllocation();showMethod();
        showPlan({...ref,late:snapshot.late},false);
      }
    }catch(e){
      if(id===preferredRequest){text("rotationPresetNote",e.message);$("forgetRotation").hidden=false;}
    }
  }
  function showState(data){
    const previous=snapshot;
    const refresh=previous?.selection?.id!==data.selection?.id||previous?.month!==data.month;
    snapshot=data;
    if(refresh){
      if(previous?.month!==data.month){
        mode="research";book=null;recheck=null;$("rotationOwned").replaceChildren();
        rule="all6x";$("rotationBudget").value="";updateAllocation();
      }
      invalidate();
    }
    const ready=data.status==="ready"&&!!selected();
    $("rotationReady").hidden=!ready;
    $("rotationProgress").hidden=ready;
    $("rotationRetry").hidden=!hosted||data.status!=="error";
    text("rotationStatus",ready?(data.late?"本月名单 · 已过首日":"本月名单已生成"):
      data.status==="loading"?"选股中":data.status==="error"?"待补数据":"等待更新");
    $("rotationStatus").className="badge"+(ready?"":" pale");
    text("rotationMessage",data.note||"尚无可用名单。");
    $("rotationBar").hidden=!data.total;
    if(data.total){$("rotationBar").max=data.total;$("rotationBar").value=data.count||0;}
    $("rotationDates").replaceChildren();
    const dates=data.month?["美东 "+data.signal+" 收盘信号",data.first+" 计划调仓",sessionNames[data.session]||"交易时段待核实"]:["月首生成四套名单"];
    for(const label of dates)$("rotationDates").append(make("span",label));
    if(ready){
      if(refresh){
        showSelection();preset("load");
      }
      text("rotationNext","下次检查　美东 "+data.next_first+" 08:00 起。服务运行时自动选股，停机后下次启动补算当月。"+(data.late?" 当前已过月初，若现在调仓，请重新核对现价和预算。":""));
    }
  }
  async function refresh(retry=false){
    if(!current()||fetching)return;
    clearTimeout(timer);
    fetching=true;
    try {
      const result=await request(retry?"retry":"state",retry?{}:null);
      if(current())showState(result);
    }catch(e){if(current())showState({status:"error",note:e.message});}
    finally {
      fetching=false;
      if(current()&&hosted)timer=setTimeout(refresh,retry||snapshot?.status==="loading"?1800:30000);
    }
  }
  async function readBook(){
    if(mode!=="account"||accLoading)return;
    const previousRule=rule,last=book||recheck?.book, included=book?chosen():recheck?.include||[];
    book=null;accLoading=true;
    invalidate();
    $("rotationOwned").replaceChildren();
    $("rotationConnect").hidden=true;
    text("rotationAccountNote","正在核对本机持续读取的账户…");
    try{
      const data=await request("account",{});
      if(!current()||mode!=="account"||!selected())return;
      book=data;recheck=null;
      document.querySelector(".connection").lastChild.textContent="uSMART 已读取持仓";
      text("rotationAccountNote","现金 "+price(data.cash)+" · 美东 "+stamp(data.read_at)+"。"+(!data.positions.length?"已核实暂无美股持仓。":"新增或股数变化的持仓请重新勾选。"));
      for(const row of data.positions){
        const label=make("label"),input=make("input");
        input.type="checkbox";input.value=row.symbol;input.disabled=row.qty==null;
        input.checked=!!(previousRule===rule&&last?.ref===data.ref&&included.includes(row.symbol)&&
          last.positions.some(x=>x.symbol===row.symbol&&x.qty===row.qty)&&row.qty!=null);
        input.onchange=()=>invalidate();
        label.append(input,make("strong",row.symbol),make("span",row.qty==null?"非普通整股 · 保留":row.qty+" 股"));
        $("rotationOwned").append(label);
      }
    }catch(e){
      if(current()&&mode==="account"){text("rotationAccountNote",e.message);$("rotationConnect").hidden=false;}
    }finally{accLoading=false;buttons();}
  }
  function changeMode(next){
    if(next===mode)return;
    mode=next;book=null;recheck=null;
    invalidate();
    $("rotationOwned").replaceChildren();
    if(mode==="account")readBook();
  }
  function showPlan(result,scroll=true){
    plan=result;
    deadline=plan.live?Math.min(...plan.rows.filter(r=>r.stamp).map(r=>Date.parse(r.stamp)+60000),plan.expires*1000):0;
    $("rotationList").hidden=false;
    $("rotationReference").hidden=true;
    text("rotationListTitle",result.label+" · "+(result.mode==="account"?"持仓调仓":"预算试算"));
    text("rotationKind",result.live?(result.orders?"uSMART · 待逐笔预览":"无须调仓"):"仅研究 · 不可下单");
    text("rotationPlanNote",result.note);
    const numbers=$("rotationNumbers");numbers.replaceChildren();
    const items=[["总预算",price(result.budget)],["预计卖出",price(result.sell)],["预计买入",price(result.buy)],
                 ["本轮待成交估费",price(result.fees)],["未分配余额",price(result.remaining)]];
    for(const [name,v] of items){const part=make("div");part.append(make("small",name),make("strong",v));numbers.append(part);}
    text("rotationPriceHead",result.live?"参考限价":"参考价");
    const body=$("rotationRows");body.replaceChildren();
    for(const item of result.rows){
      const tr=body.insertRow();
      tr.insertCell().append(make("strong",item.symbol));
      const cls=item.side==="buy"?"up":item.side==="sell"?"down":"";
      tr.insertCell().append(make("strong",op[item.side],cls));
      for(const value of [item.held??"—",item.target??"—",item.qty?((item.side==="sell"?"−":"+")+item.qty):"—",
        item.price?("$"+Number(item.price).toLocaleString("en-US",{minimumFractionDigits:2,maximumFractionDigits:4})):"—",item.qty?price(item.value):"—",item.reason]){
        tr.insertCell().textContent=value;
      }
      const action=tr.insertCell();
      if(item.allowed&&result.live)action.append(btn("转入交易页",()=>openDraft(item),"rot-link"));
      else action.textContent=item.blocked||(item.qty?"仅试算":"—");
      const headers=body.closest("table").tHead.rows[0].cells;
      for(const cell of tr.cells)cell.dataset.label=headers[cell.cellIndex].textContent;
    }
    text("rotationLimits",result.orders+" 笔 · 每单按 $1 估算。"+
      (Number(result.previous_fees)?" 本月已成交轮动估费 "+price(result.previous_fees)+" 已从预算中扣除。":"")+
      (Number(result.reserved)?" 未勾选的同名持仓预留 "+price(result.reserved)+"，不挪给其他股票。":"")+
      (result.mode==="account"?" 纳入 "+(result.included.join("、")||"无")+"。保留 "+(result.protected.join("、")||"无")+"。账户快照（美东）"+stamp(result.read_at)+"。":" 未计入原有持仓。")+
      (result.live?" 报价取生成时买一或卖一，限价不保证成交。":"")+(result.late?" 已过月初，请重新核对现价和预算。":""));
    text("rotationListFeedback","");
    tick();
    if(scroll)$("rotationList").scrollIntoView({block:"nearest"});
  }
  async function build(reference=false){
    if(!updateAllocation()){notify("请输入正数金额，最多两位小数。");return;}
    if(!selected()||busy||draft||accLoading)return;
    if(mode==="account"&&!book){notify("请先读取持仓。");return;}
    invalidate();busy=true;buttons();
    const seq=sequence, include=chosen();
    const quantities=Object.fromEntries((book?.positions||[]).filter(x=>include.includes(x.symbol)).map(x=>[x.symbol,x.qty]));
    const targets=new Set(selected().picks.map(p=>p.symbol));
    const seen=book?Object.fromEntries(book.positions.filter(x=>targets.has(x.symbol)).map(x=>[x.symbol,x.qty])):undefined;
    const body={rule,mode,budget:$("rotationBudget").value.trim(),include,quantities,ref:book?.ref,book:seen,
      selection:snapshot.selection.id,reference_only:reference};
    try{
      for(let i=0;i<6;i++){
        const result=await request("plan",body);
        if(seq!==sequence||!current())return;
        if(result.status==="ok"){notify();showPlan(result);return;}
        if(result.status!=="waiting")throw Error("无法核对调仓清单。");
        notify(result.reason+(i<5?" 正在等待报价…":" 可重试或选择参考价试算。"));
        if(i===5){$("rotationReference").hidden=false;return;}
        await new Promise(resolve=>setTimeout(resolve,900));
        if(seq!==sequence||!current())return;
      }
    }catch(e){if(seq===sequence)notify(e.message);}
    finally{if(seq===sequence){busy=false;buttons();}}
  }
  function lockDraft(){
    if(!draft)return;
    field("symbol").readOnly=field("qty").readOnly=field("price").readOnly=true;
    field("side").disabled=true;
  }
  async function openDraft(item){
    if(!plan?.live||!item.allowed||draft||busy)return;
    const dirty=()=>window.chartDesk?.hasDraft()||field("symbol").value||field("price").value||field("qty").value||
      field("symbol").disabled||$("orderDialog").open;
    if(dirty()){text("rotationListFeedback","交易页已有委托，请先处理或清空原草稿。");return;}
    const seq=sequence;
    busy=true;buttons();
    try{
      const result=await request("draft",{plan_id:plan.plan_id,symbol:item.symbol});
      if(seq!==sequence||!current()||dirty())return;
      if(result.plan_id!==plan.plan_id||result.symbol!==item.symbol||result.side!==item.side||
         result.qty!==item.qty||result.price!==item.price)throw Error("清单已变化，请重新生成。");
      draft=result;
      for(const name of ["symbol","qty","side","price"])field(name).value=result[name];
      lockDraft();
      $("rotationDraft").hidden=false;
      text("rotationDraftTitle",result.label+" · "+result.month+" · 未提交");
      text("rotationDraftInfo",op[result.side]+" "+result.symbol+"，"+result.held+" → "+result.target+
        " 股。美东 "+stamp(result.stamp)+" 参考限价。若需调整，请关闭草稿重新计算。"+(result.late?" 本月已过计划调仓日。":""));
      text("tradeNote","请核对本笔限价和股数，预览后仍需输入交易密码确认。");
      nav("trade");
    }catch(e){if(seq===sequence)text("rotationListFeedback",e.message);}
    finally{busy=false;buttons();}
  }
  function ticket(){
    if(!draft)return null;
    if(field("symbol").value!==draft.symbol||field("side").value!==draft.side||
      Number(field("qty").value)!==draft.qty||Number(field("price").value)!==Number(draft.price)||
      !plan?.live||plan.plan_id!==draft.plan_id||Date.now()>=deadline){
      text("tradeNote","清单已改变或报价过期，请返回月度轮动重新生成。");
      return false;
    }
    return {side:draft.side,symbol:draft.symbol,qty:draft.qty,price:draft.price,
            rotation:{plan_id:draft.plan_id,symbol:draft.symbol}};
  }
  function submitted(){
    recheck=book?{book,include:chosen()}:null;
    book=null;$("rotationOwned").replaceChildren();
    text("rotationAccountNote","请在本机委托记录查回，待持仓更新后再刷新。");
    invalidate("本次确认已结束，请先查回成交结果，再刷新持仓生成剩余清单。");
  }
  function tick(){
    if(!plan?.live||!deadline||!plan.orders)return;
    const left=Math.ceil((deadline-Date.now())/1000);
    if(left<=0){
      for(const b of $("rotationRows").querySelectorAll("button"))b.disabled=true;
      text("rotationKind","报价已过期 · 重新生成");
    }else if(plan.rows.some(r=>r.allowed))text("rotationKind","报价有效期最多 "+left+" 秒 · 未下单");
    else text("rotationKind","待核实 · 无可预览委托");
  }
  function navigate(view){
    clearTimeout(timer);
    if(view==="rotation"){
      if(draft&&!$("orderDialog").open)clearDraft();
      refresh();return;
    }
    if(busy||accLoading){sequence++;busy=false;buttons();if(accLoading)text("rotationAccountNote","请刷新持仓。");}
    if(view==="account"){book=null;recheck=null;$("rotationOwned").replaceChildren();text("rotationAccountNote","请重新读取持仓。");invalidate();}
    else if(draft&&view!=="trade"&&!$("orderDialog").open)clearDraft();
  }
  function download(name,rows){
    const csv=rows.map(r=>r.map(value=>{
      const s=String(value??"");
      return '"'+(/^[=+@\t\r]/.test(s)?"'":"")+s.replaceAll('"','""')+'"';
    }).join(",")).join("\r\n");
    const a=make("a");a.href=URL.createObjectURL(new Blob(["\uFEFF"+csv],{type:"text/csv;charset=utf-8;"}));
    a.download=name+".csv";a.click();setTimeout(()=>URL.revokeObjectURL(a.href),1000);
  }
  $("exportRanks").onclick=()=>{
    const list=snapshot.selection;
    download("纳指100四套名单_"+list.month,[["月份","信号日","计划调仓日","方案","名次","股票","目标权重","动量起点","动量终点","动量收益","成交额排名","20个全天日成交额中位数（美元）","信号收盘价（美元）"],
      ...list.strategies.flatMap(r=>r.picks.map(p=>[list.month,list.signal,list.first,r.label,p.rank,p.symbol,
        pct(p.weight),r.start,r.end,pct(p.momentum),p.liquidity_rank,p.turnover.toFixed(2),csvPrice(p.close)]))]);
  };
  $("exportChanges").onclick=()=>{
    const prior=snapshot.changes,list=snapshot.selection;
    if(!prior)return;
    download("纳指100名单变化_"+list.month,[["上月","本月","方案","名单变化","股票","上月来源","用途"],
      ...list.strategies.flatMap(r=>changeTypes.flatMap(([k,name])=>prior.groups[r.id][k].map(
        symbol=>[prior.month,list.month,r.label,name,symbol,prior.historical?"历史复算":"上月存档","仅比较名单"])))]);
  };
  $("exportPlan").onclick=()=>{
    if(!plan)return;
    const kind=plan.mode==="research"?"空仓试算":plan.live?"账户清单（未提交）":"持仓参考价试算";
    download("调仓_"+rule+"_"+plan.month,[["月份","信号日","生成时间","方案","用途","预算美元","股票","方向","原股数","目标股数","调整股数","参考价","价格来源","报价时间","预计金额","估费","说明","本月轮动已成交估费","保留额度","剩余预算"],
      ...plan.rows.map(r=>[plan.month,plan.signal,plan.generated,plan.label,kind,plan.budget,r.symbol,op[r.side],r.held,r.target,
        r.side==="sell"?-r.qty:r.qty,csvPrice(r.price),!r.price?"":r.stamp?"盈立常规盘":selected().picks.some(p=>p.symbol===r.symbol)?"信号日收盘":"持仓参考市值",
        r.stamp,r.value,r.fee,r.blocked||r.reason,plan.previous_fees,plan.reserved,plan.remaining])]);
  };
  $("rotationRetry").onclick=()=>refresh(true);
  $("saveRotation").onclick=()=>preset("save");
  $("forgetRotation").onclick=()=>preset("clear");
  $("rotationBudget").oninput=()=>{invalidate();updateAllocation();};
  $("rotationResearch").onclick=()=>changeMode("research");
  $("rotationReal").onclick=()=>changeMode("account");
  $("rotationRead").onclick=readBook;
  $("rotationConnect").onclick=()=>nav("account");
  $("rotationForm").onsubmit=e=>{e.preventDefault();build();};
  $("rotationReference").onclick=()=>build(true);
  $("closeRotationDraft").onclick=()=>{
    if($("orderDialog").open||field("symbol").disabled)return;
    clearDraft();text("tradeNote","已关闭轮动草稿。");nav("rotation");
  };
  const isCurrent=requested=>!!draft&&plan?.live&&draft.plan_id===requested.plan_id&&
    draft.symbol===requested.symbol&&plan.plan_id===requested.plan_id&&Date.now()<deadline;
  window.rotationDesk={navigate,ticket,lockDraft,submitted,isCurrent};
  setInterval(tick,1000);
  window.addEventListener("pagehide",()=>{clearTimeout(timer);book=null;recheck=null;invalidate();$("rotationOwned").replaceChildren();});
  window.addEventListener("pageshow",e=>{if(e.persisted&&current())refresh();});
  buttons(); if(current())refresh();
})();
