"""اختبار طرفي بمحاكاة iPhone: فتح البطاقة من رابط البريد، التقييم، الحفظ، وأثره في ترتيب فرصة مشابهة."""
import asyncio
import socket
import threading
import time

import pytest

from rased import scoring, settings, timeutil
from rased.auth import set_password
from rased.db import row_to_dict
from rased.rounds import run_round

from .conftest import FakeSource, T, item, rel

pw_mod = pytest.importorskip("playwright.sync_api")
PW = "mobile-test-password"


def _free_port():
    s = socket.socket(); s.bind(("127.0.0.1", 0)); p = s.getsockname()[1]; s.close(); return p


@pytest.fixture
def server(con, infra, notifier, monkeypatch):
    import uvicorn
    from rased.config import Infra
    from rased.web import create_app
    monkeypatch.setattr(timeutil, "now", lambda: T(2026, 11, 28, 12))
    port = _free_port()
    inf = Infra(infra.data_dir, infra.secrets_dir, f"http://127.0.0.1:{port}")
    set_password(inf, PW)
    a = item("261100000501", name="صيانة مبنى بلدية بحرة", agency="بلدية بحرة", published=T(2026, 11, 28, 9))
    b = item("261100000502", name="صيانة مبنى بلدية بحرة الفرعي", agency="بلدية بحرة", published=T(2026, 11, 28, 9, 1))
    src = FakeSource([a, b], {"261100000501": rel(city="بحرة"), "261100000502": rel(city="بحرة")})
    asyncio.run(run_round(con, src, settings.get_all(con), clock=lambda: T(2026, 11, 28, 10)))
    app = create_app(inf, con, notifier)
    srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    th = threading.Thread(target=srv.run, daemon=True)
    th.start()
    for _ in range(100):
        if srv.started:
            break
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}"
    srv.should_exit = True
    th.join(5)


@pytest.mark.e2e
def test_mobile_open_from_email_link_rate_and_rerank(server, con):
    s = settings.get_all(con)
    sim = lambda ref: scoring.evaluate(row_to_dict(con.execute("SELECT * FROM tenders WHERE ref=?", (ref,)).fetchone()),  # noqa: E731
                                       s, scoring.train(con)).score
    before = sim("261100000502")
    with pw_mod.sync_playwright() as p:
        try:
            browser = p.chromium.launch()
        except Exception as e:  # noqa: BLE001
            pytest.skip(f"Chromium غير متاح: {e}")
        ctx = browser.new_context(**p.devices["iPhone 13"], locale="ar-SA")
        page = ctx.new_page()
        # 1) فتح رابط «تقييم الفرصة» من البريد: يطلب الدخول ثم يعود للبطاقة نفسها
        page.goto(server + "/t/261100000501")
        page.fill("#pw", PW)
        page.click("button[type=submit]")
        page.wait_for_selector("text=قرارك")
        assert page.locator(".title").first.inner_text() == "صيانة مبنى بلدية بحرة"
        assert "تصنيف المقاولين" in page.locator(".pill").first.inner_text()
        assert "آخر موعد لتقديم العروض" in page.locator(".pill.deadline").first.inner_text()
        assert page.locator("text=فتح إعلان اعتماد").count() == 1
        # 2) الفتح وحده لا يسجل تقييمًا
        assert con.execute("SELECT COUNT(*) n FROM feedback").fetchone()["n"] == 0
        # 3) اختيار «لا تناسبني» + السبب ثم التأكيد
        assert not page.locator("#clear").is_visible()
        page.get_by_role("link", name="تقييم الفرصة").click()
        assert page.evaluate("document.activeElement.id") == "rate"
        assert "بعد" not in page.locator(".pill.deadline").inner_text()
        page.click(".decisions button[data-d=not_fit]")
        assert con.execute("SELECT COUNT(*) n FROM feedback").fetchone()["n"] == 0   # لم يُؤكَّد بعد
        page.select_option("#reason", "agency_unfit")
        page.click("#confirm")
        page.wait_for_selector("text=تم الحفظ على الخادم")
        row = con.execute("SELECT * FROM feedback WHERE ref='261100000501'").fetchone()
        assert row["decision"] == "not_fit" and row["reason"] == "agency_unfit"
        assert page.locator("[data-card-decision] .tag").is_visible()
        assert page.locator("#clear").is_visible()
        page.once("dialog", lambda dialog: dialog.accept())
        page.locator("#clear").click()
        page.locator("#clear").wait_for(state="hidden")
        assert not page.locator("[data-card-decision]").is_visible()
        page.click(".decisions button[data-d=not_fit]")
        page.select_option("#reason", "agency_unfit")
        page.click("#confirm")
        page.wait_for_selector("text=تم الحفظ على الخادم")
        # 4) تعديل القرار لاحقًا بعد إعادة الفتح
        page.reload()
        page.wait_for_selector(".decisions button[aria-pressed=true][data-d=not_fit]")
        shots = __import__("pathlib").Path(__file__).parent / "artifacts"
        shots.mkdir(exist_ok=True)
        page.screenshot(path=str(shots / "mobile_card.png"), full_page=True)
        # 5) الشاشات الأربع تعمل
        for path, title in (("/today", "تقرير اليوم"), ("/makkah", "فرص منطقة مكة"), ("/candidates", "الفرص المرشحة"),
                            ("/applying", "سأتقدم لها")):
            page.goto(server + path)
            page.wait_for_selector(f"h1:has-text('{title}')")
        browser.close()
    assert sim("261100000502") < before          # الفرصة المشابهة (الجهة نفسها) انخفض ترتيبها


