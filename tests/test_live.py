"""اختبار حي: جلب منافسة حقيقية من اعتماد وقراءة تصنيفها. شغّله على الخادم: RASED_LIVE=1 pytest -m live"""
import asyncio

import pytest

from rased.etimad import EtimadSource, normalize_item


@pytest.mark.live
def test_fetch_real_tender_and_classification():
    async def go():
        async with EtimadSource() as src:
            items, total = await src.list_page(1, 24)
            assert items and total
            it = normalize_item(next((i for i in items if "مقاولات" in (i.get("tenderActivityName") or "")), items[0]))
            rel = await src.relations(it["id_str"])
            again = await src.by_ref(it["ref"])
            return it, rel, again
    it, rel, again = asyncio.run(go())
    assert it["ref"] and it["deadline"]
    assert rel.classification                       # «غير مطلوب» أو اسم المجال
    assert rel.class_required in (True, False)
    assert rel.regions or rel.place_details
    assert again and again["referenceNumber"] == it["ref"]
