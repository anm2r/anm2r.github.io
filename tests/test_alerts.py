"""تنبيهات ما بعد الجولة: فرصة جديدة عالية الملاءمة، وتغير التصنيف أو موعد الإغلاق لما أتابعه."""
import asyncio
from datetime import timedelta

from rased import pipeline, settings
from rased.rounds import run_round

from .conftest import FakeSource, T, item, rel


import pytest


@pytest.fixture(autouse=True)
def alert_clock(monkeypatch):
    monkeypatch.setattr("rased.timeutil.now", lambda: T(2026, 11, 28, 10))


def go(con, src, clock_t, notifier, infra, final=False):
    s = settings.get_all(con)
    res = asyncio.run(run_round(con, src, s, clock=lambda: clock_t))
    return res, pipeline.after_round(con, s, res, notifier, infra.public_url, is_final=final)


def test_high_fit_alert_once_and_not_repeated(con, infra, notifier):
    good = item("261100000101", name="ترميم وصيانة مبنى مدرسة بمكة", published=T(2026, 11, 28, 9))
    weak = item("261100000102", name="توريد رخص برامج", activity="تقنية المعلومات", published=T(2026, 11, 28, 9, 5))
    src = FakeSource([good, weak], {"261100000102": rel(region="منطقة الرياض", city="الرياض")})
    _, sent = go(con, src, T(2026, 11, 28, 10), notifier, infra)
    assert [a["ref"] for a in sent] == ["261100000101"]
    assert notifier.alerts[0]["url"] == "https://rased.example/t/261100000101"
    # الجولة التالية: الفرصة نفسها لا يتكرر تنبيهها
    _, sent2 = go(con, src, T(2026, 11, 28, 12), notifier, infra)
    assert sent2 == [] and len(notifier.alerts) == 1


def test_followed_tender_deadline_and_classification_change_alerts(con, infra, notifier):
    t = item("261100000110", name="إنشاء مظلات", published=T(2026, 11, 28, 9), deadline=T(2026, 12, 20, 10))
    src = FakeSource([t])
    go(con, src, T(2026, 11, 28, 10), notifier, infra)
    con.execute("INSERT INTO feedback(ref,decision,created_at,updated_at) VALUES('261100000110','applying','x','x')")
    n0 = len(notifier.alerts)
    # لا تغيير ⇒ لا تنبيه
    go(con, src, T(2026, 11, 28, 12), notifier, infra)
    assert len(notifier.alerts) == n0
    # تمديد موعد الإغلاق
    t["lastOfferPresentationDate"] = T(2026, 12, 27, 10).replace(tzinfo=None).isoformat()
    res, sent = go(con, src, T(2026, 11, 28, 14), notifier, infra)
    assert [c["field"] for c in res.changes] == ["deadline"]
    assert sent and sent[0]["kind"] == "change" and "موعد الإغلاق" in notifier.alerts[-1]["body"]
    # تغير شرط التصنيف
    src.rels["261100000110"] = rel(classification="قطاع التشييد والبناء")
    res, sent = go(con, src, T(2026, 11, 28, 16), notifier, infra)
    assert [c["field"] for c in res.changes] == ["classification"]
    assert "شرط التصنيف" in notifier.alerts[-1]["body"]
    # بدون تغيير جديد ⇒ لا تكرار
    n = len(notifier.alerts)
    go(con, src, T(2026, 11, 28, 16, 30), notifier, infra)
    assert len(notifier.alerts) == n


def test_final_round_alerts_follow_setting(con, infra, notifier):
    src = FakeSource([item("261100000120", name="ترميم مبنى", published=T(2026, 11, 28, 17))])
    _, sent = go(con, src, T(2026, 11, 28, 18), notifier, infra, final=True)
    assert sent == []                      # الافتراضي: التقرير يتبع الجولة الختامية مباشرة


def test_alert_thresholds_configurable(con, infra, notifier):
    settings.update(con, {"alert_min_score": 100})
    src = FakeSource([item("261100000130", name="ترميم مبنى", published=T(2026, 11, 28, 9))])
    _, sent = go(con, src, T(2026, 11, 28, 10), notifier, infra)
    assert sent == []
