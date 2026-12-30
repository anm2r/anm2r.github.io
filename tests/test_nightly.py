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
