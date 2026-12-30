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
    """صفحة ناقصة دائمًا: لا توقف بقية السنوات، وتُسجَّل بعد 3 محاولات ثم يستمر الجمع قبلها."""
    class Source:
        async def get(self,url):
            return json.dumps({"data":[],"totalCount":50})
    asyncio.run(history_scan.batch(con,Source(),limit=15))
    state=db.kv_get(con,"history_makkah_v2")
    assert len(state["skipped"])==5 and state["page_fails"]=={}
    assert all(state["through"][i]<history_scan.windows(__import__("datetime").date.fromisoformat(state["end"]))[i][1].isoformat() for i in range(5))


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
