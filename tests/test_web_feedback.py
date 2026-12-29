"""الواجهة: الدخول، فتح البطاقة دون تسجيل تقييم، حفظ القرار، وأثره في ترتيب فرصة مشابهة."""
import asyncio

import pytest
from fastapi.testclient import TestClient

from rased import scoring, settings
from rased.auth import set_password
from rased.db import row_to_dict
from rased.rounds import run_round
from rased.web import create_app

from .conftest import FakeSource, T, item, rel

PW = "correct-horse-battery"


@pytest.fixture
def app(con, infra, notifier, monkeypatch):
    monkeypatch.setattr("rased.timeutil.now", lambda: T(2026, 11, 28, 10))
    set_password(infra, PW)
    a = item("261100000201", name="صيانة مبنى بلدية الجموم", agency="بلدية الجموم", published=T(2026, 11, 28, 9))
    b = item("261100000202", name="صيانة مبنى بلدية الجموم الفرعية", agency="بلدية الجموم", published=T(2026, 11, 28, 9, 1))
    c = item("261100000203", name="إنشاء مبنى مدرسة", agency="إدارة التعليم بمكة", published=T(2026, 11, 28, 9, 2))
    d = item("261100000204", name="إنشاء مبنى مدرسة ثانوية", agency="إدارة التعليم بمكة", published=T(2026, 11, 28, 9, 3))
    src = FakeSource([a, b, c, d], {"261100000204": rel(classification="قطاع التشييد والبناء")})
    asyncio.run(run_round(con, src, settings.get_all(con), clock=lambda: T(2026, 11, 28, 10)))
    return TestClient(create_app(infra, con, notifier), base_url="https://rased.example")


def login(client):
    r = client.post("/api/login", json={"password": PW})
    assert r.status_code == 200
    return client.get("/api/me").json()["csrf"]


def score(con, ref):
    t = row_to_dict(con.execute("SELECT * FROM tenders WHERE ref=?", (ref,)).fetchone())
    return scoring.evaluate(t, settings.get_all(con), scoring.train(con))


def test_requires_login(app):
    assert app.get("/api/tenders/261100000201").status_code == 401
    assert app.post("/api/login", json={"password": "wrong-password"}).status_code == 401
    # صفحة البطاقة (HTML) تُعرض، والبيانات خلف الدخول
    assert app.get("/t/261100000201").status_code == 200


def test_opening_card_or_link_preview_records_nothing(app, con):
    csrf = login(app)
    for _ in range(3):
        assert app.get("/t/261100000201").status_code == 200           # فتح رابط البريد/الإشعار
        assert app.get("/api/tenders/261100000201").status_code == 200
        app.head("/t/261100000201")                                       # معاينة الرابط
    assert con.execute("SELECT COUNT(*) n FROM feedback").fetchone()["n"] == 0
    assert csrf


def test_feedback_requires_csrf_and_saves_and_can_change(app, con):
    csrf = login(app)
    r = app.post("/api/tenders/261100000201/feedback", json={"decision": "fits"})
    assert r.status_code == 403                                           # بلا رمز الحماية
    r = app.post("/api/tenders/261100000201/feedback", json={"decision": "fits", "reason": "location_fit"},
                 headers={"X-CSRF": csrf})
    assert r.status_code == 200
    row = con.execute("SELECT * FROM feedback WHERE ref='261100000201'").fetchone()
    assert row["decision"] == "fits" and row["reason"] == "location_fit"
    # تعديل القرار لاحقًا
    app.post("/api/tenders/261100000201/feedback", json={"decision": "applying"}, headers={"X-CSRF": csrf})
    assert con.execute("SELECT decision FROM feedback WHERE ref='261100000201'").fetchone()["decision"] == "applying"
    assert con.execute("SELECT COUNT(*) n FROM feedback_history").fetchone()["n"] == 2
    lst = app.get("/api/tenders?view=applying").json()
    assert [t["ref"] for t in lst["items"]] == ["261100000201"]
    # إلغاء القرار
    app.delete("/api/tenders/261100000201/feedback", headers={"X-CSRF": csrf})
    assert con.execute("SELECT COUNT(*) n FROM feedback").fetchone()["n"] == 0


def test_rejection_with_reason_lowers_similar_tender(app, con):
    csrf = login(app)
    before = score(con, "261100000202").score
    other_before = score(con, "261100000203").score
    app.post("/api/tenders/261100000201/feedback", json={"decision": "not_fit", "reason": "agency_unfit"},
             headers={"X-CSRF": csrf})
    after = score(con, "261100000202")
    assert after.score < before                                           # المشابه (الجهة نفسها) انخفض
    assert any("رفضتَ سابقًا" in r for r in after.reasons)
    assert score(con, "261100000203").score == other_before               # غير المشابه لم يتأثر
    ranked = [t["ref"] for t in app.get("/api/tenders?view=candidates").json()["items"]]
    if "261100000202" in ranked:
        assert ranked.index("261100000203") < ranked.index("261100000202")


def test_acceptance_raises_similar_but_classification_gate_wins(app, con):
    csrf = login(app)
    before = score(con, "261100000204")
    app.post("/api/tenders/261100000203/feedback", json={"decision": "applying", "reason": "agency_fit"},
             headers={"X-CSRF": csrf})
    after = score(con, "261100000204")
    assert after.score > before.score                                     # تعلم القبول رفع المشابه
    assert after.class_status == "blocked" and after.candidate is False    # لكن التصنيف المطلوب غير متوفر
    settings.update(con, {"my_classifications": ["قطاع التشييد والبناء"]})
    assert score(con, "261100000204").candidate is True


def test_settings_validation_and_schedule_update(app, con):
    csrf = login(app)
    r = app.put("/api/settings", json={"schedule_times": ["25:00"]}, headers={"X-CSRF": csrf})
    assert r.status_code == 422
    r = app.put("/api/settings", json={"schedule_times": ["09:00", "13:00", "19:30"], "email_to": "new@example.com"},
                headers={"X-CSRF": csrf})
    assert r.status_code == 200
    s = settings.get_all(con)
    assert s["schedule_times"] == ["09:00", "13:00", "19:30"] and settings.final_time(s) == "19:30"
    assert s["email_to"] == "new@example.com"


def test_push_test_opens_correct_card(app, con, monkeypatch):
    csrf = login(app)
    calls = {}

    def fake_send(con_, infra_, title, body, url, tag=None):
        calls.update(title=title, url=url)
        return {"sent": 1, "removed": 0}
    monkeypatch.setattr("rased.web.send_push", fake_send)
    r = app.post("/api/push/test", headers={"X-CSRF": csrf}).json()
    assert r["ok"] and calls["url"] == f"https://rased.example/t/{r['ref']}"
    card = app.get(calls["url"].replace("https://rased.example/t/", "/api/tenders/")).json()
    assert card["ref"] == r["ref"]


def test_status_exposes_last_success(app):
    login(app)
    st = app.get("/api/status").json()
    assert st["last_success"].startswith("2026-11-28T10:00")
    assert "2026" in st["last_success_label"]
    assert app.get("/healthz").json()["last_success"].startswith("2026-11-28T10:00")


def test_password_rotation_revokes_current_session(app, infra):
    login(app)
    rotated = "new-test-password"
    set_password(infra, rotated)

    assert app.get("/api/me").status_code == 401
    assert app.post("/api/login", json={"password": PW}).status_code == 401
    assert app.post("/api/login", json={"password": rotated}).status_code == 200
    assert app.get("/api/me").status_code == 200
