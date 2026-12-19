"use strict";
const $=id=>document.getElementById(id);
const dollars=new Intl.NumberFormat("en-US",{style:"currency",currency:"USD"});
const usd=cents=>cents==null?"—":dollars.format(cents/100);
const easternDay=new Intl.DateTimeFormat("en-CA",{timeZone:"America/New_York",year:"numeric",month:"2-digit",day:"2-digit"});
const easternTime=new Intl.DateTimeFormat("zh-CN",{timeZone:"America/New_York",hour12:false,
  year:"numeric",month:"numeric",day:"numeric",hour:"numeric",minute:"numeric",second:"numeric"});
const displayTime=stamp=>easternTime.format(new Date(stamp));
let data=null,busy=false;

async function request(action="state",payload={}){
  if(busy)return;
  busy=true;$("reload").disabled=true;$("import").disabled=true;
  $("status").textContent="正在核对记录…";
  try{
    const r=await fetch("/"+action,{method:"POST",headers:{"Content-Type":"application/json","X-History-Action":"local"},
      body:JSON.stringify({...payload,context:data?.context}),cache:"no-store"});
    const result=await r.json();
    if(!r.ok)throw Error(result.error||"读取失败，请重试。");
    data=result;
    if(action==="import"){$("source").value="statements";$("file").value="";}
    $("status").textContent=action==="import"?"日结记录已核对并导入。":action==="flow"?"已保存该区间的外部资金净额。":"盈立 · 本机已保存的账户 · 美元";
  }catch(error){data=null;$("status").textContent=error.message||"账户服务暂时不可用。";}
  finally{busy=false;$("reload").disabled=false;$("import").disabled=!data||!$("file").files.length;render();}
}
function draw(rows,complete){
  const chart=$("plot"),ns="http://www.w3.org/2000/svg";
  chart.replaceChildren();chart.style.display=complete.size?"block":"none";
  if(!complete.size)return;
  let max=1;
  for(const row of complete)max=Math.max(max,Math.abs(row.pnl));
  const w=640/rows.length;
  chart.setAttribute("viewBox","0 0 640 100");chart.setAttribute("preserveAspectRatio","none");
  function mark(type,attrs){const e=document.createElementNS(ns,type);for(const [k,v] of Object.entries(attrs))e.setAttribute(k,v);chart.append(e);return e;}
  mark("line",{x1:0,x2:640,y1:50,y2:50,stroke:"#adbec3"});
  rows.forEach((r,i)=>{if(!complete.has(r))return;const h=Math.max(1,46*Math.abs(r.pnl)/max);
    const b=mark("rect",{x:i*w+w*.14,y:r.pnl>=0?50-h:50,width:w*.72,height:h,fill:r.pnl>=0?"#007966":"#a4433d"});
    const title=document.createElementNS(ns,"title");title.textContent=r.day+" "+usd(r.pnl);b.append(title);});
}
function editFlow(td,r){
  const input=document.createElement("input");input.type="number";input.step=".01";input.placeholder="净入金 USD";input.setAttribute("aria-label","两次采样之间的外部净入金");
  if(r.flow!=null)input.value=r.flow/100;
  const button=document.createElement("button");button.textContent=r.flow==null?"核实":"更正";
  button.onclick=()=>{if(input.value.trim()!==""&&input.reportValidity())request("flow",{start:r.start,end:r.stamp,amount:input.value});else input.focus();};
  td.append(input," ",button);
}
function render(){
  $("results").hidden=!data;if(!data){$("rows").replaceChildren();$("plot").replaceChildren();return;}
  const sample=$("source").value==="observations",range=$("range").value;
  const today=easternDay.format(new Date());
  const cutoff=range==="all"?"":new Date(Date.parse(today+"T00:00:00Z")-(Number(range)-1)*86400000).toISOString().slice(0,10);
  const rows=data[$("source").value].filter(r=>r.day>=cutoff);
  const complete=new Set();
  let total=0;
  for(const row of rows){
    if(row.pnl==null||(sample&&cutoff&&easternDay.format(new Date(row.start))<cutoff))continue;
    complete.add(row);
    total+=row.pnl;
  }
  $("total").textContent=complete.size?"已核实盈亏 "+usd(total):"尚无已核实盈亏";
  $("total").className=complete.size?(total>=0?"gain":"loss"):"";
  $("coverage").textContent=sample?rows.length+" 个美东采样日，"+complete.size+" 个区间计入合计。每日保留首次实际采样，首日为基准。请核实两次采样间的净入金，无转入转出时填 0。":
    complete.size+" 个日结日计入合计。每日盈亏 = 期末净值 − 期初净值 − 净入金。缺少结单的日期留空。";
  draw(rows,complete);
  $("head").replaceChildren();const hr=$("head").insertRow();
  for(const label of sample?["美东采样时间／区间","账户净值","区间盈亏","区间外部净入金"]:["日期","期初净值","期末净值","净入金","当日盈亏"]){const th=document.createElement("th");th.textContent=label;hr.append(th);}
  const body=document.createDocumentFragment();
  for(let i=rows.length-1;i>=0;i--){
    const r=rows[i],tr=document.createElement("tr");
    body.append(tr);
    const values=sample?[r.start?displayTime(r.start)+" → "+displayTime(r.stamp):displayTime(r.stamp),usd(r.nav),r.start?r.pnl==null?"待核实资金流":usd(r.pnl):"首个基准"]:
      [r.day,usd(r.opening),usd(r.closing),usd(r.flow),usd(r.pnl)];
    for(const val of values)tr.insertCell().textContent=val;
    if(sample){const td=tr.insertCell();if(r.start)editFlow(td,r);else td.textContent="—";}
  }
  $("rows").replaceChildren(body);
}
$("source").onchange=$("range").onchange=render;$("reload").onclick=()=>request();
$("file").onchange=()=>$("import").disabled=busy||!data||!$("file").files.length;
$("import").onclick=async()=>{const file=$("file").files[0];if(!file)return;if(file.size>1000000){$("status").textContent="请选择小于 1 MB 的日结 CSV。";return;}await request("import",{csv:await file.text()});};
request();
