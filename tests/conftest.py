from __future__ import annotations

import os
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from rased import timeutil  # noqa: E402
from rased.config import Infra  # noqa: E402
from rased.db import connect  # noqa: E402
from rased.etimad import Relations, Source  # noqa: E402

FIX = Path(__file__).parent / "fixtures"


def pytest_configure(config):
    config.addinivalue_line("markers", "live: يتصل باعتماد الحقيقي (RASED_LIVE=1)")
    config.addinivalue_line("markers", "e2e: يشغل الخادم ومتصفح Chromium بمحاكاة جوال")


def pytest_collection_modifyitems(config, items):
    for it in items:
        if "live" in it.keywords and os.environ.get("RASED_LIVE") != "1":
            it.add_marker(pytest.mark.skip(reason="اختبار حي — شغّل مع RASED_LIVE=1"))


def T(y, mo, d, h=0, mi=0) -> datetime:
    return datetime(y, mo, d, h, mi, tzinfo=timeutil.TZ)


class Clock:
    def __init__(self, t: datetime):
        self.t = t

    def __call__(self):
        return self.t

    def set(self, t):
        self.t = t


def item(ref, name="أعمال صيانة وترميم مبنى المدرسة", activity="مقاولات عامة للمباني (الانشاء، الإصلاح، الهدم، الترميم)",
         published: datetime | None = None, deadline: datetime | None = None, agency="أمانة العاصمة المقدسة"):
    published = published or T(2026, 11, 27, 9)
    deadline = deadline or (published + timedelta(days=20))
    return {
        "tenderId": int(ref[-6:]), "referenceNumber": ref, "tenderName": name, "agencyName": agency,
        "branchName": "إدارة المشتريات", "tenderIdString": f"ID{ref}==", "tenderTypeName": "منافسة عامة",
        "tenderActivityName": activity, "condetionalBookletPrice": 500.0,
        "submitionDate": published.replace(tzinfo=None).isoformat(),
        "lastEnqueriesDate": (deadline - timedelta(days=5)).replace(tzinfo=None).isoformat(),
        "lastOfferPresentationDate": deadline.replace(tzinfo=None).isoformat(),
        "offersOpeningDate": (deadline + timedelta(days=1)).replace(tzinfo=None).isoformat(),
    }


def rel(region="منطقة مكة المكرمة", city="مكة المكرمة", classification="غير مطلوب"):
    return Relations(classification=classification, class_required=classification != "غير مطلوب",
                     regions=[region], cities=[city], place_details=f"{region} - {city}", inside_ksa=True,
                     activities=["مقاولات عامة للمباني (الانشاء، الإصلاح، الهدم، الترميم)"])


class FakeSource(Source):
    """مصدر وهمي: قائمة مرتبة من الأحدث، وتفاصيل لكل منافسة، ويمكن جعله يتعذر."""

    def __init__(self, items: list[dict], rels: dict[str, Relations] | None = None, fail: bool = False):
        self.items = sorted(items, key=lambda x: x["submitionDate"], reverse=True)
        self.rels = rels or {}
        self.fail = fail
        self.pages_requested = 0
        self.detail_calls = 0

    async def list_page(self, page, size):
        if self.fail:
            raise ConnectionError("اعتماد لا يستجيب")
        self.pages_requested += 1
        return self.items[(page - 1) * size: page * size], len(self.items)

    async def by_ref(self, ref):
        return next((i for i in self.items if i["referenceNumber"] == ref), None)

    async def relations(self, id_str):
        self.detail_calls += 1
        ref = id_str[2:-2]
        return self.rels.get(ref) or rel()


class FakeNotifier:
    def __init__(self):
        self.emails: list[dict] = []
        self.alerts: list[dict] = []
        self.notices: list[dict] = []
        self.mode_push = False

    def email(self, s, subject, html, text=""):
        if not s.get("email_to"):
            raise RuntimeError("لا مستلم")
        self.emails.append({"subject": subject, "html": html, "text": text, "to": s["email_to"]})
        return "id"

    def short_alert(self, s, title, body, url, tag):
        self.alerts.append({"title": title, "body": body, "url": url, "tag": tag})
        return ["push" if s["channel_mode"] == "email_push" else "email"]

    def push_report_notice(self, s, title, body, url):
        if s["channel_mode"] != "email_push":
            return []
        self.notices.append({"title": title, "body": body, "url": url})
        return ["push"]


@pytest.fixture
def infra(tmp_path):
    return Infra(data_dir=tmp_path / "data", secrets_dir=tmp_path / "secrets", public_url="https://rased.example")


@pytest.fixture
def con(infra):
    c = connect(infra.db_path)
    from rased import settings
    settings.update(c, {"email_to": "owner@example.com", "page_size": 5})
    return c


@pytest.fixture
def notifier():
    return FakeNotifier()
