"use strict";
(() => {
  const hot=["AAPL","NVDA","MSFT","TSLA","AMZN","META","GOOGL"], key="desk-watch-v1";
  const get=(k,d)=>{try{return JSON.parse(localStorage.getItem(k))??d;}catch{return d;}};
  const put=(k,v)=>{try{localStorage.setItem(k,JSON.stringify(v));return true;}catch{return false;}};
  let own=get(key,[]);own=Array.isArray(own)?[...new Set(own.filter(v=>typeof v==='string'&&vcpTicker(v)===v&&v))].slice(0,50):[];
  const ticket=$("ticketForm"), el=n=>ticket.elements.namedItem(n), mode=()=>$("signalStrategy").value;
  let selection="",loading=null,lastFetch=0,bars=[],daily=false,vcpData=null,focus=-1,active=null,entry=null,claiming=false,lastChoices="";
  let chartDays=[],history=[],dayKeys=[],cursor=null,historyMsg='',noOlder=false,sourceSession=null;
  const broker=()=>$("minuteSource").value==="broker", dayFmt=new Intl.DateTimeFormat('en-CA',{timeZone:'America/New_York',year:'numeric',month:'2-digit',day:'2-digit'});
  const upgradeUrl=(s,useBroker)=>'http://127.0.0.1:58965/#signals'+(s?'/'+encodeURIComponent(s)+(useBroker?'/broker':''):'');
  const legacy=hosted&&location.port==='58964'?fetch('/desk/version',{cache:'no-store',signal:AbortSignal.timeout(3000)}).then(r=>r.json()).then(v=>{
    const old=v.service==='ky-chart-desk-v1'&&!v.minute_history;
    if(old){$("legacyHistoryDesk").hidden=false;$("upgradedDesk").onclick=()=>{$("upgradedDesk").href=state.view==='account'?'http://127.0.0.1:58965/#account':upgradeUrl(signalTicker(),broker());};}
    return old;
  }).catch(()=>false):Promise.resolve(false);
  async function chartReply(res){
    const mime=res.headers?.get('content-type');let r;
    if(!mime||mime.toLowerCase().includes('json')){
      try{r=await res.json();}catch{} // An HTML error page is not a broker response.
    }
    if(r&&typeof r==='object')return r;
    if(res.status===403)throw Error('本机交易台拒绝了当前页面的请求，请从启动交易台打开。');
    if(res.status===404)throw Error('当前服务没有此行情接口，请从「启动交易台」打开新版。');
    throw Error('行情服务未返回有效数据'+(res.status?'（HTTP '+res.status+'）':'')+'。');
  }
  const seenKey=id=>"desk-vcp-seen-v2:"+id;
  function remember(symbol){if(!own.includes(symbol)&&own.length<50){own.push(symbol);put(key,own);}lastChoices="";}
  function minuteSelect(symbol){const select=$("signalSymbol");if(![...select.options].some(o=>o.value===symbol))select.add(new Option(symbol,symbol));select.value=symbol;select.dispatchEvent(new Event('change'));}
  function choose(symbol){if(mode()==="vcp"){$("vcpSymbol").value=symbol;$("vcpSelect").requestSubmit();}else minuteSelect(symbol);}
  function chips(node,values,symbol){node.replaceChildren();for(const value of values){const b=document.createElement('button');b.type='button';b.textContent=value;b.setAttribute('aria-pressed',value===symbol);b.onclick=()=>choose(value);node.append(b);}}
  function controls(m,symbol){const signature=[m,symbol,...own].join('|');if(signature===lastChoices)return;lastChoices=signature;
    $("minuteHistoryTools").hidden=m!=="intraday";$("deskPick").hidden=m==="opening0935";$("minutePick").hidden=m!=="intraday";$("vcpLinks").hidden=m!=="vcp";$("stockChartPanel").hidden=m==="opening0935";
    chips($("hotList"),hot,symbol);chips($("ownList"),own.filter(v=>m!=="vcp"||!["TQQQ","QQQ"].includes(v)),symbol);if(!$("ownList").children.length)$("ownList").textContent="尚无自选";
    $("removeOwn").hidden=!own.includes(symbol);for(const o of $("signalSymbol").options)o.hidden=m==="opening0935"&&!["TQQQ","QQQ"].includes(o.value);
  }
  $("minutePick").onsubmit=e=>{e.preventDefault();const s=vcpTicker($("minuteInput").value);if(own.length>=50&&!own.includes(s)){$("minuteHint").textContent="最多保存 50 只自选股，请先移出一只。";return;}if(!s){$("minuteHint").textContent="请输入美股代码，例如 AAPL。";return;}$("minuteHint").textContent="";remember(s);minuteSelect(s);$("minuteInput").value="";};
  $("removeOwn").onclick=()=>{own=own.filter(s=>s!==signalTicker());put(key,own);lastChoices="";sync();};
  $("signalStrategy").addEventListener('change',()=>{if(mode()==='opening0935'&&!["TQQQ","QQQ"].includes($("signalSymbol").value))minuteSelect('TQQQ');});
  function leave(){loading?.abort();loading=null;selection="";entry=null;}
  function note(text){$("chartMessage").textContent=text;}
  const fmt=n=>Number.isFinite(n)?n.toFixed(2):'—';
  const et=new Intl.DateTimeFormat('zh-CN',{timeZone:'America/New_York',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hourCycle:'h23'});
  let liveLine=null,trace=[],traceScope="",traceKey="";
  function traceTick(scope,ts,price){
    if(scope!==traceScope){traceScope=scope;trace=[];traceKey="";}
    if(price!=null){const end=trace.at(-1);if(!end||ts>end[0])trace.push([ts,price]);else if(ts===end[0])end[1]=price;
      trace=trace.filter(x=>ts-x[0]<=300000).slice(-180);}
    const last=trace.at(-1),signature=[scope,trace.length,trace[0]?.[0],last?.[0],last?.[1],price!=null].join("/");
    if(signature===traceKey)return;traceKey=signature;const cv=$("vcpLiveTrace"),hide=price==null||trace.length<2;cv.toggleAttribute("hidden",hide);
    setText('vcpTraceNote',price==null?'':trace.length<2?'报价走势：等待下一笔不同时间的报价。':'近 5 分钟本页采集 · '+trace.length+' 个报价时点');
    if(hide){cv.querySelector('path').removeAttribute('d');return;}
    const prices=trace.map(x=>x[1]),lo=Math.min(...prices),hi=Math.max(...prices),dt=last[0]-trace[0][0];
    cv.querySelector('path').setAttribute('d',trace.map(([t,p],i)=>(i?'L':'M')+(2+236*(t-trace[0][0])/dt).toFixed(1)+','+(hi===lo?17:31-28*(p-lo)/(hi-lo)).toFixed(1)).join(' '));
  }
  const tickTime=new Intl.DateTimeFormat('zh-CN',{timeZone:'America/New_York',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',second:'2-digit',hourCycle:'h23'});
  function setText(id,v){const n=$(id);if(n.textContent!==v)n.textContent=v;}
  function updateLive(){
    const s=signalTicker(),on=state.view==='signals'&&mode()==='vcp'&&!!s;
    $("vcpLiveStrip").hidden=!on;
    if(!on){$("vcpQuoteDetails").hidden=true;liveLine=null;return;}
    const running=liveBroker.status==='running',q=liveBroker.quotes?.[s],now=Date.now(),ts=Date.parse(q?.as_of);
    const span=liveHours?.windows?.find(w=>Date.parse(w.start)<=now&&now<Date.parse(w.end));
    const price=Number(q?.price),known=running&&!liveBroker.quote_error&&q?.symbol===s&&price>0&&Number.isFinite(price);
    const fresh=known&&['REGULAR','PREMARKET','POSTMARKET','OVERNIGHT'].includes(span?.session)&&ts>=Date.parse(span.start)&&now-ts>=0&&now-ts<60000;
    const active=running||liveBroker.status==='connecting';$("vcpLiveStart").hidden=active||!hosted;
    setText('vcpLiveBadge','盈立 API · '+(fresh?'本时段报价':known?'历史／延迟报价':active?'等待报价':'未连接'));
    setText('vcpLivePrice',known?'$'+fmt(price):'—');
    const etTime=Number.isFinite(ts)?tickTime.format(ts)+' 美东':'未返回时间';
    setText('vcpLiveMeta',known?'报价 '+etTime+'　买一 '+(Number(q.bid)>0?fmt(+q.bid):'—')+' / 卖一 '+(Number(q.ask)>0?fmt(+q.ask):'—'):(liveBroker.quote_error||liveBroker.message||(active?'正在等待 '+s+' 的券商行情。':'开启持续读取即可看此股报价。')));
    const received=Date.parse(liveBroker.quote_read_at);
    setText('vcpFeedTime',running&&Number.isFinite(received)?'最近一次接口回包 '+tickTime.format(received)+' 美东 · 目标每 0.5 秒查询':'');
    const pivot=vcpData?.symbol===s?Number(vcpData.pivot):0;
    const compare=fresh&&span.session==='REGULAR'&&vcpData?.status==='ok'&&pivot>0;
    $("vcpQuoteDetails").hidden=!compare;
    if(compare)setText('vcpQuoteDistance',signed(price/pivot-1,pct));
    setText('vcpLivePivot',(fresh&&pivot>0?'相对枢轴 '+((price/pivot-1)*100).toFixed(2)+'% · ':'')+(fresh?'紫线为最新价，盘中仅预警。':'日线只按收盘确认；旧报价不绘为现价。'));
    traceTick(s+':'+(span?.start||'')+':'+liveBroker.status,ts,fresh?price:null);
    const next=fresh?price:null;if(next!==liveLine){liveLine=next;paint();}
  }
  $("vcpLiveStart").onclick=async()=>{await syncWatch();brokerCall('start');};
  document.addEventListener('visibilitychange',()=>{if(!document.hidden&&state.view==='signals'&&mode()==='vcp')syncWatch();});
  const stamp=r=>daily?r[0]:et.format(r[0]*1000);
  function readout(){const r=bars[focus<0?bars.length-1:focus];$("candleReadout").textContent=r?`${stamp(r)}　开 ${fmt(r[1])}　高 ${fmt(r[2])}　低 ${fmt(r[3])}　收 ${fmt(r[4])}　量 ${r[5]==null?'未提供':r[5].toLocaleString()+' 股'}`:'';}
  function paint(){const cv=$("stockCandles");cv.hidden=!bars.length;readout();if(cv.hidden)return;const w=cv.clientWidth,h=cv.clientHeight;if(!w||!h)return;
    const d=devicePixelRatio||1;cv.width=Math.round(w*d);cv.height=Math.round(h*d);const c=cv.getContext('2d');c.scale(d,d);const L=8,R=w-72,T=16,B=h*.70,V=h-24;
    const lines=daily&&vcpData?[['枢轴',vcpData.pivot,'#2564b3'],['支撑',vcpData.support,'#b25b12']].filter(x=>x[1]>0):[];
    if(daily&&liveLine!=null)lines.push(['现价',liveLine,'#8345a3']);
    const prices=bars.flatMap(r=>[r[2],r[3]]).concat(lines.map(x=>x[1]));let lo=Math.min(...prices),hi=Math.max(...prices);const pad=Math.max((hi-lo)*.07,hi*.0002);lo-=pad;hi+=pad;
    const y=v=>B-(v-lo)/(hi-lo)*(B-T),dx=(R-L)/bars.length,x=i=>L+(i+.5)*dx,vol=Math.max(1,...bars.map(r=>r[5]||0));c.font='11px system-ui';c.textAlign='left';
    for(let j=0;j<=3;j++){const price=lo+(hi-lo)*j/3,yy=y(price);c.strokeStyle='#e3ebec';c.beginPath();c.moveTo(L,yy);c.lineTo(R,yy);c.stroke();if(!lines.some(line=>Math.abs(y(line[1])-yy)<16)){c.fillStyle='#47636a';c.fillText(fmt(price),R+5,yy+3);}}
    bars.forEach((r,i)=>{const a=x(i),bw=Math.min(11,Math.max(1,dx*.65));c.fillStyle=c.strokeStyle=r[4]>=r[1]?'#067967':'#b44d46';c.beginPath();c.moveTo(a,y(r[2]));c.lineTo(a,y(r[3]));c.stroke();c.fillRect(a-bw/2,Math.min(y(r[1]),y(r[4])),bw,Math.max(1,Math.abs(y(r[4])-y(r[1]))));if(r[5]!=null){const vh=(V-B-9)*r[5]/vol;c.fillRect(a-bw/2,V-vh,bw,vh);}});
    if(!daily&&bars.length>1){
      c.save();c.strokeStyle='#81949a';c.fillStyle='#37575b';c.setLineDash([3,4]);let lastLabel=-100;let before=chartDays[0];
      for(let i=1;i<bars.length;i++){const day=chartDays[i];if(!day||day===before)continue;before=day;const xp=x(i)-dx/2;c.beginPath();c.moveTo(xp,T);c.lineTo(xp,V);c.stroke();if(xp-lastLabel>52&&xp<R-50){c.fillText(day.slice(5),xp+3,T+8);lastLabel=xp;}}
      c.restore();
    }
    for(const [label,v,color] of lines){const yy=y(v);c.strokeStyle=c.fillStyle=color;c.setLineDash([5,4]);c.beginPath();c.moveTo(L,yy);c.lineTo(R,yy);c.stroke();c.setLineDash([]);c.fillText(label+' '+fmt(v),R+3,yy-3);}
    c.fillStyle='#47636a';c.fillText(stamp(bars[0]),L,h-5);c.textAlign='right';c.fillText(stamp(bars.at(-1)),R,h-5);
    if(focus>=0){c.strokeStyle='#536e77';c.beginPath();c.moveTo(x(focus),T);c.lineTo(x(focus),V);c.stroke();}
  }
  const candles=$("stockCandles");
  candles.onpointermove=e=>{
    const width=candles.clientWidth-80;
    if(!bars.length||width<=0)return;
    const index=Math.max(0,Math.min(bars.length-1,Math.floor((e.offsetX-8)/width*bars.length)));
    if(index!==focus){focus=index;paint();}
  };
  candles.onpointerleave=()=>{if(focus!==-1){focus=-1;paint();}};
  new ResizeObserver(()=>paint()).observe($("stockChartPanel"));
  function showHistory(){
    const sel=$("minuteRange"),old=sel.value,days=[...new Set(dayKeys)];
    const options=[['recent','最近 180 根（可跨日）'],['all','全部已加载'],...days.reverse().map(d=>[d,d])];
    if([...sel.options].map(o=>o.value).join('|')!==options.map(o=>o[0]).join('|')){
      sel.replaceChildren(...options.map(([v,t])=>new Option(t,v)));sel.value=options.some(o=>o[0]===old)?old:'recent';
    }
    bars=sel.value==='all'?history:sel.value==='recent'?history.slice(-180):history.filter((r,i)=>dayKeys[i]===sel.value);
    chartDays=sel.value==='all'?dayKeys:sel.value==='recent'?dayKeys.slice(-180):Array(bars.length).fill(sel.value);
    focus=-1;$("olderHistory").hidden=!broker()||!cursor||noOlder;$("refreshHistory").hidden=!broker();
    if(bars.length){
      const historical=Date.now()-(history.at(-1)[0]+60)*1000>120000;
      const label=broker()?'盈立 API':'Yahoo';
      note(label+' · '+bars.length+' 根 · '+stamp(bars[0])+' 至 '+stamp(bars.at(-1))+' 美东 · 已加载 '+days.length+' 个日期'+(sel.value==='recent'&&sourceSession?' · 尾根'+sourceSession:'')+(historical?' · 最新返回为历史／延迟数据':'')+' · 缺失分钟不补线'+historyMsg);
    }else note(historyMsg||'正在读取历史分钟线…');
    paint();
  }
  $("minuteRange").onchange=showHistory;
  $("minuteSource").onchange=()=>{sync();};
  $("olderHistory").onclick=()=>minute(signalTicker(),selection,true,true);
  $("refreshHistory").onclick=()=>minute(signalTicker(),selection,true);
  async function minute(s,id,force=false,older=false){const isBroker=broker();if(!hosted||loading||(!force&&(isBroker?lastFetch!==-Infinity:Date.now()-lastFetch<30000)))return;
    lastFetch=Date.now();const ctrl=loading=new AbortController(),timer=setTimeout(()=>ctrl.abort(),isBroker?24000:14000);$("olderHistory").disabled=$("refreshHistory").disabled=true;
    try{
      if(isBroker&&await legacy){
        if(id!==selection||loading!==ctrl)return;
        historyMsg='此窗口使用旧版服务，无法读取盈立历史 K 线。';showHistory();
        const link=$("historyUpgrade");link.href=upgradeUrl(s,true);link.textContent='在新版查看 '+s+' 的盈立 K 线 →';link.hidden=false;$("refreshHistory").hidden=true;return;
      }
      if(id!==selection||loading!==ctrl)return;
      const res=isBroker?await fetch('/account/live/history?symbol='+encodeURIComponent(s)+(older?'&start='+encodeURIComponent(cursor):''),{method:'POST',headers:{'X-Account-Action':'local-dialog'},cache:'no-store',signal:ctrl.signal}):await fetch('/chart/'+encodeURIComponent(s),{signal:ctrl.signal,cache:'no-store'});
      const r=await chartReply(res);if(id!==selection||loading!==ctrl)return;
      if(!res.ok||r.status!=='ok'||r.symbol!==s||!Array.isArray(r.candles))throw Error(r.reason||'行情接口未返回有效数据。');
      if(older){
        const first=history[0]?.[0]??Infinity, fresh=r.candles.filter(x=>x[0]<first);
        noOlder=!fresh.length||!r.cursor||r.cursor===cursor;history=[...fresh,...history];cursor=r.cursor;
        historyMsg=noOlder?' · 已到此接口返回的最早记录。':' · 已加入 '+fresh.length+' 根更早的 K 线。';
        if(fresh.length)$("minuteRange").value='all';
      }else{
        history=r.candles;cursor=r.cursor??null;noOlder=false;historyMsg=history.length?'':'该来源未返回有效历史分钟线。';sourceSession=sessionNames[r.session]||null;
      }
      dayKeys=history.map(r=>dayFmt.format(r[0]*1000));showHistory();
    }catch(err){if(id!==selection||loading!==ctrl)return;
      historyMsg=(bars.length?' · ':'')+(err.name==='AbortError'?'行情请求超时。':err instanceof TypeError?'未能连接行情服务。':err.message||'行情暂不可用。')+(isBroker?' 可重试或切换 Yahoo。':' 30 秒后重试。');showHistory();
    }finally{clearTimeout(timer);if(loading===ctrl){loading=null;$("olderHistory").disabled=$("refreshHistory").disabled=false;}}}
  function sync(){if(state.view!=='signals')return;const m=mode(),s=signalTicker(),id=m+':'+s+(m==='intraday'?':'+$('minuteSource').value:'');controls(m,s);if(selection!==id){leave();liveLine=null;$("historyUpgrade").hidden=true;selection=id;lastFetch=-Infinity;vcpData=null;bars=[];focus=-1;daily=m==='vcp';history=[];dayKeys=[];cursor=null;historyMsg='';noOlder=false;sourceSession=null;
      $("minuteRange").value='recent';$("olderHistory").hidden=true;$("refreshHistory").hidden=!broker();$("refreshHistory").disabled=false;if(m==='intraday')showHistory();else paint();
      $("stockChartTitle").textContent=(s||'自选美股')+' · '+(daily?'日 K 线':'分钟 K 线');$("stockPeriod").textContent=daily?'日线 · 收盘确认':'1 分钟 · 观察';note(!s?'先选一只股票。':hosted?'正在读取行情…':'请用「启动交易台.cmd」读取行情。');}
    if(m==='vcp'){const v=signalState.vcp;if(v!==vcpData){vcpData=v;bars=v?.symbol===s?v.candles||[]:[];focus=-1;paint();note(bars.length?'Yahoo · '+bars.length+' 根已收盘日线，截至 '+bars.at(-1)[0]+' 美东 · 蓝线枢轴 / 橙线支撑':v?.reason||'等待已收盘日线');}updateLive();checkEntry();}
    else{updateLive();$("entryNotice").hidden=true;if(m==='intraday'&&s)minute(s,id);}}
  function eligible(v){return v?.status==='ok'&&v.rule==='vcp-close-entry-v3'&&v.next_full===true&&['突破','回踩'].includes(v.entry_kind)&&v.symbol===signalTicker()&&v.entry_low>0&&v.pivot>0&&Date.parse(v.confirmed_at)<=Date.now()&&Date.now()<Date.parse(v.expires_at);}
  function unheld(s){const a=liveBroker.account;const age=Date.now()-Date.parse(a?.read_at);return liveBroker.status==='running'&&!liveBroker.account_error&&a?.incomplete===false&&a?.us_positions_verified===true&&age>=0&&age<90000&&Array.isArray(a.positions)&&a.positions.every(p=>vcpTicker(String(p.symbol))!==s||(p.quantity!=null&&p.quantity!==''&&Number(p.quantity)===0));}
  function checkEntry(){if(state.view!=='signals'||mode()!=='vcp')return;const v=signalState.vcp;entry=eligible(v)?v:null;$("entryNotice").hidden=!entry;if(!entry)return;
    const ok=unheld(v.symbol);const id=v.symbol+':'+v.as_of;$("entryTitle").textContent=v.entry_kind+'条件已满足';$("entryInfo").textContent=ok?'已核实未持仓 · 限价买单待本人确认':'待核实空仓：请开启盈立持续读取；已持仓不生成买单。';$("openDraft").hidden=!ok;$("entryConnect").hidden=['connecting','running'].includes(liveBroker.status);
    if(ok&&!claiming&&!get(seenKey(id),false)&&!dirty()){claiming=true;const claim=()=>{if(!eligible(v)||entry!==v||!unheld(v.symbol)||dirty()||get(seenKey(id),false)||state.view!=='signals')return;if(put(seenKey(id),true))open(v);};
      (navigator.locks?navigator.locks.request('vcp-draft:'+id,claim):Promise.resolve().then(claim)).finally(()=>{claiming=false;});}}
  $("entryConnect").onclick=()=>brokerCall('start');
  function dirty(){return active||el('symbol').value||el('qty').value||el('price').value||$("orderDialog").open;}
  $("openDraft").onclick=()=>{if(!eligible(entry)||!unheld(entry.symbol))return;if(dirty()){document.querySelector('[data-view="trade"]').click();$("tradeNote").textContent='请先处理或清空原有委托，再返回信号页打开草稿。';return;}put(seenKey(entry.symbol+':'+entry.as_of),true);open(entry);};
  function freshAsk(s){const q=liveBroker.quotes?.[s],age=Date.now()-Date.parse(q?.as_of);const regular=liveHours?.windows?.find(w=>w.session==='REGULAR');return liveBroker.status==='running'&&!liveBroker.quote_error&&age>=0&&age<60000&&Number(q?.ask)>0&&Date.parse(q.as_of)>=Date.parse(regular?.start)&&Date.now()<Date.parse(regular?.end)?Number(q.ask):null;}
  let priceEdited=false;
  // Mark the nearest unbroken swing high using only candles known before the breakout.
  function resistance(v){
    if(v && Object.hasOwn(v,"resistance"))return v.resistance;
    const cutoff=v?.breakout_date||v?.as_of;
    if(!cutoff||!Array.isArray(v.candles)||!(v.pivot>0))return null;
    const prior=v.candles.filter(b=>b[0]<cutoff);
    let nearest=null;
    for(let i=2;i<prior.length-2;i++){
      const price=prior[i][2];
      if(!(price>v.pivot)||[i-2,i-1,i+1,i+2].some(j=>prior[j][2]>=price))continue;
      if(prior.slice(i+1).some(b=>b[4]>price))continue;
      if(!nearest||price<=nearest.price)nearest={price,date:prior[i][0]};
    }
    if(!nearest)return null;
    const crossed=v.candles.some(b=>b[0]>=cutoff&&b[0]<=v.as_of&&b[4]>=nearest.price);
    return {...nearest,crossed};
  }
  function targetPlan(symbol,signal){
    return active?.symbol===symbol&&signal===symbol+':'+active.as_of?resistance(active):null;
  }
  function open(v){$("exitPlan").value="resistance";priceEdited=false;active=v;document.querySelector('[data-view="trade"]').click();el('side').value='buy';el('symbol').value=v.symbol;el('qty').value='';el('price').value=freshAsk(v.symbol)?.toFixed(4)??'';
    $("vcpDraft").hidden=false;$("draftHead").textContent=v.symbol+' · VCP '+v.entry_kind+'买单草稿（未提交）';$("draftBasis").textContent='美东 '+v.as_of+' 收盘确认 · 枢轴 $'+fmt(v.pivot)+' · 结构低点 $'+fmt(v.entry_low)+' · 信号收盘 $'+fmt(v.close)+'。限价用新鲜常规盘卖一，可手动修改。';
    const level=resistance(v);
    $("draftBasis").textContent+=level?' 事前阻力 $'+fmt(level.price)+'（'+level.date+' 前高）。'+(level.crossed?'收盘已达到，等待新结构。':'急涨到位时评估首次减半。'):' 当前历史窗口无可核实的上方阻力，不设固定止盈。';
    $("riskBuffer").value=get('desk-vcp-buffer','');$("riskPercent").value=get('desk-vcp-risk',0.3);sizeDraft(true);}
  let lastDraftSnap=null,lastDraftAsk=null,lastClockCheck=-Infinity;
  async function refreshDraftClock(v){const regular=liveHours?.windows?.find(w=>w.session==='REGULAR');if(Date.parse(regular?.end)>Date.now()||performance.now()-lastClockCheck<30000||Date.now()>=Date.parse(v.expires_at))return;lastClockCheck=performance.now();
    try{const r=await fetch('/signal/'+encodeURIComponent(v.symbol)+'?strategy=vcp',{cache:'no-store',signal:AbortSignal.timeout(10000)});if(r.ok){const s=await r.json();if(active===v&&state.view==='trade'&&s.vcp?.symbol===v.symbol&&s.market_hours)liveHours=s.market_hours;}}catch{} }

  function updateDraft(){if(!active||state.view!=='trade'||el('price').disabled)return;refreshDraftClock(active);const q=freshAsk(active.symbol);let filled=false;if(q&&!priceEdited&&!el('price').value){el('price').value=q.toFixed(4);filled=true;}if(filled||q!==lastDraftAsk||liveBroker.account?.read_at!==lastDraftSnap){lastDraftAsk=q;lastDraftSnap=liveBroker.account?.read_at;sizeDraft(!el('qty').value);}}
  $("exitPlan").onchange=()=>sizeDraft(true);
  function sizeDraft(fill){if(!active)return;const a=liveBroker.account,b=Number($("riskBuffer").value),p=Number(el('price').value),risk=Number($("riskPercent").value),stop=active.entry_low-b,per=p-stop;
    const fee=active.fee_per_order;
    const level=resistance(active),ask=freshAsk(active.symbol),trend=$("exitPlan").value==="trend";
    const blocked=!trend&&level&&(level.crossed||Math.max(ask||0,p)>=level.price);
    const usable=!blocked&&Number.isFinite(fee)&&fee>=0&&unheld(active.symbol)&&a.currency==='USD'&&p>active.pivot&&b>0&&stop>0&&per>0&&risk>0&&risk<=100&&Number(a.totals?.totalAssetValue)>0&&Number(a.totals?.totalCashBalance)>fee;
    const qty=usable?Math.max(0,Math.min(Math.floor((Number(a.totals.totalAssetValue)*risk/100-2*fee)/per),Math.floor((Number(a.totals.totalCashBalance)-fee)/p))):null;
    if(fill)el('qty').value=qty>0?qty:'';$("draftMath").textContent=(b>0&&stop>0?'计划止损 $'+fmt(stop)+'（未挂单）。':'请输入止损缓冲。')+(p>0&&per>0&&b>0?' 每股 1R $'+fmt(per)+'。':'')+(qty==null?' 需有效限价、风险参数及最新美元空仓账户后计算股数。':' 预算内上限 '+qty+' 股。每单 $'+fmt(fee)+'，已预留买入和一次止损卖出的费用。');
    if(level&&b>0&&stop>0&&per>0)$("draftMath").textContent+=' 到事前阻力按限价 '+fmt((level.price-p)/per)+'R，按卖一 '+(ask>stop?fmt((level.price-ask)/(ask-stop))+'R':'待报价')+'。';
    if(blocked)$("draftMath").textContent+=' 已达到原阻力，等回踩。';
    if(trend)$("draftMath").textContent+=' 持有突破计划：全天收盘越过阻力为突破，重新收低于该位为失败并复评。硬止损有效，收盘达到 +2R 后按10日线退出。';}
  for(const [id,k] of [['riskBuffer','desk-vcp-buffer'],['riskPercent','desk-vcp-risk']])$(id).oninput=()=>{put(k,$(id).value);sizeDraft(true);};el('price').addEventListener('input',()=>{priceEdited=true;sizeDraft(true);});
  $("resetDraft").onclick=()=>{if($("orderDialog").open||el('symbol').disabled)return;active=null;ticket.reset();$("vcpDraft").hidden=true;$("tradeNote").textContent='草稿已关闭。';};
  function ticketContext(){if(!active)return null;if(el('symbol').value!==active.symbol||el('side').value!=='buy'||Date.now()>=Date.parse(active.expires_at)){$("tradeNote").textContent='草稿标的、方向或有效期不符。请先关闭草稿。';return false;}return {exit_plan:$("exitPlan").value,signal_id:active.symbol+':'+active.as_of,buffer:$("riskBuffer").value,risk_pct:$("riskPercent").value};}
  window.chartDesk={sync,leave,updateLive,updateDraft,checkEntry,remember,ticketContext,resistance,targetPlan,hasDraft:()=>!!active};
  const direct=location.hash.match(/^#signals\/([A-Z]{1,6}(?:-[A-Z])?)(?:\/(broker))?$/);
  const vcpLink=location.hash.match(/^#vcp\/([A-Z]{1,6}(?:-[A-Z])?)$/);
  if(vcpLink&&!['QQQ','TQQQ'].includes(vcpLink[1])){vcpSymbol=vcpLink[1];$('vcpSymbol').value=vcpSymbol;$('signalStrategy').value='vcp';document.querySelector('[data-view="signals"]').click();syncWatch();}
  if(direct){if(direct[2])$('minuteSource').value='broker';minuteSelect(direct[1]);document.querySelector('[data-view="signals"]').click();}
  sync();setInterval(sync,30000);
})();
