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
    key="history_makkah_v1"
    state=kv_get(con,key) or dict(end=timeutil.now().date().isoformat(),i=0,pages=[1]*5,pending=[[] for _ in range(5)])
    spans=windows(date.fromisoformat(state["end"]))
    count=0
    for _ in range(limit):
        i=state["i"]
        state["i"]=(i+1)%5
        queue=state["pending"][i]
        page=state["pages"][i]
        if not queue and page:
            start,end=spans[i]
            params=dict(TenderCategory=6,PublishDateId=1,IsSearch="true",PageSize=48,PageNumber=page,
                  TenderAreasIdString="2",Sort="SubmitionDate",SortDirection="DESC",
                  FromLastOfferPresentationDateString=start.strftime("%d/%m/%Y"),
                  ToLastOfferPresentationDateString=end.strftime("%d/%m/%Y"))
            items,total=a.parse_list(await src.get(a.LIST_API+"?"+a.urlencode(params)))
            if not items and (total is None or total>(page-1)*48):
                raise ValueError("Unconfirmed empty page")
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
            state["pages"][i]=page+1 if (page*48<total if total is not None else len(items)==48) else 0
            kv_set(con,key,state)
        if queue:
            meta=queue[0]
            at=timeutil.iso(timeutil.now())
            a.enqueue(con,meta,at)
            try:
                lines=await a.get_notice(src,meta)
                if lines:
                    a.enqueue(con,meta,at)
                    a.save(con,meta["ref"],lines,timeutil.now())
                    count+=1
            except ValueError:
                pass  # enqueued for retry by regular sync
            queue.pop(0)
        kv_set(con,key,state)
    return count

async def run(con,limit=5,budget=240):
    async with a.EtimadSource(force_browser=True,delay=7) as src:
        return await asyncio.wait_for(batch(con,src,limit),timeout=budget)
