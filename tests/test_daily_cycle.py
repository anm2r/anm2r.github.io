"""دورة اليوم كاملة عبر العامل المجدول بساعة وهمية: الجولات الخمس، إزالة التكرار، التغطية، التقرير."""
import asyncio
from contextlib import asynccontextmanager

from rased import report as report_mod
from rased import scheduler, settings
from rased.db import kv_get

from .conftest import Clock, FakeSource, T, item, rel


def factory(src):
    @asynccontextmanager
    async def cm():
        yield src
    return cm


def tick(con, infra, notifier, src, clock):
    return asyncio.run(scheduler.tick(con, infra, notifier, factory(src), clock=clock))


# 28/11/2026 سبت، 27/11/2026 جمعة — الجدول يشمل الجمعة والسبت
FRI = (2026, 11, 27)
SAT = (2026, 11, 28)


def test_runs_on_friday_and_saturday_at_riyadh_times(con, infra, notifier):
    src = FakeSource([item("100000000001", published=T(*FRI, 8))])
    clock = Clock(T(*FRI, 9, 59))
    assert tick(con, infra, notifier, src, clock)["rounds"] == []          # قبل الموعد
    clock.set(T(*FRI, 10, 0))
    assert tick(con, infra, notifier, src, clock)["rounds"] == [("10:00", True)]
    clock.set(T(*FRI, 10, 5))
    assert tick(con, infra, notifier, src, clock)["rounds"] == []          # لا تكرار للموعد نفسه
    clock.set(T(*SAT, 12, 1))
    assert tick(con, infra, notifier, src, clock)["rounds"] == [("12:00", True)]


def test_full_day_dedup_and_final_round_included(con, infra, notifier):
    a = item("261100000001", name="ترميم مبنى مدرسة بمكة", published=T(*SAT, 9, 0))
    b = item("261100000002", name="توريد أدوية", activity="تجارة الأدوية", published=T(*SAT, 9, 30))
    c = item("261100000003", name="صيانة مسجد", published=T(*SAT, 11, 30))
    d = item("261100000004", name="إنشاء سور مدرسة", published=T(*SAT, 17, 40))     # يظهر فقط في جولة 18:00
    rels = {"261100000002": rel(region="منطقة الرياض", city="الرياض")}
    src = FakeSource([a, b], rels)
    clock = Clock(T(*SAT, 10, 0))
    tick(con, infra, notifier, src, clock)
    for hh, items in (("12", [a, b, c]), ("14", [a, b, c]), ("16", [a, b, c]), ("18", [a, b, c, d])):
        src.items = sorted(items, key=lambda x: x["submitionDate"], reverse=True)
        clock.set(T(*SAT, int(hh), 0))
        out = tick(con, infra, notifier, src, clock)
    assert out["report"] == "full"
    # كل منافسة محفوظة مرة واحدة رغم ظهورها في عدة جولات
    assert con.execute("SELECT COUNT(*) n FROM tenders").fetchone()["n"] == 4
    assert len(notifier.emails) == 1
    em = notifier.emails[0]
    # العنوان: راصد اعتماد | [التاريخ] | [الجديدة] | [المرشحة]
    assert em["subject"].startswith("راصد اعتماد | السبت 28 نوفمبر 2026 | 4 فرصة جديدة | ")
    assert em["html"].count("261100000001") >= 1
    assert "إنشاء سور مدرسة" in em["html"]                      # المكتشفة في جولة 18:00 نفسها
    rep = report_mod.build(con, settings.get_all(con), T(*SAT).date(), infra.public_url, clock())
    refs = [t["ref"] for t in rep.new]
    assert sorted(refs) == sorted(set(refs)) and len(refs) == 4


