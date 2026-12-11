from datetime import date, datetime, timedelta

from rased import markets
from rased.db import connect
from rased.timeutil import TZ


def test_market_identity_expiry_and_mobile_alerts():
    con = connect(":memory:")
    now = datetime(2026, 12, 11, 12, tzinfo=TZ)
    end = now.date() + timedelta(days=2)
    def offer(key, title, desc=""):
        return markets.Offer(key, title, "جدة", "https://saqf.sa/opportunities", end, "آخر موعد", desc)
    initial = offer("AAAA0001", "أعمال بناء")
    new = offer("AAAA0002", "ترميم واجهة مركز الخدمات", "أعمال معالجة الشروخ وتجديد الدهان الخارجي في واجهة مركز الخدمات")
    another = offer("AAAA0003", "أعمال بناء")
    markets.apply_scan(con, "saqf", [initial], now)
    markets.apply_scan(con, "baten", [], now)
    assert not con.execute("SELECT 1 FROM market_alerts WHERE pending=1").fetchone()
    markets.apply_scan(con, "saqf", [new, new, initial, another], now)
    markets.apply_scan(con, "baten", [offer("BBBB0001", new.title, new.description)], now)
    assert len(markets.snapshot(con, now)["items"]) == 3
    assert len(max(markets.snapshot(con, now)["items"], key=lambda i: len(i["sources"]))["sources"]) == 2
    class Phone:
        calls = []
        def short_alert(self, settings, title, body, url, tag):
            assert settings["alert_email_when_no_push"] is False
            self.calls.append((title,url,tag))
            return ["ntfy"]
    phone = Phone()
    for _ in range(2):
        markets.apply_scan(con, "saqf", [new, initial, another], now)
        markets.send_new(con, {}, phone, "https://example.com", now)
    assert len(phone.calls) == 1 and "(2)" in phone.calls[0][0]
    assert markets.snapshot(con, now + timedelta(days=3))["items"] == []


def test_dates_and_closed_auctions():
    assert markets.arabic_date("٢٤ ديسمبر ٢٠٢٦") == date(2026, 12, 24)
    assert not markets.is_open("muqawil", markets.Offer("1", "مشروع", "", "", None, "موعد الترسية"), date.today())


def test_public_feed_preserves_verification_time_and_refuses_stale_data():
    import asyncio
    import httpx
    import pytest
    con = connect(":memory:")
    now = datetime(2026, 12, 11, 12, tzinfo=TZ)
    at = now - timedelta(hours=1)
    data = {"checked": at.isoformat(), "items": [
        {"key": "12345678-1234-1234-1234-123456789012", "title": "إنشاء مبنى", "city": "جدة", "end": "2026-12-20"}]}
    async def replay():
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(200, json=data))) as client:
            await markets.cached_muqawil(client, con, now)
            await markets.cached_muqawil(client, con, now)
            with pytest.raises(ValueError):
                await markets.cached_muqawil(client, con, now + timedelta(days=3))
    asyncio.run(replay())
    result = markets.snapshot(con, now)
    assert len(result["items"]) == 1
    assert result["sources"][0]["checked"] == at.isoformat()
    assert result["sources"][0]["via_local"]
