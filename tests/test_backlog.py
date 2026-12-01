"""زر «رصد الآن» يجب أن ينتهي سريعًا: الجولة تقرأ تفاصيل ما اكتشفته فقط، والمتأخر يُستكمل في الخلفية."""
import asyncio

from rased import settings as settings_mod
from rased.db import kv_get, kv_set
from rased.rounds import backlog_count, enrich_backlog, run_round

from .conftest import T, Clock, FakeSource, item


class SweepSource(FakeSource):
    def __init__(self, items, active):
        super().__init__(items)
        self.active = active

    async def active_page(self, area_ids, page, size):
        return self.active[(page - 1) * size: page * size], len(self.active)


def _no_details(con):
    """المصدر الوهمي لا يدعم مدة العقد، فنعدّ ما ينقصه التصنيف فقط."""
    return con.execute("SELECT COUNT(*) n FROM tenders WHERE details_ok=0").fetchone()["n"]


def _old_open(n):
    return [item(f"2509000{i:05d}", published=T(2026, 9, 17, 9), deadline=T(2026, 12, 20, 10)) for i in range(n)]


def test_round_does_not_read_backlog_details(con):
    clock = Clock(T(2026, 11, 29, 10))
    s = settings_mod.get_all(con)
    backlog = _old_open(12)
    src = SweepSource([item("261100000001", published=T(2026, 11, 29, 8))], active=backlog)
    res = asyncio.run(run_round(con, src, s, kind="manual", clock=clock))
    assert res.ok
    # أول مسح شامل أضاف 12 منافسة قديمة؛ الجولة قرأت تفاصيل الجديدة فقط
    assert src.detail_calls == 1
    assert _no_details(con) == 12 and backlog_count(con) >= 12
    assert kv_get(con, "round_progress") is None          # لا يبقى مؤشر تقدم بعد انتهاء الجولة


def test_background_enrichment_fills_backlog_and_stops_on_request(con):
    clock = Clock(T(2026, 11, 29, 10))
    s = settings_mod.get_all(con)
    src = SweepSource([item("261100000001", published=T(2026, 11, 29, 8))], active=_old_open(10))
    asyncio.run(run_round(con, src, s, kind="manual", clock=clock))
    assert _no_details(con) == 10

    # طلب جولة فورية يوقف الاستكمال قبل أن يبدأ
    kv_set(con, "manual_request", "now")
    out = asyncio.run(enrich_backlog(con, src, 4, should_stop=lambda: bool(kv_get(con, "manual_request")), clock=clock))
    assert out["details"] == 0 and _no_details(con) == 10

    # بلا طلب: يُستكمل الكل (المصدر الوهمي لا يدعم مدة العقد، فتبقى المعلومات الأساسية)
    kv_set(con, "manual_request", None)
    out = asyncio.run(enrich_backlog(con, src, 4, clock=clock))
    assert out["details"] == 10 and _no_details(con) == 0
