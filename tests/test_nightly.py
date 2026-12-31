import asyncio,json
from .conftest import T
from rased import db,nightly,history_scan

def test_hours_and_dedup():
    assert nightly.budget(T(2026,12,30,10))==0
    assert nightly.budget(T(2026,12,30,19))==0
    assert nightly.budget(T(2026,12,30,7,40))==300
    assert nightly.budget(T(2026,12,30,23))==4800
    t=dict(ref="12",state="awarded",checked="2",first="1")
    assert nightly.merge({"items":[t]},[dict(t,checked="1"),dict(t,state="offers",checked="3")])=={"items":[t]}

def test_archive_isolation(tmp_path,monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("RASED_DB_KEY","z"*32)
    con=db.connect(nightly.DATABASE)
    db.kv_set(con,"progress",7)
    con.close()
    nightly.store()
    assert b"SQLite format" not in nightly.FILE.read_bytes()
    con=nightly.load()
    assert db.kv_get(con,"progress")==7
    con.close()

def test_next_page_after_24(con):
    class Source:
        async def get(self,url):
            assert "PageSize=24" in url
            return json.dumps({"data":[{"isUGRP":True}]*24,"totalCount":35})
    asyncio.run(history_scan.batch(con,Source(),limit=1))
    assert db.kv_get(con,"history_makkah_v2")["pages"][0]==2


def test_dense_week_split_without_skipping(con):
    class Source:
        async def get(self,url):
            return json.dumps({"data":[{"isUGRP":True}]*24,"totalCount":230})
    asyncio.run(history_scan.batch(con,Source(),limit=1))
    state=db.kv_get(con,"history_makkah_v2")
    assert state["widths"][0]==3 and state["pages"][0]==1
    assert state["through"][0]==state["end"]


def test_bad_page_does_not_stop_the_archive(con):
    """يوم واحد معطوب في خادم اعتماد: يُعزل ويُسجَّل وحده، وتُقرأ بقية أيام الأسبوع وما قبله."""
    from datetime import datetime
    from urllib.parse import parse_qs
    from rased.etimad import EtimadError
    con.execute("delete from kv where key='history_makkah_v2'")
    db.kv_set(con,"history_makkah_v2",dict(end="2026-12-31",i=0,pages=[1,0,0,0,0],pending=[[] for _ in range(5)]))
    bad,read=datetime(2026,12,28),set()
    class Source:
        async def get(self,url):
            q=parse_qs(url.split("?",1)[1])
            lo,hi=(datetime.strptime(q[k][0],"%d/%m/%Y") for k in ("FromLastOfferPresentationDateString","ToLastOfferPresentationDateString"))
            page=int(q["PageNumber"][0])
            if lo<=bad<=hi and (lo==hi or page==2):
                raise EtimadError("HTTP 400")
            total=30 if lo<=bad<=hi else 5
            if page*24>=total:
                read.update(hi.date()-__import__("datetime").timedelta(days=d) for d in range((hi-lo).days+1))
            return json.dumps({"data":[{"isUGRP":True}]*min(24,total-(page-1)*24),"totalCount":total})
    asyncio.run(history_scan.batch(con,Source(),limit=60))
    state=db.kv_get(con,"history_makkah_v2")
    assert state["skipped"]==["2026-12-28/2026-12-28/1"]
    days={d.isoformat() for d in read}
    assert {"2026-12-31","2026-12-30","2026-12-29","2026-12-27","2026-12-26"}<=days and "2026-12-28" not in days
    assert state["through"][0]<"2026-12-20"


def test_incomplete_page_is_retried_then_isolated(con):
    class Source:
        async def get(self,url):
            return json.dumps({"data":[],"totalCount":50})
    asyncio.run(history_scan.batch(con,Source(),limit=45))         # 3 محاولات × (7←3←1 أيام) × 5 سنوات
    state=db.kv_get(con,"history_makkah_v2")
    assert len(state["skipped"])==5 and state["page_fails"]=={}


def _listing(n):
    rows=[{"tenderId":i,"referenceNumber":f"2612390000{i:02d}","tenderIdString":f"ID{i}","tenderName":"صيانة مبنى",
           "tenderActivityName":"مقاولات عامة","lastOfferPresentationDate":None} for i in range(n)]
    return rows


def _source(monkeypatch,failing,message):
    from rased import awards
    from rased.etimad import EtimadError
    seen=[]
    class Source:
        async def get(self,url):
            from urllib.parse import parse_qs
            day=parse_qs(url.split("?",1)[1])["ToLastOfferPresentationDateString"][0]
            d,m,y=day.split("/")
            return json.dumps({"data":[dict(r,lastOfferPresentationDate=f"{y}-{m}-{d}T10:00:00",
                                            referenceNumber=r["referenceNumber"]+y) for r in _listing(4)],"totalCount":4})
    async def notice(src,meta):
        seen.append(meta["ref"])
        if len(seen) in failing:
            raise EtimadError(message)
        return [dict(lot="",role="winner",supplier="أ",entity="أ",offer=1,technical="",amount=1,award_kind="")]
    monkeypatch.setattr(awards,"get_notice",notice)
    return Source(),seen


def test_one_unavailable_tender_does_not_stop_the_round(con,monkeypatch):
    src,seen=_source(monkeypatch,{2},"HTTP 400")
    assert asyncio.run(history_scan.batch(con,src,limit=6))==5
    assert len(seen)==6


def test_rate_limit_or_repeated_failures_stop_the_round(con,monkeypatch):
    import pytest
    for failing,message,calls in (({1},"HTTP 429",1),({1,2,3},"HTTP 400",3)):
        con.execute("delete from kv"); con.execute("delete from award_watch"); con.execute("delete from award_history"); con.execute("delete from award_lines")
        src,seen=_source(monkeypatch,failing,message)
        with pytest.raises(RuntimeError):
            asyncio.run(history_scan.batch(con,src,limit=10))
        assert len(seen)==calls


def test_archive_retries_http_400_only_once(monkeypatch):
    import pytest
    from rased import etimad
    async def no_wait(_):
        pass
    monkeypatch.setattr(etimad.asyncio,"sleep",no_wait)
    for retry,expected in ((True,4),(False,2)):
        src=etimad.EtimadSource(force_browser=True)
        src.retry_400=retry
        calls=[]
        async def fail(path):
            calls.append(path)
            raise etimad.EtimadError("HTTP 400")
        src._browser_get=fail
        with pytest.raises(etimad.EtimadError):
            asyncio.run(src._get("/x"))
        assert len(calls)==expected


def _award(ref,deadline,first="2026-12-31T01:00:00+03:00"):
    return dict(ref=ref,deadline=deadline,first=first,checked=first,state="awarded",lines=[])


def test_split_by_year_keeps_every_record_once():
    items=[_award(f"a{i}","2026-05-01T10:00:00") for i in range(60)]+[_award("n1","2027-01-02T10:00:00")]
    items+=[_award("b1","2025-05-01T10:00:00"),_award("b2","2025-06-01T10:00:00"),_award("c","2022-05-01T10:00:00"),_award("d",None)]
    base,older=nightly.split(items)
    assert base["year"]=="2026" and base["count"]==61 and base["items"][0]["ref"]=="n1"   # بداية سنة جديدة لا تفرغ الصفحة
    assert base["years"]==[["2025",2],["2022",1],["0000",1]]
    assert [x["ref"] for x in older["2025"]]==["b2","b1"]
    assert sorted(x["ref"] for x in base["items"]+sum(older.values(),[]))==sorted(x["ref"] for x in items)
    assert nightly.split([])[0]["items"]==[]


def test_collected_awards_are_published_without_a_key(tmp_path,monkeypatch):
    """ما جُمع من الجهاز يصل إلى الصفحة مقسّمًا حسب السنة، ولا يستبدل ما في الأرشيف."""
    import runpy
    from pathlib import Path
    from rased import awards
    root=Path(nightly.__file__).resolve().parents[1]
    pack=runpy.run_path(str(root/"scripts"/"publish_history.py"))["pack"]
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("RASED_DB_KEY",raising=False)
    line=dict(lot="",role="winner",supplier="أ",entity="أ",offer=100,technical="",amount=100,award_kind="")
    src=db.connect(tmp_path/"history.db")
    for ref,day in (("1","2026-03-01"),("2","2024-03-01")):
        awards.enqueue(src,dict(ref=ref,id_str="ID"+ref,name="صيانة",deadline=day+"T10:00:00"),"2026-12-31T01:00:00+03:00")
        awards.save(src,ref,[line],T(2026,12,31,1))
    data,count=pack(tmp_path/"history.db")          # والقاعدة ما زالت مفتوحة للكتابة كما في الجمع الجاري
    assert count==2
    (tmp_path/"awards.json.gz").write_bytes(data)
    con=db.connect(tmp_path/"other.db")
    awards.enqueue(con,dict(ref="1",id_str="ID1",name="صيانة",deadline="2026-03-01T10:00:00"),"2026-12-31T02:00:00+03:00")
    awards.save(con,"1",[dict(line,amount=999)],T(2026,12,31,2))
    nightly.include(con)
    rows={x["ref"]:x for x in awards.export(con)["items"]}
    assert rows["1"]["lines"][0]["amount"]==999 and rows["2"]["lines"][0]["amount"]==100
    site=tmp_path/"site/api"; site.mkdir(parents=True)
    (site/"awards.json").write_text('{"items":[]}',encoding="utf8")
    monkeypatch.setattr("sys.argv",["nightly","merge"])
    runpy.run_module("rased.nightly",run_name="__main__")
    base=json.loads((site/"awards.json").read_text("utf8"))
    assert [x["ref"] for x in base["items"]]==["1","2"]
    con.close(); src.close()
