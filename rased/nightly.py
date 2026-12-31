"""Independent overnight Etimad archive. Never opens the daily database."""
import asyncio
import time
import gzip
import json
import os
from pathlib import Path
import sys
from datetime import timedelta
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from . import awards, db, history_scan, timeutil, vault

FILE=Path("history.bin")
DATABASE=Path("night.db")
COLLECTED=Path("awards.json.gz")     # ما جُمع من الجهاز (scripts/publish_history.py): إعلانات عامة فقط، بلا مفتاح
PURPOSE=b"night-history-v1"

def budget(now):
    if 8<=now.hour<21:
        return 0
    stop=timeutil.at(now.date()+timedelta(days=int(now.hour>=21)),"07:45")
    return max(0,min(4800,int((stop-now).total_seconds())))

def cipher():
    return AESGCM(vault.derive(os.environ["RASED_DB_KEY"].strip().encode(),PURPOSE))

def load():
    data=FILE.read_bytes()
    raw=gzip.decompress(cipher().decrypt(data[:12],data[12:],PURPOSE))
    DATABASE.write_bytes(raw)
    return db.connect(DATABASE)

def store():
    nonce=os.urandom(12)
    raw=gzip.compress(DATABASE.read_bytes(),compresslevel=5)
    FILE.write_bytes(nonce+cipher().encrypt(nonce,raw,PURPOSE))

def merge(feed,records):
    by_ref={x["ref"]:x for x in feed["items"]}
    for row in records:
        prev=by_ref.get(row["ref"])
        if prev:
            if prev["state"]=="awarded" and row["state"]!="awarded":
                continue
            if prev["state"]==row["state"] and prev["checked"]>=row["checked"]:
                continue
            row["first"]=min(row["first"],prev["first"])
            row["contract_duration"]=row.get("contract_duration") or prev.get("contract_duration")
        by_ref[row["ref"]]=row
    return {"items":sorted(by_ref.values(),key=lambda r:r["first"],reverse=True)}

def include(con):
    """يضيف ما جُمع من الجهاز إن وُجد، دون استبدال ما في الأرشيف."""
    if COLLECTED.exists():
        vault.restore(con,json.loads(gzip.decompress(COLLECTED.read_bytes())))

def split(items,enough=50):
    """الملف الأساسي: أحدث سنة فيها عدد كافٍ وما بعدها. كل سنة أقدم في ملف مستقل يُحمَّل عند طلبه."""
    groups={}
    for row in sorted(items,key=lambda r:(str(r.get("deadline") or ""),r["ref"]),reverse=True):
        year=str(row.get("deadline") or "")[:4]
        groups.setdefault(year if year.isdigit() and len(year)==4 else "0000",[]).append(row)
    years=sorted(groups,reverse=True)
    base,main=[],None
    for year in years:
        main=year
        base+=groups[year]
        if len(base)>=enough:
            break
    older={y:groups[y] for y in years if main and y<main}
    return dict(items=base,year=main,count=len(base),years=[[y,len(rows)] for y,rows in older.items()]),older

def write(path,data):
    temp=path.with_suffix(".tmp")
    temp.write_text(json.dumps(data,ensure_ascii=False,separators=(",",":")),encoding="utf8")
    temp.replace(path)

async def retry(con,src):
    rows=con.execute("select ref,meta from award_watch where state='waiting' and tries<4 order by tries,ref limit 3").fetchall()
    for ref,meta in rows:
        try:
            lines=await awards.get_notice(src,json.loads(meta))
            if lines:
                awards.save(con,ref,lines,timeutil.now())
                continue
        except ValueError:
            pass
        con.execute("update award_watch set tries=tries+1 where ref=?",(ref,))

async def collect(con,limit):
    async with awards.EtimadSource(force_browser=True,delay=7) as src:
        src.retry_400=False
        await retry(con,src)
        await history_scan.batch(con,src,limit=limit)

def run():
    seconds=budget(timeutil.now())
    if seconds<50:
        print("Outside overnight window")
        return
    con=db.connect(DATABASE)
    started=time.monotonic()
    try:
        limit=2 if os.getenv("GITHUB_EVENT_NAME")=="push" else 280
        try:
            asyncio.run(asyncio.wait_for(collect(con,limit),timeout=min(seconds,160 if limit==2 else seconds)))
        except asyncio.TimeoutError:
            print("Reached time limit")
        except (RuntimeError,OSError,ValueError) as exc:
            print("::warning::Paused after source error",type(exc).__name__)
        state=db.kv_get(con,"history_makkah_v2",{})
        print("Elapsed seconds",round(time.monotonic()-started),"Archive totals",dict(con.execute("select state,count(*) from award_watch group by state")),
              "next pages",state.get("pages"),"source counts",state.get("totals"))
    finally:
        con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        con.close()

if __name__=="__main__":
    mode=sys.argv[1]
    if mode=="run":
        run()
    elif mode=="restore":
        con=load() if FILE.exists() else db.connect(DATABASE)
        include(con)
        con.close()
    elif mode=="store":
        store()
    elif mode=="merge":
        con=load() if FILE.exists() else db.connect(DATABASE)
        include(con)
        path=Path("site/api/awards.json")
        result=merge(json.loads(path.read_text("utf8")),awards.export(con)["items"])
        con.close()
        base,older=split(result["items"])
        for year,rows in older.items():
            write(path.with_name(f"awards-{year}.json"),{"items":rows})
        write(path,base)                    # أخيرًا: لا يشير الملف الأساسي إلى سنة لم تُكتب
        print("Published records",len(result["items"]),"by year",[[base["year"],base["count"]]]+base["years"])
    else:
        raise ValueError("Unknown action")
