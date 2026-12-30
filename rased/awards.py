"""Public Etimad award notices. Monetary amounts are integer halalas."""
import asyncio
import json
import logging
import re
import sqlite3
import unicodedata
from decimal import Decimal
from urllib.parse import urlencode

from bs4 import BeautifulSoup
from . import timeutil
from .etimad import BASE, LIST_API, EtimadSource, details_url, parse_list, normalize_item

log = logging.getLogger(__name__)
RESULTS = "/Tender/GetAwardingResultsForVisitorViewComponenet?"
GROUPS = "/Tender/GetAwardingTenderGroupsForVisitorViewComponent?"
SCHEMA = """
CREATE TABLE IF NOT EXISTS award_watch(
 ref TEXT PRIMARY KEY, meta TEXT NOT NULL, checked TEXT, state TEXT NOT NULL,
 tries INTEGER DEFAULT 0, due TEXT, revision INTEGER DEFAULT 0, first_seen TEXT);
CREATE INDEX IF NOT EXISTS due_award ON award_watch(due);
CREATE TABLE IF NOT EXISTS award_history(
 ref TEXT, revision INTEGER, observed TEXT, snapshot TEXT NOT NULL,
 PRIMARY KEY(ref,revision));
CREATE TABLE IF NOT EXISTS award_lines(
 ref TEXT, lot TEXT, role TEXT, ordinal INTEGER, supplier TEXT, entity TEXT,
 offer INTEGER, technical TEXT, amount INTEGER, award_kind TEXT,
 PRIMARY KEY(ref,lot,role,ordinal));
CREATE INDEX IF NOT EXISTS by_company ON award_lines(entity,ref);
"""
def clean(s):
    return " ".join(unicodedata.normalize("NFC",str(s or "")).replace("\u200f","").replace("\u200e","").split())

def money(value):
    s = clean(value).translate(str.maketrans("٠١٢٣٤٥٦٧٨٩٫٬","0123456789.,"))
    s = re.sub(r"\s*(ريال سعودي|ريال|ر\.س|SAR|⃁)\s*$","",s)
    if not s or s in {"-","—","غير متاح","غير معلن","لم يفتح","لا يوجد","غير محدد"}:
        return None
    if not re.fullmatch(r"(?:\d+|\d{1,3}(?:,\d{3})+)(?:\.\d+)?",s):
        if not re.search(r"\d",s):
            return None
        raise ValueError("Unrecognized amount")
    n = Decimal(s.replace(",",""))*100
    if n != n.to_integral_value() or n>2**53-1:
        raise ValueError("Invalid precision")
    return int(n)

def parse_result(html, lot=""):
    doc=BeautifulSoup(html,"html.parser")
    lines=[]
    for table in doc.select("table"):
        cols=[clean(c.get_text(" ",strip=True)) for c in table.select("thead th")]
        if not cols or not any("المورد" in c for c in cols):
            continue
        def col(term):
            return next((i for i,h in enumerate(cols) if term in h),None)
        supplier,price,amount,tech=map(col,["المورد","العرض المالي","قيمة الترسية","الفنية"])
        winner=amount is not None
        if not winner and tech is None:
            raise ValueError("Unrecognized supplier table")
        label=table.find_previous(["h4","h3"])
        title=clean(label.get_text(" ",strip=True)) if label else ""
        if winner and "المرسى" not in title and "الترسية" not in title:
            raise ValueError("Unverified award table")
        kind=title.split("(",1)[-1].strip(" )") if winner and "(" in title else ("ترسية معلنة" if winner else "")
        for tr in table.select("tbody tr"):
            cells=[clean(c.get_text(" ",strip=True)) for c in tr.select("td")]
            if not cells or (len(cells)==1 and "لا يوجد" in cells[0]):
                continue
            if len(cells)!=len(cols) or not cells[supplier]:
                raise ValueError("Incomplete row")
            name=cells[supplier]
            lines.append(dict(lot=lot,role="winner" if winner else "bid",supplier=name,
                              entity=clean(name).casefold(),offer=money(cells[price]) if price is not None else None,
                              technical=cells[tech] if tech is not None else "",amount=money(cells[amount]) if winner else None,
                              award_kind=kind))
    if not lines:
        raise ValueError("No confirmed public result")
    return lines