def test_ten_am_resumes_from_previous_day_last_success(con, infra, notifier):
    old = item("261100000010", published=T(*FRI, 15))
    src = FakeSource([old])
    clock = Clock(T(*FRI, 18, 0))
    tick(con, infra, notifier, src, clock)
    assert kv_get(con, "last_success_at").startswith("2026-11-27T18:00")
    night = item("261100000011", name="ترميم مبنى منشور ليلًا", published=T(*FRI, 23, 40))
    early = item("261100000012", name="صيانة منشورة فجرًا", published=T(*SAT, 3, 10))
    src.items = [early, night, old]
    clock.set(T(*SAT, 10, 0))
    tick(con, infra, notifier, src, clock)
    run = con.execute("SELECT * FROM runs ORDER BY id DESC LIMIT 1").fetchone()
    assert run["watermark_used"].startswith("2026-11-27T18:00")
    first = {r["ref"]: r["first_seen_at"] for r in con.execute("SELECT ref, first_seen_at FROM tenders")}
    assert first["261100000011"].startswith("2026-11-28T10:00")
    assert first["261100000012"].startswith("2026-11-28T10:00")
    # تقرير السبت يتضمن المنشورة ليلًا ولا يعيد ما ورد في تقرير الجمعة
    rep = report_mod.build(con, settings.get_all(con), T(*SAT).date(), infra.public_url, T(*SAT, 18, 30))
    refs = {t["ref"] for t in rep.new}
    assert {"261100000011", "261100000012"} <= refs and "261100000010" not in refs


def test_pagination_stops_after_watermark(con, infra, notifier):
    many = [item(f"2611000002{i:02d}", published=T(*FRI, 0) - __import__("datetime").timedelta(hours=i))
            for i in range(60)]
    src = FakeSource(many)
    clock = Clock(T(*FRI, 18, 0))
    tick(con, infra, notifier, src, clock)
    src.pages_requested = 0
    src.items = [item("261100000300", published=T(*SAT, 9))] + src.items
    clock.set(T(*SAT, 10, 0))
    tick(con, infra, notifier, src, clock)
    assert src.pages_requested == settings.get(con, "min_pages")   # لا يعيد مسح كل الصفحات


def test_late_published_tender_with_older_date_is_caught(con, infra, notifier):
    src = FakeSource([item("261100000401", published=T(*FRI, 9))])
    clock = Clock(T(*FRI, 18, 0))
    tick(con, infra, notifier, src, clock)
    # منافسة تاريخ تقديمها الخميس لكنها لم تظهر في القائمة إلا صباح السبت
    late = item("261100000402", name="ترميم مبنى اعتُمد نشره متأخرًا", published=T(2026, 11, 26, 11))
    src.items = sorted(src.items + [late], key=lambda x: x["submitionDate"], reverse=True)
    clock.set(T(*SAT, 10, 0))
    tick(con, infra, notifier, src, clock)
    r = con.execute("SELECT first_seen_at FROM tenders WHERE ref='261100000402'").fetchone()
    assert r and r["first_seen_at"].startswith("2026-11-28T10:00")


def test_final_round_fails_partial_coverage_report(con, infra, notifier):
    src = FakeSource([item("261100000020", name="ترميم مبنى", published=T(*SAT, 9))])
    clock = Clock(T(*SAT, 16, 0))
    tick(con, infra, notifier, src, clock)
    src.fail = True
    s = settings.get_all(con)
    reports = []
    for m in range(0, s["round_retry_attempts"] * s["round_retry_minutes"] + 1, s["round_retry_minutes"]):
        clock.set(T(*SAT, 18, m))
        reports.append(tick(con, infra, notifier, src, clock)["report"])
    # لا يُرسل قبل استنفاد محاولات الجولة الختامية، ثم يُرسل مرة واحدة فقط
    assert reports[:s["round_retry_attempts"] - 1] == [None] * (s["round_retry_attempts"] - 1)
    assert [r for r in reports if r] == ["partial"]
    assert len(notifier.emails) == 1
    em = notifier.emails[0]
    assert em["subject"].endswith("| تغطية جزئية")
    assert "تغطية جزئية" in em["html"]
    assert "آخر فحص ناجح" in em["html"] and "4:00 م" in em["html"]
    assert "لا توجد منافسات جديدة" not in em["html"]
    fails = con.execute("SELECT COUNT(*) n FROM runs WHERE slot_time='18:00' AND status='failed'").fetchone()["n"]
    assert fails == s["round_retry_attempts"]


