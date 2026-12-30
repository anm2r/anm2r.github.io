(()=>{
"use strict";
let key=null,timer,sequence=0;
window.privateAwards=async function open(root){
 const request=++sequence;
 const here=()=>request===sequence && root.dataset.screen==="awards";
 const forget=()=>{
   clearTimeout(timer);key=null;
   if(here())open(root);
 };
 if(!key){
   root.innerHTML='<section class="card" style="max-width:470px;margin:32px auto;padding:24px"><h1>الترسيات والمنافسون</h1><p>سجل خاص مشفّر. اختر ملف مفتاح القراءة من جهازك أو الصق المفتاح لفتح السجل لمدة ١٥ دقيقة.</p><form><label>ملف مفتاح القراءة<input style="width:100%;margin:10px 0" type="file" accept=".txt,text/plain"></label><label>مفتاح القراءة<input type="password" dir="ltr" style="width:100%;margin:10px 0" autocomplete="off" maxlength="64"></label><p role="alert"></p><button class="btn" type="submit">فتح السجل</button></form></section>';
   const form=root.querySelector("form"),[file,input]=form.querySelectorAll("input");
   form.onsubmit=async e=>{
     e.preventDefault();
     try{
       if(file.files[0]?.size>256)throw Error();
       const raw=(input.value||await file.files[0].text()).trim();
       if(!/^[0-9a-f]{64}$/i.test(raw))throw Error();
       const next=await crypto.subtle.importKey("raw",Uint8Array.from(raw.match(/../g),s=>parseInt(s,16)),"AES-GCM",false,["decrypt"]);
       if(!here())return;
       key=next;
       clearTimeout(timer);timer=setTimeout(()=>{key=null;if(root.dataset.screen==="awards")open(root)},900000);
       open(root);
     }catch{form.querySelector("[role=alert]").textContent="اختر ملف المفتاح الصحيح أو الصق محتواه."}
   };
   return;
 }
 root.innerHTML='<div class="loading">جارٍ فتح السجل الخاص…</div>';
 try{
   const response=await fetch("/api/awards.bin",{cache:"no-store"});
   if(!response.ok)throw Error();
   const data=new Uint8Array(await response.arrayBuffer());
   const plain=await crypto.subtle.decrypt({name:"AES-GCM",iv:data.slice(0,12),additionalData:new TextEncoder().encode("reader")},key,data.slice(12));
   if(!here())return;
   window.awardBook(root,JSON.parse(new TextDecoder().decode(plain)));
   const lock=document.createElement("button");
   lock.textContent="قفل السجل";lock.className="btn ghost";lock.onclick=e=>{e.stopPropagation();forget()};
   root.querySelector(".awhead").append(lock);
 }catch{
   if(!here())return;
   forget();
   root.querySelector("[role=alert]").textContent="تعذّر فتح السجل. تحقق من المفتاح واتصال الإنترنت.";
 }
};
})();