def enqueue(con,meta,at):
    ref=meta.get("ref")
    if not ref or not meta.get("id_str"):
        return
    reduced={k:meta.get(k) for k in ("ref","id_str","name","agency","branch","activity","ttype","deadline","published_at","contract_duration","agency_code","number")}
    row=con.execute("SELECT meta FROM award_watch WHERE ref=?",(ref,)).fetchone()
    if row:
        old=json.loads(row[0])
        old.update({k:v for k,v in reduced.items() if v})
        con.execute("UPDATE award_watch SET meta=? WHERE ref=?",(json.dumps(old,ensure_ascii=False),ref))
    else:
        con.execute("INSERT INTO award_watch(ref,meta,state,due) VALUES(?,?,'queued',?)",
                    (ref,json.dumps(reduced,ensure_ascii=False),at))

def from_list(item):
    return dict(normalize_item(item),agency_code=item.get("agencyCode"),number=item.get("tenderNumber"))

def seed(con,at):
    con.executescript(SCHEMA)
    for r in con.execute("""SELECT t.ref,id_str,name,agency,branch,activity,ttype,deadline,published_at,
         contract_duration FROM tenders t LEFT JOIN award_watch w ON w.ref=t.ref
         WHERE w.ref IS NULL AND t.deadline IS NOT NULL AND t.deadline<=? AND t.id_str IS NOT NULL
         ORDER BY deadline""",(at,)).fetchall():
        enqueue(con,dict(r),at)

def save(con,ref,lines,now):
    from datetime import timedelta
    if not lines:
        raise ValueError("Missing result")
    won=any(r["role"]=="winner" for r in lines)
    at=timeutil.iso(now)
    snapshot=json.dumps(sorted(lines,key=lambda x:json.dumps(x,sort_keys=True)),ensure_ascii=False,sort_keys=True)
    con.execute("SAVEPOINT award_write")
    try:
        row=con.execute("SELECT revision,meta FROM award_watch WHERE ref=?",(ref,)).fetchone()
        revision=row[0]
        prev=con.execute("SELECT snapshot FROM award_history WHERE ref=? AND revision=?",(ref,revision)).fetchone()
        if prev and not won and any(x["role"]=="winner" for x in json.loads(prev[0])):
            raise ValueError("Previously confirmed result absent")
        if prev and any(x["role"]=="bid" for x in json.loads(prev[0])) and not any(x["role"]=="bid" for x in lines):
            raise ValueError("Missing bidder table")
        if not prev or prev[0]!=snapshot:
            revision+=1
            con.execute("INSERT INTO award_history VALUES(?,?,?,?)",(ref,revision,at,snapshot))
            con.execute("DELETE FROM award_lines WHERE ref=?",(ref,))
            con.executemany("""INSERT INTO award_lines VALUES(:ref,:lot,:role,:idx,:supplier,:entity,
                  :offer,:technical,:amount,:award_kind)""",[dict(x,ref=ref,idx=i) for i,x in enumerate(lines)])
        con.execute("""UPDATE award_watch SET state=?,revision=?,checked=?,tries=0,due=?,
                       first_seen=COALESCE(first_seen,?) WHERE ref=?""",
                    ("awarded" if won else "offers",revision,at,timeutil.iso(now+timedelta(days=14 if won else 2)),at,ref))
        con.execute("RELEASE award_write")
    except Exception:
        con.execute("ROLLBACK TO award_write")
        con.execute("RELEASE award_write")
        raise

def flag_repetitions(lines):
    seen=set()
    for r in lines:
        if r["role"]!="winner":
            continue
        key=(r["entity"],r["offer"],r["amount"])
        if key in seen:
            r["repeat"]=True
        seen.add(key)
    return lines


def export(con):
    records=[]
    rows=con.execute("""SELECT w.*,h.snapshot,h.observed FROM award_watch w JOIN award_history h
         ON w.ref=h.ref AND w.revision=h.revision ORDER BY w.first_seen DESC,w.ref DESC""")
    for row in rows:
        meta=json.loads(row["meta"])
        meta["url"]=details_url(meta.pop("id_str"))
        records.append(dict(meta,first=row["first_seen"],checked=row["checked"],observed=row["observed"],
                            state=row["state"],revision=row["revision"],lines=flag_repetitions(json.loads(row["snapshot"]))))
    return dict(items=records,queue=dict(con.execute("SELECT state,count(*) FROM award_watch GROUP BY state")))


from datetime import timedelta
from .db import kv_get, kv_set

