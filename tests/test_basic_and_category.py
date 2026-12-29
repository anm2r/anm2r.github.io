"""مدة العقد وقيمة الكراسة من صفحة المنافسة، وفرز المنافسات حسب النشاط."""
from pathlib import Path

import pytest

from rased.etimad import ChallengeError, parse_basic_info
from rased.scoring import category

FIX = Path(__file__).parent / "fixtures"


def test_parse_basic_info_real_page():
    info = parse_basic_info((FIX / "basic_261139005857.html").read_text(encoding="utf-8"))
    assert info.contract_duration == "6 شهر"
    assert info.booklet_price == 200.0


def test_parse_basic_info_challenge():
    with pytest.raises(ChallengeError):
        parse_basic_info("<html><script>TSPD</script></html>")


@pytest.mark.parametrize("activity,name,expected", [
    ("مقاولات عامة للمباني (الانشاء، الإصلاح، الهدم، الترميم)", "أعمال التعديلات في مختبرات الفرع", "contracting"),
    ("مقاولات فرعية تخصصية (أنشطة التشييد المتخصصة)- إنشاءات عامة", "إعادة تأهيل شبكة المياه", "contracting"),
    ("التشغيل والصيانة والنظافة للمنشآت - التشغيل والصيانة", "صيانة ونظافة الكلية التقنية", "maintenance"),
    ("خدمات صيانة وإصلاح المركبات", "صيانة سيارات الفرع", "maintenance"),
    ("تجارة مواد البناء والأدوات الكهربائية والصحية", "توريد مواد كهربائية", "supply"),
    ("تجارة قطع الغيار الجديدة", "قطع غيار", "supply"),
    ("صُنع المنتجات الغذائية", "تأمين إعاشة", "supply"),
    ("تقنية المعلومات", "توريد وتوفير رخص استخدام برامج", "supply"),
    ("تقنية المعلومات", "تأمين سنترال احتياطي", "supply"),
    ("أنشطة الأمن و السلامة", "عقد توفير أعمال الحراسات الأمنية", "other"),
    ("خدمات النشر والطباعة والدعاية والاعلان والإنتاج الفني", "إعداد التقرير السنوي وبناء منظومة", "other"),
])
def test_category(activity, name, expected):
    assert category({"activity": activity, "name": name, "activities": []}) == expected


@pytest.mark.parametrize("aid,name,expected", [
    (202, "", "المقاولات"), (205, "", "المقاولات"), (111, "", "التجارة"),
    (208, "", "التشغيل والصيانة والنظافة للمنشآت"),     # رقمه يبدأ بـ2 لكنه يتبع 3 في اعتماد
    (302, "", "التشغيل والصيانة والنظافة للمنشآت"), (902, "", "الاتصالات وتقنية المعلومات"),
    (1911, "", "الخدمات الأخرى"), (0, "المقاولات", "المقاولات"), (None, None, "نشاط غير محدد")])
def test_main_activity_from_etimad_id(aid, name, expected):
    from rased.etimad import main_activity
    assert main_activity(aid, name) == expected


def test_primary_activity_wins_over_extra_activities():
    t = {"activity": "تجارة الأثاث المنزلي", "name": "أثاث", "activities": ["مقاولات عامة للمباني"]}
    assert category(t) == "supply"


def test_execution_duration_preferred_to_contract():
    row = '<li class="list-group-item"><div class="etd-item-title">{}</div><div class="etd-item-info">{}</div></li>'
    doc = row.format("مدة تنفيذ المشروع:", "90 يوم") + row.format("مدة العقد", "6 شهر")
    assert parse_basic_info(doc).contract_duration == "90 يوم"
