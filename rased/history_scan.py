"""Incremental five-year backfill, by offer deadline, Makkah first."""
import asyncio
from datetime import date, timedelta
from . import awards as a, timeutil
from .db import kv_get,kv_set

def windows(end):
    def prior(i):
        try:
            return end.replace(year=end.year-i)
        except ValueError:
            return date(end.year-i,2,28)
    return [(prior(i+1)+timedelta(days=1),prior(i)) for i in range(5)]

def wanted(x):
    label=" ".join(str(x.get(k) or "") for k in ("tenderName","tenderActivityName"))
    if any(k in label for k in ("مركبات","سيارات","قطع غيار","الوسائط البحرية","مستهلكات تشغيلية","للعربات")) and "مقاولات" not in label:
        return False
    return any(k in label for k in ("مقاول","إنشاء","انشاء","صيان","تشغيل","ترميم","تأهيل","تاهيل","تشييد","سفلت","أعمال بناء","اعمال بناء"))

async def batch(con,src,limit=5):
    key="history_makkah_v2"
    state=kv_get(con,key) or dict(end=timeutil.now().date().isoformat(),i=0,pages=[1]*5,pending=[[] for _ in range(5)])
    spans=windows(date.fromisoformat(state["end"]))
    state.setdefault("through",[span[1].isoformat() for span in spans])
    count=refused=0
    for _ in range(limit):
        i=state["i"]
        state["i"]=(i+1)%5
        queue=state["pending"][i]
        page=state["pages"][i]
        if not page and not queue:
            if not any(state["pages"]) and not any(state["pending"]):
                break
            kv_set(con,key,state)
            continue
        if not queue and page:
            end=date.fromisoformat(state["through"][i])
            widths=state.setdefault("widths",[7]*5)
            start=max(spans[i][0],end-timedelta(days=widths[i]-1))
            params=dict(TenderCategory=6,PublishDateId=1,IsSearch="true",PageSize=24,PageNumber=page,
                  TenderAreasIdString="2",Sort="SubmitionDate",SortDirection="DESC",
                  FromLastOfferPresentationDateString=start.strftime("%d/%m/%Y"),
                  ToLastOfferPresentationDateString=end.strftime("%d/%m/%Y"))
            try:
                items,total=a.parse_list(await src.get(a.LIST_API+"?"+a.urlencode(params)))
                if not items and (total is None or total>(page-1)*24):
                    raise ValueError("Unconfirmed empty page")
                if items and total and len(items)<24 and (page-1)*24+len(items)<total:
                    raise ValueError("Incomplete results page")
            except (ValueError,RuntimeError) as exc:
                if any(f"HTTP {c}" in str(exc) for c in (403,429,503)):
                    raise                       # رفض عام: تتوقف الجولة
                # صفحة يفشل فيها خادم اعتماد: تُقسَّم الفترة حتى يُعزل اليوم المعطوب، ثم يُسجَّل ويستمر الجمع
                spot=f"{start}/{end}/{page}"
                fails=state.setdefault("page_fails",{})
                fails[spot]=fails.get(spot,0)+1
                if "HTTP 400" in str(exc) or fails[spot]>=3:
                    del fails[spot]
                    if page>1:
                        state["totals"][i]-=state.get("window_total",[0]*5)[i]
                    state["pages"][i]=1
                    if start<end:
                        widths[i]=max(1,((end-start).days+1)//2)
                    else:
                        state.setdefault("skipped",[]).append(spot)
                        widths[i]=7
                        if start>spans[i][0]:
                            state["through"][i]=(start-timedelta(days=1)).isoformat()
                        else:
                            state["pages"][i]=0
                kv_set(con,key,state)
                if "HTTP 400" not in str(exc) and isinstance(exc,RuntimeError):
                    refused+=1
                    if refused>=3:
                        raise
                continue
            if page==1 and total and total>192 and start<end:
                widths[i]=max(1,widths[i]//2)
                kv_set(con,key,state)
                continue
            if page==1:
                state.setdefault("totals",[0]*5)[i]+=total or 0
                state.setdefault("window_total",[0]*5)[i]=total or 0
            for x in items:
                if x.get("isUGRP") or not wanted(x):
                    continue
                deadline=str(x.get("lastOfferPresentationDate") or "")[:10]
                if not start.isoformat()<=deadline<=end.isoformat():
                    continue
                meta=a.from_list(x)
                if meta["ref"] and meta["id_str"] and not con.execute("select 1 from award_watch where ref=? and revision>0",(meta["ref"],)).fetchone():
                    queue.append(meta)
            queue.sort(key=lambda m:0 if "مقاول" in str(m["activity"]) else 1)
            state["pages"][i]=page+1 if (page*24<total if total is not None else len(items)==24) else 0
            if not state["pages"][i] and start>spans[i][0]:
                widths[i]=7
                state["through"][i]=(start-timedelta(days=1)).isoformat()
                state["pages"][i]=1
            kv_set(con,key,state)
        if queue:
            meta=queue[0]
            at=timeutil.iso(timeutil.now())
            a.enqueue(con,meta,at)
            lines=None
            try:
                lines=await a.get_notice(src,meta)
                if lines:
                    a.enqueue(con,meta,at)
                    a.save(con,meta["ref"],lines,timeutil.now())
                    count+=1
                refused=0
            except ValueError:
                refused=0
            except (RuntimeError,OSError) as exc:
                con.execute("update award_watch set state='waiting',tries=tries+1 where ref=? and revision=0",(meta["ref"],))
                queue.pop(0)
                kv_set(con,key,state)
                # رفض عام (تحديد المعدل) أو تعذر متتابع يوقف الجولة؛ أما منافسة واحدة لا تُفتح فلا توقفها
                refused+=1
                if refused>=3 or any(f"HTTP {c}" in str(exc) for c in (403,429,503)):
                    raise
                continue
            if not lines:
                con.execute("update award_watch set state='waiting',tries=tries+1 where ref=? and revision=0",(meta["ref"],))
            queue.pop(0)
        kv_set(con,key,state)
    return count

async def run(con,limit=5,budget=240):
    async with a.EtimadSource(force_browser=True,delay=7) as src:
        return await asyncio.wait_for(batch(con,src,limit),timeout=budget)