async def get_notice(src, meta):
    from .etimad import parse_basic_info
    sid=meta["id_str"]
    detail=await src.get(details_url(sid)[len(BASE):])
    doc=BeautifulSoup(detail,"html.parser")
    if not doc.select_one("#awardingStepTab"):
        if not doc.select_one(".etd-item-title"):
            raise ValueError("Unavailable visitor page")
        return None
    if meta["ref"] not in doc.get_text(" ",strip=True):
        raise ValueError("Reference mismatch")
    try:
        duration=parse_basic_info(detail).contract_duration
        if duration:
            meta["contract_duration"]=duration
    except Exception:
        pass
    flag=re.search(r"awardingStepTab['\"]\)\.click\(function\s*\(\)\s*\{\s*if\s*\(\s*'(True|False)'\s*==\s*'True'",detail)
    if not flag and "GetAwardingTenderGroupsForVisitorViewComponent" in detail:
        raise ValueError("Unknown lot layout")
    parts=[("",None)]
    if flag and flag[1]=="True":
        groups=BeautifulSoup(await src.get(GROUPS+urlencode({"tenderIdStr":sid})),"html.parser")
        parts=[]
        seen=set()
        for a in groups.select(".awardingGroupForVisitor[data-id]"):
            key=a["data-id"]
            if key and key not in seen:
                parts.append((clean(a.get_text(" ",strip=True))+" #"+key,key))
                seen.add(key)
        if not parts:
            raise ValueError("Missing award groups")
    all_lines=[]
    for label,group in parts:
        params={"tenderIdStr":sid}
        if group:
            params["groupId"]=group
        all_lines.extend(parse_result(await src.get(RESULTS+urlencode(params)),label))
    return all_lines

async def sync(con,src,limit=6):
    now=timeutil.now()
    at=timeutil.iso(now)
    seed(con,at)
    counts={"updated":0,"waiting":0,"failed":0}
    page=kv_get(con,"award-page") or 1
    area=kv_get(con,"award-area-next") or False
    params=dict(TenderCategory=6,PublishDateId=1,IsSearch="true",PageSize=24,PageNumber=page,
                Sort="SubmitionDate",SortDirection="DESC")
    if area:
        params["TenderAreasIdString"]="2"
    listed=[]
    try:
        items,_=parse_list(await src.get(LIST_API+"?"+urlencode(params)))
        for it in items:
            if it.get("isUGRP"):
                continue
            meta=from_list(it)
            if not meta["ref"] or not meta["id_str"]:
                continue
            enqueue(con,meta,at)
            listed.append(meta["ref"])
        kv_set(con,"award-area-next",not area)
        if area:
            kv_set(con,"award-page",page+1 if page<20 and len(items)==24 else 1)
    except Exception as exc:
        log.warning("Award list unavailable: %s",type(exc).__name__)
        if "429" in str(exc):
            return dict(counts,limited=True)
    due=con.execute("""SELECT w.ref,w.meta,w.tries,w.revision FROM award_watch w
      LEFT JOIN feedback f ON f.ref=w.ref LEFT JOIN tenders t ON t.ref=w.ref
      WHERE w.due<=? ORDER BY CASE WHEN f.decision='applying' THEN 0 WHEN w.revision>0 THEN 1
      WHEN t.regions LIKE '%مكة%' AND (t.activity LIKE '%مقاولات%' OR t.activity LIKE '%صيانة%') THEN 2
      ELSE 3 END,w.due, t.deadline, w.ref""",(at,)).fetchall()
    fresh=[r for r in due if r[0] in listed]
    candidates={r[0]:r for r in fresh[:max(1,limit//2)]+due}
    for ref,payload,tries,rev in list(candidates.values())[:limit]:
        meta=json.loads(payload)
        status="waiting"
        stop=False
        try:
            lines=await get_notice(src,meta)
            if lines:
                enqueue(con,meta,at)
                save(con,ref,lines,timeutil.now())
                counts["updated"]+=1
                continue
        except (ValueError, RuntimeError, TimeoutError, OSError) as exc:
            status="failed"
            stop="429" in str(exc) or "403" in str(exc)
            log.warning("Award pending %s (%s)",ref,type(exc).__name__)
        counts[status]+=1
        con.execute("""UPDATE award_watch SET state=CASE WHEN revision>0 THEN state ELSE ? END,
                    tries=tries+1,due=?,checked=? WHERE ref=?""",
                    (status,timeutil.iso(now+timedelta(hours=min(168,12*2**min(tries,4)))),at,ref))
        if stop:
            break
    return counts

async def scheduled(con,limit=6,budget=165):
    async with EtimadSource(force_browser=True,delay=6.5) as src:
        return await asyncio.wait_for(sync(con,src,limit),timeout=budget)


