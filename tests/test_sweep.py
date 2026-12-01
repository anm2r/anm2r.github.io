"""المسح الشامل: التقاط المنافسات المفتوحة التي نُشرت قبل بدء الرصد (مثل منافسات مكة القديمة السارية)."""
import asyncio
import json

from rased import settings as settings_mod
from rased.rounds import run_round

from .conftest import T, Clock, FakeSource, item


class SweepSource(FakeSource):
    def __init__(self, items, active):
        super().__init__(items)
        self.active = active          # ما يعيده بحث «المنافسات النشطة» في منطقة مكة
        self.area_calls = []

    async def active_page(self, area_ids, page, size):
        self.area_calls.append((tuple(area_ids), page))
        return self.active[(page - 1) * size: page * size], len(self.active)


def _round(con, src, clock):
    s = settings_mod.get_all(con)
    return asyncio.run(run_round(con, src, s, kind="manual", clock=clock))


def test_sweep_catches_old_open_tenders_without_alert_flood(con):
    now = T(2026, 11, 29, 10)
    clock = Clock(now)
    recent = item("261100000001", published=T(2026, 11, 29, 8))
    old_open = item("250900000002", name="صيانة المرافق لبلدية محافظة رابغ",
                    published=T(2026, 9, 17, 9), deadline=T(2026, 12, 20, 10))
    old_closed = item("250900000003", published=T(2026, 9, 1, 9), deadline=T(2026, 11, 1, 10))
    src = SweepSource([recent, old_open, old_closed], active=[old_open, old_closed])

    res = _round(con, src, clock)
    assert res.ok
    assert src.area_calls and src.area_calls[0][0] == (2,)
    # القديمة المفتوحة حُفظت، والمنتهية لم تُحفظ
    refs = {r["ref"] for r in con.execute("SELECT ref FROM tenders")}
    assert "250900000002" in refs and "250900000003" not in refs
    # أول مسح شامل: لا تُعد «جديدة» للتنبيه، والحديثة من القائمة الزمنية تبقى جديدة
    assert "250900000002" in res.backfilled and "250900000002" not in res.new_refs
    assert "261100000001" in res.new_refs
    # منطقة مبدئية من بحث اعتماد حتى تُقرأ التفاصيل
    reg = con.execute("SELECT regions FROM tenders WHERE ref='250900000002'").fetchone()["regions"]
    assert any("مكة" in r for r in json.loads(reg))


def test_later_sweep_reports_missed_tender_as_new(con):
    clock = Clock(T(2026, 11, 29, 10))
    first = SweepSource([item("261100000010", published=T(2026, 11, 29, 8))], active=[])
    assert _round(con, first, clock).ok

    clock.set(T(2026, 11, 29, 12))
    late = item("250900000011", published=T(2026, 10, 1, 9), deadline=T(2026, 12, 25, 10))
    second = SweepSource([item("261100000010", published=T(2026, 11, 29, 8))], active=[late])
    res = _round(con, second, clock)
    assert res.ok and "250900000011" in res.new_refs and not res.backfilled


def test_sweep_updates_expired_deadline_when_tender_reappears(con):
    ref = "261100000019"
    published = T(2026, 11, 28, 8)
    old = item(ref, published=published, deadline=T(2026, 11, 29, 11))
    clock = Clock(T(2026, 11, 29, 10))
    assert _round(con, SweepSource([old], [old]), clock).ok

    new_deadline = T(2026, 12, 15, 10)
    extended = item(ref, published=published, deadline=new_deadline)
    clock.set(T(2026, 11, 29, 12))
    assert _round(con, SweepSource([], [extended]), clock).ok
    row = con.execute("SELECT deadline FROM tenders WHERE ref=?", (ref,)).fetchone()
    assert row["deadline"] == new_deadline.isoformat(timespec="seconds")


def test_sweep_page_limit_marks_run_and_report_partial(con):
    from rased import report
    from rased.db import kv_get
    from rased.rounds import last_success

    now = T(2026, 11, 29, 18)
    clock = Clock(now)
    active = [item(f"251100000{i:03}", deadline=T(2026, 12, 5)) for i in range(6)]
    s = {**settings_mod.get_all(con), "sweep_max_pages": 1}
    res = asyncio.run(run_round(con, SweepSource([], active), s, slot_time="18:00", clock=clock))

    run = con.execute("SELECT status, error FROM runs WHERE id=?", (res.run_id,)).fetchone()
    assert run["status"] == "partial" and "المسح الشامل" in run["error"]
    assert not kv_get(con, "sweep_done")
    assert last_success(con) is None
    rep = report.build(con, s, now.date(), "https://rased.example", cutoff=now)
    assert rep.coverage == "partial" and "المسح الشامل" in report.coverage_line(rep)

    complete = asyncio.run(run_round(con, SweepSource([], active), {**s, "sweep_max_pages": 2},
                                     slot_time="18:00", clock=clock))
    assert complete.ok and kv_get(con, "sweep_done")
    assert report.build(con, s, now.date(), "https://rased.example", cutoff=now).coverage == "full"
