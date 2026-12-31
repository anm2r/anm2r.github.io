"""صفحة الترسيات: عقود كل شركة وعقود كل جهة، في كل السنوات، بمتصفح حقيقي وبيانات مصطنعة."""
from pathlib import Path

import pytest

STATIC = Path(__file__).resolve().parents[1] / "rased/static"


def tender(ref, agency, year, lines):
    return dict(ref=ref, name="صيانة " + ref, agency=agency, activity="مقاولات", deadline=f"{year}-05-01T10:00:00", url="https://example.test/",
                first=f"{year}-06-01", observed=f"{year}-06-01", state="awarded", revision=1,
                lines=[dict(entity=f, supplier=f, role=role, offer=v, amount=v if role == "winner" else None, lot="",
                            technical="مطابق", award_kind="ترسية كاملة") for f, role, v in lines])


NEW = [tender("1", "أمانة جدة", 2026, [("شركة القمة", "winner", 10000), ("شركة القمة", "bid", 10000), ("مؤسسة الفجر", "bid", 20000)]),
       tender("2", "أمانة الطائف", 2026, [("مؤسسة الفجر", "winner", 50000), ("شركة القمة", "bid", 60000)])]
OLD = [tender("3", "أمانة الطائف", 2025, [("شركة القمة", "winner", 30000), ("مؤسسة الفجر", "winner", 70000)]),
       tender("4", "أمانة جدة", 2025, [("شركة النخبة", "winner", 40000)])]


@pytest.fixture(scope="module")
def browser():
    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        b = pw.chromium.launch()
        yield b
        b.close()


@pytest.fixture
def page(browser):
    pg = browser.new_page(viewport=dict(width=390, height=844))
    errors = []
    pg.on("pageerror", lambda e: errors.append(str(e)))
    pg.set_content('<!doctype html><html dir="rtl"><body><main></main></body></html>')
    pg.add_style_tag(path=str(STATIC / "awards.css"))
    pg.add_script_tag(path=str(STATIC / "awards.js"))
    pg.evaluate("""([a,b])=>{window.fail=false;awardBook(document.querySelector('main'),{items:a,year:'2026',years:[['2025',2]]},
        async()=>{if(window.fail)throw Error('x');return {items:b}})}""", [NEW, OLD])
    yield pg
    assert errors == []
    pg.close()


def shown(pg):
    return [x.split()[-1] for x in pg.locator(".awnotice h3").all_inner_texts()]


def pick(pg, text):
    pg.focus("#awfirm")
    pg.wait_for_function("document.querySelector('.awload').textContent===''")
    pg.fill("#awfirm", text)
    pg.locator("#awfirms [role=option]").first.click()


def test_company_contracts_cover_all_years_and_show_only_its_share(page):
    pick(page, "القمه")                                             # بتهجئة مختلفة للتاء المربوطة
    assert shown(page) == ["1", "3"]
    assert page.locator(".awamount strong").all_inner_texts() == ["100.00", "300.00"]
    assert "400.00" in page.locator(".awstats").inner_text()
    assert "400.00" in page.locator(".awsum").inner_text()
    assert page.evaluate("document.querySelector('.awprofile').getBoundingClientRect().top") < 400
    page.click("[data-only='']")
    assert shown(page) == ["1", "2", "3"]
    page.click("[data-only='1']")
    page.locator("select[aria-label='الترتيب']").select_option("amount")
    assert shown(page) == ["3", "1"]


def test_company_contracts_can_be_limited_to_one_agency(page):
    pick(page, "القمة")
    page.locator(".awbreak summary").first.click()
    page.click("[data-ag='أمانة الطائف']")
    assert shown(page) == ["3"]
    assert "لدى أمانة الطائف" in page.locator(".awprofile h3").first.inner_text()
    page.click("[data-allag]")
    assert shown(page) == ["1", "3"]


def test_agency_contracts_list_every_winning_company(page):
    page.click("[data-tabid=agencies]")
    page.click(".awrows [data-key='أمانة الطائف']")
    page.wait_for_function("document.querySelectorAll('.awnotice').length===2")
    assert shown(page) == ["2", "3"]
    page.locator(".awbreak summary").click()
    assert page.locator(".awbreak tbody tr").all_inner_texts() == ["مؤسسة الفجر\t2\t1,200.00", "شركة القمة\t1\t300.00"]


def test_chosen_year_is_respected_and_failure_is_reported(page):
    page.evaluate("window.fail=true")
    page.focus("#awfirm")
    page.wait_for_function("document.querySelector('.awload').textContent.includes('تعذر')")
    assert page.locator("select[aria-label='السنة']").input_value() == ""
    page.evaluate("window.fail=false")
    page.locator("select[aria-label='السنة']").select_option("2025")
    page.wait_for_function("document.querySelector('.awload').textContent===''")
    pick(page, "القمة")
    assert shown(page) == ["3"]


def test_keyboard_selects_a_company(page):
    page.focus("#awfirm")
    page.wait_for_function("document.querySelector('.awload').textContent===''")
    page.keyboard.type("النخبة")
    page.keyboard.press("Enter")
    assert shown(page) == ["4"]
