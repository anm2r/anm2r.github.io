window.awardBook=function(root,book,load){
"use strict";
const e=v=>String(v??"").replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const norm=x=>String(x||"").toLowerCase().replace(/[ً-ْـ]/g,"").replace(/[أإآ]/g,"ا").replace(/[٠-٩]/g,c=>"٠١٢٣٤٥٦٧٨٩".indexOf(c));
const fmt=new Intl.NumberFormat("en-US",{minimumFractionDigits:2,maximumFractionDigits:2});
const money=v=>v==null?"غير معلن":fmt.format(v/100);
const uniq=aa=>[...new Set(aa)];
const win=t=>t.lines.filter(r=>r.role==="winner");
const bids=t=>t.lines.filter(r=>r.role==="bid");
const totals=rs=>rs.reduce((sum,r)=>sum+(r.repeat?0:(r.amount??0)),0);
const value=rs=>rs.some(r=>r.amount!=null)?money(totals(rs))+(rs.some(r=>r.amount==null||r.repeat)?" *":""):"غير معلن";
const num=(a,b)=>(a.offer??Infinity)-(b.offer??Infinity);
const agency=t=>t.agency||t.agency_code||"—";
const options=xs=>uniq(xs.filter(Boolean)).sort((a,b)=>a.localeCompare(b,"ar")).map(x=>`<option value="${e(x)}">${e(x)}</option>`).join("");
let items=book.items;
// السنوات الأقدم في ملفات مستقلة تُحمَّل عند اختيارها، وتبقى في الذاكرة ما دامت الصفحة مفتوحة
const older=load?(book.years||[]):[], loaded=new Map([["",book.items]]);
const yname=y=>y==="0000"?"بلا تاريخ":y;
const total=older.reduce((n,[,c])=>n+c,book.items.length);
let mode="notices",profile=null,visible=[],page=1;
const link=(kind,key,label)=>`<button class="awlink" data-kind="${kind}" data-key="${e(key)}">${e(label)}</button>`;
const supplier=r=>link("firm",r.entity,r.supplier);
const company=(t,key)=>t.lines.filter(x=>x.entity===key);
const ardate=d=>d?d.slice(0,10):"—";
const day=items.map(t=>t.observed).sort().at(-1);
root.innerHTML=`<section class="aw">
  <header class="awhead"><div><small>راصد اعتماد　/　سجل المنافسات</small><h1>الترسيات والمنافسون</h1></div>
  <span>${day?"آخر نتيجة جُمعت "+ardate(day):"في انتظار نتائج منشورة"}</span></header>
  <div class="awstats"></div>
  <div class="awtip">الأرقام ضمن النتائج المعروضة فقط. <b>*</b> مبلغ جزئي أو تكرار محتمل احتُسب مرة واحدة. الترسية لا تؤكد توقيع العقد.</div>
  <div class="awtoolbar"><div class="awtabs"><button data-tabid="notices">الترسيات</button><button data-tabid="firms">المنافسون</button><button data-tabid="agencies">الجهات</button></div>
  <button class="awexport">تصدير CSV ↓</button></div>
  <div class="awfilter${older.length?" years":""}"><input type="search" aria-label="بحث" placeholder="ابحث باسم المنشأة أو المنافسة أو الرقم المرجعي">
  <select aria-label="الجهة"><option value="">جميع الجهات</option>${options(items.map(t=>t.agency))}</select>
  <select aria-label="النشاط"><option value="">جميع الأنشطة</option>${options(items.map(t=>t.activity))}</select>
  ${older.length?`<select aria-label="السنة"><option value="">${e(yname(book.year))} والأحدث (${book.items.length})</option>${older.map(([y,n])=>`<option value="${e(y)}">${e(yname(y))} (${n})</option>`).join("")}<option value="all">كل السنوات (${total})</option></select>`:""}
  <button data-reset>مسح</button></div>
  <p class="awload" role="status"></p>
  <div class="awprofile"></div><div class="awrows"></div>
  <details class="awguide"><summary>كيف تُقرأ الأرقام؟</summary>
  <p>المصدر هو جداول المتقدمين والترسية المنشورة للزوار في اعتماد. كل رقم مرجعي يُحسب مرة واحدة مهما تعددت المجموعات والفائزون. مجموع القيم المعلنة يستبعد القيم غير المنشورة، وتشير النجمة إلى نقص قيمة أو وجود مبلغ متكرر. عند تطابق المنشأة والعرض والترسية ضمن المرجع نفسه نحسب المبلغ مرة واحدة كإجراء تحفظي، مع إبقاء الصفوف الأصلية للمراجعة. الترسية لا تثبت توقيع العقد أو مبلغ الصرف النهائي.</p>
  <p>تُجمع المنشآت بالاسم المنشور بعد ضبط المسافات فقط وتوحيد حالة الأحرف اللاتينية. اختلاف التهجئة قد يفصل منشأة واحدة، وتشابه الأسماء قد يجمع منشآت مختلفة. نسبة الفوز تقسم عدد المنافسات التي فازت بها المنشأة على مشاركاتها ذات النتائج المعروفة ضمن العينة المصفاة. لا تدخل العروض المعلقة في النسبة.</p>
  <p>المبالغ بالريال السعودي. تاريخ الرصد يخص جمع النتيجة وليس تاريخ قرار الترسية. يقتصر السجل على ما أمكن قراءته ولا يشمل كل عقود الجهة. ملفات التصدير تتبع الفلاتر وتفصل صفوف المتقدمين عن صفوف الترسية.</p>
  </details></section>`;
const $=s=>root.querySelector(".aw "+s);
const q=$("input"), [ag,act,yr]=root.querySelectorAll(".awfilter select");
const metric=(l,v)=>`<div><span>${l}</span><b dir="ltr">${v}</b></div>`;
const table=(h,rows)=>`<div class="awscroll"><table><thead><tr>${h.map(x=>`<th>${x}</th>`).join("")}</tr></thead><tbody>${rows.map(r=>`<tr>${r.map(c=>`<td>${c}</td>`).join("")}</tr>`).join("")}</tbody></table></div>`;
function notice(t){
 const wins=win(t),b=bids(t);
 const lots=uniq(t.lines.map(r=>r.lot));
 const rows=lots.map(lot=>{
  const awards=wins.filter(x=>x.lot===lot),offers=b.filter(x=>x.lot===lot).sort(num);
  const best=offers.find(r=>r.technical==="مطابق"&&r.offer!=null);
  return `${lot?`<h3>${e(lot)}</h3>`:""}
  <div class="awwin"><small>${e(awards[0]?.award_kind||"لا توجد ترسية مؤكدة")}</small>
  ${awards.map(w=>`<div>${supplier(w)} ${w.repeat?"<small>تكرار محتمل · لم يُضف للإجمالي</small>":""}<span>العرض <b>${money(w.offer)}</b></span><span>الترسية <b>${money(w.amount)}</b></span></div>`).join("")}</div>
  <div class="awline"><strong>العروض المالية (${offers.length})</strong>${best?`<span>أقل عرض مطابق فنيًا　${money(best.offer)}</span>`:""}</div>
  ${offers.length?table(["المتقدم","العرض المالي","الفحص الفني","الترسية"],offers.map(r=>{
   const same=awards.filter(w=>w.entity===r.entity);
   return [supplier(r),money(r.offer),`<span class="tech ${r.technical==="مطابق"?"pass":""}">${e(r.technical||"غير منشور")}</span>`,same.length?'<strong class="awwon">فائز</strong>':"—"];
  })):"لم تُنشر قائمة المتقدمين في هذه القراءة."}`;
 }).join("");
 const mine=profile?.kind==="firm"?company(t,profile.key):[];
 return `<details class="awnotice"><summary>
 <div><div class="awmeta">${e(t.agency)}　·　<bdi>${e(t.ref)}</bdi></div><h3>${e(t.name)}</h3>
 <div class="awmeta">${uniq(b.map(x=>x.entity)).length} متقدم　·　${e(uniq(wins.map(x=>x.supplier)).join("، ")||"النتيجة قيد المتابعة")}</div>
 ${mine.length?`<p>عرض المنشأة　${uniq(mine.filter(x=>x.role==="bid").map(x=>money(x.offer))).join("، ")||"—"}　${mine.some(x=>x.role==="winner")?"• فازت":""}</p>`:""}</div>
 <div class="awamount"><small>قيمة الترسية</small><strong>${value(wins)}</strong></div><span class="awarrow">⌄</span></summary>
 <div class="awbody"><div class="awsub">${link("agency",agency(t),t.agency)}　${e(t.branch||"")}<br>${e(t.activity||"")}　·　إغلاق التقديم <bdi>${e(ardate(t.deadline))}</bdi>　·　مدة العقد ${e(t.contract_duration||"غير معلنة")}</div>
 ${rows}<div class="awline"><span>رُصدت النتيجة ${ardate(t.first)}　·　نسخة ${t.revision}</span>
 <a href="${e(t.url)}" target="_blank" rel="noopener noreferrer">فتح الإعلان في اعتماد ↗</a></div></div></details>`;
}
function companies(data){
 const all=new Map();
 for(const t of data){
  for(const key of uniq(t.lines.map(x=>x.entity))){
    const rr=company(t,key),w=rr.filter(r=>r.role==="winner");
    if(!all.has(key))all.set(key,{key,name:rr[0].supplier,n:0,settled:0,wins:0,w:[],ag:new Set(),ok:0});
    const f=all.get(key);f.n++;f.ag.add(agency(t));if(win(t).length)f.settled++;
    if(w.length)f.wins++; f.w.push(...w);
    if(rr.some(r=>r.technical==="مطابق"))f.ok++;
  }
 }
 return [...all.values()].sort((a,b)=>b.n-a.n||totals(b.w)-totals(a.w));
}
function draw(){
 const terms=norm(q.value.trim()).split(/\s+/);
 let data=items.filter(t=>(!ag.value||ag.value===t.agency)&&(!act.value||act.value===t.activity));
 if(profile)data=data.filter(t=>profile.kind==="firm"?company(t,profile.key).length:agency(t)===profile.key);
 const match=s=>terms.every(k=>norm(s).includes(k));
 if(mode==="firms")data=data.filter(t=>t.lines.some(r=>match(r.supplier)));
 else if(mode==="agencies")data=data.filter(t=>match(t.agency));
 else data=data.filter(t=>match([t.ref,t.number,t.name,t.agency,t.branch,t.activity,...t.lines.map(r=>r.supplier)].join(" ")));
 visible=data;
 let wins=data.flatMap(win);
 const ff=companies(data).filter(f=>mode!=="firms"||match(f.name));
 if(mode==="firms"){const keys=new Set(ff.map(x=>x.key));wins=wins.filter(r=>keys.has(r.entity))}
 const grouped=new Map();
 data.forEach(t=>{let k=agency(t);if(!grouped.has(k))grouped.set(k,[]);grouped.get(k).push(t)});
 const agencies=[...grouped].sort((a,b)=>totals(b[1].flatMap(win))-totals(a[1].flatMap(win)));
 const included=new Set(wins);
 const firm=profile?.kind==="firm"?ff.find(f=>f.key===profile.key):null;
 const ratio=f=>f.settled?(100*f.wins/f.settled).toFixed(1)+"%":"—";
 $(".awstats").innerHTML=firm?metric("المشاركات",firm.n)+metric("مرات الفوز",firm.wins)+metric("نسبة الفوز",ratio(firm))+metric("إجمالي الترسية · ر.س",value(firm.w)):
 metric("منافسات بترسية",data.filter(t=>win(t).some(r=>included.has(r))).length)+metric("منشآت",ff.length)+metric("جهات",grouped.size)+metric("إجمالي الترسية · ر.س",value(wins));
 root.querySelectorAll("[data-tabid]").forEach(b=>b.setAttribute("aria-pressed",String(mode===b.dataset.tabid)));
 q.placeholder=mode==="firms"?"بحث باسم المنشأة":mode==="agencies"?"بحث باسم الجهة":"المنافسة، المنشأة، الجهة أو المرجع";
 $(".awprofile").innerHTML=profile?`<div class="awline"><h3>${e(profile.label)}</h3><button data-back>العودة للقائمة ←</button></div>`:"";
 if(profile && data.length){
   const byFirm=profile.kind==="firm";
   const links=new Map();
   for(const t of data){
     const other=byFirm?uniq(t.lines.map(x=>x.entity)).filter(x=>x!==profile.key):uniq(win(t).map(x=>x.entity));
     for(const key of other){
       const l=links.get(key)||{key,label:company(t,key)[0].supplier,n:0,w:[]};
       l.n++;l.w.push(...win(t).filter(r=>r.entity===key));links.set(key,l);
     }
   }
   const ranking=[...links.values()].sort((a,b)=>byFirm?b.n-a.n:totals(b.w)-totals(a.w)).slice(0,6);
   if(ranking.length)$(".awprofile").insertAdjacentHTML("beforeend",`<h3>${byFirm?"أكثر المنشآت التي نافسته":"أبرز الفائزين لدى الجهة"}</h3>`+table(["المنشأة",byFirm?"منافسات مشتركة":"منافسات فازت بها","قيمة الترسيات في العينة"],ranking.map(x=>[link("firm",x.key,x.label),x.n,x.w.length?value(x.w):"—"])));
 }


 const n=page*30;
 let html="",length=0;
 if(mode==="firms"){
   length=ff.length;html=table(["اسم المنشأة","مشاركات","جهات","مطابقة فنية","فوز","نسبة الفوز","قيمة الترسيات"],ff.slice(0,n).map(f=>[link("firm",f.key,f.name),f.n,f.ag.size,f.ok,f.wins,ratio(f),value(f.w)]));
 }else if(mode==="agencies"){
   length=agencies.length;html=table(["الجهة","منافسات","متقدمون","فائزون","قيمة الترسيات"],agencies.slice(0,n).map(([k,ts])=>[link("agency",k,ts[0].agency),ts.length,uniq(ts.flatMap(bids).map(x=>x.entity)).length,uniq(ts.flatMap(win).map(x=>x.entity)).length,value(ts.flatMap(win))]));
 }else{length=data.length;html=data.slice(0,n).map(notice).join("")}
 $(".awrows").innerHTML=(length?html:'<p class="awblank">لا توجد نتائج مطابقة في السجل الحالي.</p>')+(length>n?' <button data-more>عرض المزيد</button>':"");
}
function download(){
 const lines=[["المرجع","المنافسة","الجهة","النشاط","المجموعة","نوع السجل","اسم المورد","العرض بالريال","الفحص الفني","قيمة الترسية بالريال","نوع الترسية","تكرار محتمل","تاريخ الرصد","المصدر"]];
 const asPrice=n=>n==null?"":(n/100).toFixed(2);
 visible.forEach(t=>t.lines.forEach(r=>{
 if(profile?.kind==="firm"&&r.entity!==profile.key)return;
 if(mode==="firms"&&!norm(q.value.trim()).split(/\s+/).every(k=>norm(r.supplier).includes(k)))return;
 lines.push([t.ref,t.name,t.agency,t.activity,r.lot,r.role==="winner"?"ترسية":"عرض",r.supplier,asPrice(r.offer),r.technical,asPrice(r.amount),r.award_kind,r.repeat?"نعم":"",t.first,t.url]);
 }));
 const cell=x=>{let v=String(x??"");return '"'+(/^\s*[=+@-]/.test(v)?"'":"")+v.replace(/"/g,'""')+'"'};
 const url=URL.createObjectURL(new Blob(["\ufeff"+lines.map(r=>r.map(cell).join(",")).join("\r\n")],{type:"text/csv;charset=utf-8"}));
 const a=document.createElement("a");a.href=url;a.download="Rased-Awards.csv";a.click();setTimeout(()=>URL.revokeObjectURL(url),5000);
}
const update=()=>{page=1;draw()};
q.oninput=ag.onchange=act.onchange=update;
let pick=0;
async function choose(){
 const mine=++pick,want=yr.value,need=(want==="all"?["",...older.map(x=>x[0])]:[want]).filter(y=>!loaded.has(y));
 const note=$(".awload");
 note.textContent=need.length?"جارٍ تحميل الترسيات…":"";
 try{
   await Promise.all(need.map(async y=>loaded.set(y,(await load(y)).items)));
 }catch(_){
   if(mine!==pick||!note.isConnected)return;
   yr.value=shown;note.textContent="تعذر تحميل ترسيات هذه السنة. اختر السنة مرة أخرى.";
   return;
 }
 if(mine!==pick||!note.isConnected)return;
 note.textContent="";shown=want;
 items=want==="all"?["",...older.map(x=>x[0])].flatMap(y=>loaded.get(y)):loaded.get(want);
 for(const [box,key,label] of [[ag,"agency","جميع الجهات"],[act,"activity","جميع الأنشطة"]]){
   const old=box.value;
   box.innerHTML=`<option value="">${label}</option>${options(items.map(t=>t[key]))}`;
   box.value=old;if(box.selectedIndex<0)box.value="";
 }
 update();
}
let shown="";
if(yr)yr.onchange=choose;
root.querySelector(".aw").onclick=ev=>{
 const b=ev.target.closest("button");if(!b)return;
 if(b.classList.contains("awexport"))return download();
 if(b.hasAttribute("data-more")){page++;draw();return}
 if(b.dataset.tabid){profile=null;mode=b.dataset.tabid;q.value=""}
 if(b.hasAttribute("data-reset")){q.value=ag.value=act.value="";profile=null}
 if(b.hasAttribute("data-back")){mode=profile.kind==="firm"?"firms":"agencies";profile=null;q.value=""}
 if(b.dataset.kind){if(profile?.kind==="agency")ag.value=profile.label;profile={kind:b.dataset.kind,key:b.dataset.key,label:b.textContent};mode="notices";q.value="";root.scrollIntoView({block:"start"})}
 update();
};
draw();
};