def test_all_rounds_fail_sends_failure_notice(con, infra, notifier):
    src = FakeSource([], fail=True)
    clock = Clock(T(*SAT, 10, 0))
    for hh in ("10:00", "12:00", "14:00", "16:00"):
        h, m = map(int, hh.split(":"))
        for k in range(3):
            clock.set(T(*SAT, h, m + 7 * k))
            tick(con, infra, notifier, src, clock)
    clock.set(T(*SAT, 18, 55))         # انقضت مهلة الجولة الختامية
    out = tick(con, infra, notifier, src, clock)
    assert out["report"] == "failed"
    em = notifier.emails[-1]
    assert "تعذر الرصد" in em["subject"]
    assert "لا توجد منافسات جديدة" not in em["html"]


def test_no_new_tenders_message_only_after_successful_full_coverage(con, infra, notifier):
    src = FakeSource([])
    clock = Clock(T(*SAT, 18, 0))
    out = tick(con, infra, notifier, src, clock)
    assert out["report"] == "full"
    assert "لا توجد منافسات جديدة" in notifier.emails[-1]["html"]


def test_report_sections_order_and_card_fields(con, infra, notifier):
    settings.update(con, {"my_classifications": []})
    mk = item("261100000030", name="ترميم مبنى مدرسة", published=T(*SAT, 9))
    blocked = item("261100000031", name="إنشاء مبنى إداري", published=T(*SAT, 9, 5))
    riyadh = item("261100000032", name="صيانة مبنى", published=T(*SAT, 9, 6))
    src = FakeSource([mk, blocked, riyadh], {
        "261100000031": rel(classification="قطاع التشييد والبناء"),
        "261100000032": rel(region="منطقة الرياض", city="الرياض")})
    clock = Clock(T(*SAT, 18, 0))
    tick(con, infra, notifier, src, clock)
    html = notifier.emails[-1]["html"]
    i1, i2, i3 = html.index("منافسات قد تناسبك"), html.index("جميع فرص منطقة مكة المكرمة"), html.index("ملخص بقية المناطق")
    assert i1 < i2 < i3
    assert html.count("فتح إعلان اعتماد") == html.count("تقييم الفرصة") >= 3
    assert "تصنيف المقاولين مطلوب: قطاع التشييد والبناء" in html
    assert "متوفر لديك" not in html                     # لا يُكشف ما تحمله من تصنيفات
    assert "آخر موعد لتقديم العروض" in html
    cand_part = html[i1:i2]
    assert "إنشاء مبنى إداري" not in cand_part          # التصنيف المطلوب غير متوفر ⇒ ليست مرشحة
    assert "ترميم مبنى مدرسة" in cand_part
    assert "/day/2026-11-28" in html                       # رابط القائمة الكاملة
    assert "منطقة الرياض: <b>1</b>" in html


def test_hosted_mobile_only_and_retry(con, notifier, monkeypatch):
    from rased import pipeline
    monkeypatch.setenv("RASED_MOBILE_ONLY", "1")
    s = settings.get_all(con)
    assert not s["alert_email_when_no_push"] and not s["email_to"]
    d = T(*SAT, 18).date()
    monkeypatch.setattr(notifier, "push_report_notice", lambda *args: [])
    pipeline.send_daily_report(con, s, d, notifier, "", T(*SAT, 18))
    assert not pipeline.report_sent(con, d)
    monkeypatch.setattr(notifier, "push_report_notice", lambda *args: ["ntfy"])
    pipeline.send_daily_report(con, s, d, notifier, "", T(*SAT, 19))
    assert pipeline.report_sent(con, d)
    assert not notifier.emails
    assert report_mod._last_report_cutoff(con) == T(*SAT, 19)
    con.execute("UPDATE reports SET sent_at=NULL")
    assert report_mod._last_report_cutoff(con) == T(*SAT, 19)
