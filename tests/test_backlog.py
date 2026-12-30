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
    assert _no_details(con) == 12 and backlog_count(con, clock().isoformat()) >= 12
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


class FlakySource(SweepSource):
    """تفاصيل منافسات محددة تتعذر دائمًا، ويُسجَّل ترتيب طلب التفاصيل."""

    def __init__(self, items, active, broken=()):
        super().__init__(items, active)
        self.broken = set(broken)
        self.order: list[str] = []

    async def relations(self, id_str):
        ref = id_str[2:-2]
        self.order.append(ref)
        if ref in self.broken:
            self.detail_calls += 1
            raise RuntimeError("صفحة التحدي")
        return await super().relations(id_str)


def test_failed_details_retried_next_day_not_abandoned(con):
    clock = Clock(T(2026, 12, 9, 10))
    s = settings_mod.get_all(con)
    old = _old_open(2)
    bad = old[0]["referenceNumber"]
    src = FlakySource([item("261100000001", published=T(2026, 12, 9, 8))], active=old, broken={bad})
    asyncio.run(run_round(con, src, s, kind="manual", clock=clock))
    for _ in range(4):                                   # 3 محاولات ثم تُؤجَّل بقية اليوم
        asyncio.run(enrich_backlog(con, src, 4, clock=clock))
    assert src.order.count(bad) == 3
    clock.set(T(2026, 12, 10, 10))                       # اليوم التالي: محاولة واحدة
    asyncio.run(enrich_backlog(con, src, 4, clock=clock))
    asyncio.run(enrich_backlog(con, src, 4, clock=clock))
    assert src.order.count(bad) == 4
    src.broken.clear()                                   # زال العائق: تكتمل في اليوم التالي
    clock.set(T(2026, 12, 11, 10))
    asyncio.run(enrich_backlog(con, src, 4, clock=clock))
    assert _no_details(con) == 0


def test_legacy_fail_counter_is_retried(con):
    from rased.rounds import _gave_up
    kv_set(con, "detail_fail:X1", 3)                     # الصيغة القديمة: عدد بلا يوم
    assert not _gave_up(con, "X1", "2026-12-09")


def test_backlog_priority_makkah_then_nearest_deadline(con):
    clock = Clock(T(2026, 12, 9, 10))
    s = settings_mod.get_all(con)
    supply = "توريد أجهزة حاسب"
    far = item("2509000000001", activity=supply, published=T(2026, 9, 1), deadline=T(2027, 1, 30, 10))
    near = item("2509000000002", activity=supply, published=T(2026, 9, 1), deadline=T(2026, 12, 12, 10))
    mak = item("2509000000003", activity=supply, published=T(2026, 9, 1), deadline=T(2027, 1, 30, 10))
    src = FlakySource([item("261100000001", published=T(2026, 12, 9, 8))], active=[far, near, mak])
    asyncio.run(run_round(con, src, s, kind="manual", clock=clock))
    con.execute("UPDATE tenders SET regions=? WHERE ref=?", ('["منطقة مكة المكرمة"]', mak["referenceNumber"]))
    con.execute("UPDATE tenders SET regions=NULL WHERE ref IN (?,?)", (far["referenceNumber"], near["referenceNumber"]))
    src.order.clear()
    asyncio.run(enrich_backlog(con, src, 4, clock=clock))
    assert src.order == [mak["referenceNumber"], near["referenceNumber"], far["referenceNumber"]]


class UnreadableSource(SweepSource):
    """صفحات منافسات محددة لا تُفتح أبدًا (لا تفاصيل ولا معلومات أساسية)، وكل محاولة تستغرق دقيقة."""

    def __init__(self, items, active, broken, clock):
        super().__init__(items, active)
        self.broken, self.clock = set(broken), clock
        self.basic_order: list[str] = []

    async def relations(self, id_str):
        if id_str[2:-2] in self.broken:
            raise RuntimeError("Failed to fetch")
        return await super().relations(id_str)

    async def basic_info(self, id_str):
        from datetime import timedelta

        from rased.etimad import BasicInfo
        ref = id_str[2:-2]
        self.basic_order.append(ref)
        if ref in self.broken:
            self.clock.set(self.clock() + timedelta(minutes=1))
            raise RuntimeError("Failed to fetch")
        return BasicInfo(contract_duration="90 يوم", booklet_price=100.0)


def test_unreadable_pages_do_not_block_readable_ones(con):
    clock = Clock(T(2026, 12, 9, 10))
    s = settings_mod.get_all(con)
    # غير المقروءة أقرب إغلاقًا، فكانت تسبق غيرها وتستهلك وقت الاستكمال كله
    broken = [item(f"2000000{i:05d}", published=T(2026, 9, 1), deadline=T(2026, 12, 20, 10)) for i in range(12)]
    fine = [item(f"2509000{i:05d}", published=T(2026, 9, 1), deadline=T(2027, 1, 20, 10)) for i in range(5)]
    bad = {x["referenceNumber"] for x in broken}
    src = UnreadableSource([item("261100000001", published=T(2026, 12, 9, 8))], broken + fine, bad, clock)
    asyncio.run(run_round(con, src, s, kind="manual", clock=clock))
    src.basic_order.clear()
    asyncio.run(enrich_backlog(con, src, 8, clock=clock))
    ok = con.execute("SELECT COUNT(*) n FROM tenders WHERE basic_ok=1").fetchone()["n"]
    assert ok == 6                                       # كل القابل للقراءة اكتمل في أول دفعة
    for _ in range(8):
        asyncio.run(enrich_backlog(con, src, 8, clock=clock))
    assert max(src.basic_order.count(r) for r in bad) == 3   # 3 محاولات ثم تُؤجَّل بقية اليوم
    assert backlog_count(con, clock().isoformat()) == 0
    src.basic_order.clear()
    clock.set(T(2026, 12, 10, 10))                       # اليوم التالي: محاولة واحدة لكل منها
    for _ in range(4):
        asyncio.run(enrich_backlog(con, src, 8, clock=clock))
    assert all(src.basic_order.count(r) == 1 for r in bad)
