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


class LateSource(FakeSource):
    """تفاصيل المنافسات تتعذر ما دام ‎down‎، ثم تعمل."""
    down = True

    async def relations(self, id_str):
        if self.down:
            raise RuntimeError("HTTP 429")
        return await super().relations(id_str)


REF = "261100000140"


def _late(name="ترميم وصيانة مبنى مدرسة بمكة"):
    return LateSource([item(REF, name=name, published=T(2026, 11, 28, 9))])


def _complete(con, src, notifier, infra):
    from rased.rounds import enrich_backlog
    src.down = False
    asyncio.run(enrich_backlog(con, src, 4, clock=lambda: T(2026, 11, 28, 10, 30)))
    return pipeline.new_fit_alerts(con, settings.get_all(con), notifier, infra.public_url)


@pytest.mark.parametrize("final", [False, True])
def test_alert_sent_once_when_details_arrive_after_round(con, infra, notifier, final):
    settings.update(con, {"smart_alerts": True})
    src = _late()
    _, sent = go(con, src, T(2026, 11, 28, 10), notifier, infra, final=final)
    assert sent == []                                    # لا يمكن الحكم عليها بلا تصنيف
    assert [a["ref"] for a in _complete(con, src, notifier, infra)] == [REF]
    assert pipeline.new_fit_alerts(con, settings.get_all(con), notifier, infra.public_url) == []
    _, sent = go(con, src, T(2026, 11, 28, 12), notifier, infra)
    assert sent == [] and len(notifier.alerts) == 1


def test_unread_tender_already_alerted_is_not_repeated(con, infra, notifier):
    settings.update(con, {"smart_alerts": False, "alert_min_score": 0, "candidate_min_score": 0})
    src = _late()
    _, sent = go(con, src, T(2026, 11, 28, 10), notifier, infra)
    assert len(sent) == 1
    assert _complete(con, src, notifier, infra) == [] and len(notifier.alerts) == 1


def test_new_tender_of_interrupted_round_is_alerted_by_next_round(con, infra, notifier):
    class Hanging(FakeSource):
        hang = True

        async def relations(self, id_str):
            if self.hang:
                await asyncio.sleep(60)
            return await super().relations(id_str)

    src = Hanging([item(REF, name="ترميم وصيانة مبنى مدرسة بمكة", published=T(2026, 11, 28, 9))])
    s = settings.get_all(con)
    with pytest.raises(asyncio.TimeoutError):
        asyncio.run(asyncio.wait_for(run_round(con, src, s, clock=lambda: T(2026, 11, 28, 10)), 0.5))
    src.hang = False
    _, sent = go(con, src, T(2026, 11, 28, 12), notifier, infra)
    # إن لم تُقرأ تفاصيلها في الجولة نفسها فبعد الاستكمال
    from rased.rounds import enrich_backlog
    asyncio.run(enrich_backlog(con, src, 4, clock=lambda: T(2026, 11, 28, 12, 30)))
    sent += pipeline.new_fit_alerts(con, settings.get_all(con), notifier, infra.public_url)
    assert [a["ref"] for a in sent] == [REF]


def test_disabled_alerts_do_not_accumulate(con, infra, notifier):
    settings.update(con, {"alerts_enabled": False})
    src = _late()
    go(con, src, T(2026, 11, 28, 10), notifier, infra)
    settings.update(con, {"alerts_enabled": True})
    assert _complete(con, src, notifier, infra) == []


def test_ci_run_alerts_after_backlog(con, infra, monkeypatch):
    """المسار الفعلي على GitHub: الجولة ثم الاستكمال ثم التنبيه."""
    from rased import ci, scheduler
    monkeypatch.setenv("RASED_MOBILE_ONLY", "1")         # يضبطه run_ci؛ يُعاد بعد الاختبار
    # الاستكمال هنا بالساعة الحقيقية، فالموعد بعيد
    src = LateSource([item(REF, name="ترميم وصيانة مبنى مدرسة بمكة", published=T(2026, 11, 28, 9),
                           deadline=T(2099, 1, 1, 10))])
    settings.update(con, {"smart_alerts": True})
    go(con, src, T(2026, 11, 28, 10), _Sink(), infra)
    src.down = False
    sink = _Sink()

    async def no_round(*a, **k):
        return {"rounds": [], "report": None}
    monkeypatch.setattr(scheduler, "tick", no_round)
    monkeypatch.setattr("rased.notify.Notifier", lambda *a: sink)
    monkeypatch.setattr("rased.etimad.EtimadSource", lambda: src)
    asyncio.run(ci.run_ci(infra, manual=False, backlog_minutes=1))
    assert len(sink.alerts) == 1


class _Sink:
    def __init__(self):
        self.alerts = []

    def short_alert(self, s, title, body, url, tag):
        self.alerts.append(url)
        return ["ntfy"]
