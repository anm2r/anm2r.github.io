"""تحليل ردود اعتماد الحقيقية المحفوظة من الخادم (28 نوفمبر 2026)."""
import json

import pytest

from rased.etimad import ChallengeError, normalize_item, parse_list, parse_relations
from rased.scoring import is_makkah

from .conftest import FIX


def test_classification_not_required_real_fixture():
    r = parse_relations((FIX / "relations_261139005857.html").read_text(encoding="utf-8"))
    assert r.classification == "غير مطلوب"
    assert r.class_required is False
    assert r.regions == ["المنطقة الشرقية"]
    assert r.cities == ["الدمام"]
    assert r.place_details == "المنطقة الشرقية - الدمام"
    assert r.inside_ksa is True
    assert r.activities[0].startswith("مقاولات عامة للمباني")
    assert r.has_supply_items is False


def test_classification_required_real_fixture():
    r = parse_relations((FIX / "relations_261139011835.html").read_text(encoding="utf-8"))
    assert r.classification == "قطاع التشييد والبناء"
    assert r.class_required is True
    assert r.regions == ["منطقة المدينة المنورة"]
    assert r.cities == ["ينبع"]


def test_second_required_fixture_parses():
    r = parse_relations((FIX / "relations_261139011555.html").read_text(encoding="utf-8"))
    assert r.class_required is True and r.classification


def test_list_real_fixture():
    items, total = parse_list(json.loads((FIX / "list_page1.json").read_text(encoding="utf-8")))
    assert total and total > 1000
    n = normalize_item(items[0])
    assert n["ref"] and n["id_str"] and n["name"] and n["deadline"]


def test_challenge_page_detected():
    page = '<html><script>window["bobcmn"] = "1011"; /TSPD/ </script></html>'
    with pytest.raises(ChallengeError):
        parse_list(page)
    with pytest.raises(ChallengeError):
        parse_relations(page)


def test_makkah_detection():
    assert is_makkah({"regions": ["منطقة مكة المكرمة"]})
    assert not is_makkah({"regions": ["المنطقة الشرقية"], "place_details": "المنطقة الشرقية - الدمام"})