@pytest.mark.e2e
def test_mobile_tender_search_sort_and_reset(server):
    with pw_mod.sync_playwright() as p:
        try:
            browser = p.chromium.launch()
        except Exception as e:
            pytest.skip(f"Chromium غير متاح: {e}")
        page = browser.new_page(viewport={"width": 320, "height": 740}, is_mobile=True, has_touch=True)
        page.goto(server + "/makkah")
        page.fill("#pw", PW)
        page.click("button[type=submit]")
        cards = page.locator(".summary-card")
        cards.nth(1).wait_for()
        assert not page.locator("#filterTools").is_visible()
        assert page.locator("#lastok").is_visible()
        assert page.evaluate("document.documentElement.scrollWidth === innerWidth")
        assert not cards.first.locator(".facts").count()

        search = page.locator("#tenderSearch")
        search.fill("٢٦١١٠٠٠٠٠٥٠١")
        assert cards.count() == 1 and "الفرعي" not in cards.first.inner_text()
        search.fill("بلدية بحرة")
        assert cards.count() == 2
        search.fill("جهة غير مطابقة")
        assert "لا توجد منافسات تطابق" in page.locator("#tenderResults").inner_text()
        page.locator("#resetListFilters").click()
        assert cards.count() == 2
        page.locator("#toggleFilters").click()
        page.locator("#sortTenders").select_option("deadline")
        assert "الفرعي" not in cards.first.inner_text()
        page.locator("#placeSel").select_option("c:بحرة")
        assert "الفرز والفلاتر (1)" in page.locator("#toggleFilters").inner_text()
        page.locator("#resetListFilters").click()
        assert page.locator("#placeSel").input_value() == "__all__"
        cards.nth(1).locator(".details-link").click()
        duration = page.locator(".tender-key-facts .execution-duration")
        duration.wait_for()
        assert "مدة التنفيذ" in duration.inner_text()
        assert duration.locator("b").inner_text().strip()
        assert duration.bounding_box()["y"] < page.locator(".countdown-precise").bounding_box()["y"]
        browser.close()


@pytest.mark.e2e
def test_desktop_navigation_and_settings_save_state(server):
    with pw_mod.sync_playwright() as p:
        try:
            browser = p.chromium.launch()
        except Exception as e:
            pytest.skip(f"Chromium غير متاح: {e}")
        page = browser.new_page(viewport={"width": 1440, "height": 900}, color_scheme="dark")
        page.goto(server + "/today")
        page.fill("#pw", PW)
        page.click("button[type=submit]")
        page.locator(".report-health").wait_for()
        assert page.locator("#tabs").bounding_box()["width"] == 216
        assert page.locator("#tabs [aria-current=page]").get_attribute("data-tab") == "today"
        page.locator(".report-health a").click()
        page.get_by_role("heading", name="حالة الرصد").wait_for()
        page.locator("#tabs a[data-tab=settings]").click()
        save = page.locator("#saveSettings")
        save.wait_for()
        assert save.is_disabled()
        assert page.locator("#testReport").is_disabled()
        page.locator(".settings-links a[href='#fitSettings']").click()
        assert page.evaluate("document.activeElement.id") == "fitSettings"
        page.locator("#candidate_min_score").fill("63")
        assert "غير محفوظة" in page.locator("#settingsState").inner_text()
        save.click()
        page.get_by_role("status").filter(has_text="الإعدادات محفوظة").wait_for()
        assert save.is_disabled()
        assert page.evaluate("document.documentElement.scrollWidth === innerWidth")
        browser.close()


@pytest.mark.e2e
def test_late_response_does_not_replace_current_screen(server):
    """الانتقال إلى شاشة قبل وصول رد السابقة: يبقى المعروض هو الشاشة الحالية (نجح الرد المتأخر أو تعذر)."""
    with pw_mod.sync_playwright() as p:
        try:
            browser = p.chromium.launch()
        except Exception as e:  # noqa: BLE001
            pytest.skip(f"Chromium غير متاح: {e}")
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        page.goto(server + "/today")
        page.fill("#pw", PW)
        page.click("button[type=submit]")
        page.locator(".report-health").wait_for()
        for fails in (False, True):
            held = []
            page.route("**/api/tenders?view=all", lambda r: held.append(r))
            page.locator("#tabs a[data-tab=all]").click()
            page.wait_for_function("location.pathname === '/all' || location.pathname === '/'")
            page.locator("#tabs a[data-tab=markets]").click()
            page.get_by_role("heading", name="فرص المنصات").wait_for()
            assert held
            with page.expect_event("requestfailed" if fails else "requestfinished",
                                   lambda r: "view=all" in r.url):
                held[0].abort() if fails else held[0].continue_()
            page.wait_for_timeout(300)
            assert page.locator("h1").all_inner_texts() == ["فرص المنصات"]
            assert page.locator("#tabs [aria-current=page]").get_attribute("data-tab") == "markets"
            page.unroute("**/api/tenders?view=all")
        page.locator("#tabs a[data-tab=all]").click()            # والتنقل العادي يعمل بعدها
        page.get_by_role("heading", name="المنافسات المفتوحة").wait_for()
        browser.close()
