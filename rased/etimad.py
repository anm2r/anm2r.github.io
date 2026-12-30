"""الوصول إلى منصة اعتماد وقراءة المنافسات وتفاصيلها (التصنيف ومكان التنفيذ).

اعتماد يحمي صفحاته بتحدٍّ برمجي (F5 TSPD) يرد على الطلبات المباشرة بصفحة JavaScript بدل
البيانات؛ لذلك تبدأ الجلسة بطلب HTTP مباشر وتنتقل تلقائيًا إلى متصفح Chromium (Playwright)
عند ظهور التحدي، ثم تُنفَّذ كل الطلبات من داخل صفحة المتصفح نفسها.
"""
from __future__ import annotations

import asyncio
import html as htmllib
import json
import logging
import re
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path

log = logging.getLogger("rased.etimad")

BASE = "https://tenders.etimad.sa"
LIST_PAGE = "/Tender/AllTendersForVisitor"
LIST_API = "/Tender/AllSupplierTendersForVisitorAsync"
RELATIONS = "/Tender/GetRelationsDetailsViewComponenet?tenderIdStr="
DATES = "/Tender/GetTenderDatesViewComponenet?tenderIdStr="
UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/138.0.0.0 Safari/537.36")


# أرقام المناطق في بحث اعتماد (/Tender/GetAreasAsync)
AREAS = {1: "منطقة الرياض", 2: "منطقة مكة المكرمة", 3: "منطقة المدينة المنورة", 4: "منطقة القصيم",
         5: "المنطقة الشرقية", 6: "منطقة عسير", 7: "منطقة تبوك", 8: "منطقة حائل", 9: "منطقة الحدود الشمالية",
         10: "منطقة جازان", 11: "منطقة نجران", 12: "منطقة الباحة", 13: "منطقة الجوف"}


# الأنشطة الرئيسية في اعتماد (/Tender/GetMainActivitiesAsync). رقم نشاط المنافسة (tenderActivityId)
# يبدأ برقم نشاطه الرئيسي: 202 و205 ← 2 «المقاولات»، 111 ← 1 «التجارة»، 1911 ← 19 «الخدمات الأخرى».
MAIN_ACTIVITIES = {1: "التجارة", 2: "المقاولات", 3: "التشغيل والصيانة والنظافة للمنشآت", 4: "العقارات والأراضي",
                   5: "الصناعة والتعدين والتدوير", 6: "الغاز والمياه والطاقة", 7: "المناجم والبترول والمحاجر",
                   8: "الإعلام والنشر والتوزيع", 9: "الاتصالات وتقنية المعلومات", 10: "الزراعة والصيد",
                   11: "الرعاية الصحية والنقاهة", 12: "التعليم والتدريب", 13: "التوظيف والاستقدام",
                   14: "الأمن والسلامة", 15: "النقل والبريد والتخزين", 16: "المهن الاستشارية",
                   17: "السياحة والمطاعم والفنادق وتنظيم المعارض", 18: "المالية والتمويل والتأمين",
                   19: "الخدمات الأخرى"}


# ربط كل نشاط فرعي بنشاطه الرئيسي كما في اعتماد (/Tender/GetSubActivitiesAsync?mainAcivityId=N)،
# فرقم النشاط وحده لا يكفي: 208 «التشغيل والصيانة والنظافة للمنشآت - التشغيل والصيانة» يتبع 3 لا 2.
_SUB_TO_MAIN = {int(k): v["main"] for k, v in
                json.loads((Path(__file__).with_name("activities.json")).read_text(encoding="utf-8")).items()}


def main_activity(activity_id, activity_name: str | None = None) -> str:
    try:
        aid = int(activity_id)
    except (TypeError, ValueError):
        aid = 0
    if aid in MAIN_ACTIVITIES:                 # أحيانًا يأتي رقم النشاط الرئيسي نفسه
        return MAIN_ACTIVITIES[aid]
    if aid in _SUB_TO_MAIN:
        return MAIN_ACTIVITIES[_SUB_TO_MAIN[aid]]
    name = re.sub(r"\s+", " ", activity_name or "").strip()
    for main in MAIN_ACTIVITIES.values():      # مثل tenderActivityId=0 واسمه «المقاولات»
        if name == main:
            return main
    if aid >= 100 and aid // 100 in MAIN_ACTIVITIES:   # نشاط فرعي جديد غير مدرج: التقريب بالبادئة
        return MAIN_ACTIVITIES[aid // 100]
    return "نشاط غير محدد"


def details_url(id_str: str) -> str:
    return f"{BASE}/Tender/DetailsForVisitor?STenderId={urllib.parse.quote(id_str, safe='')}"


class EtimadError(RuntimeError):
    pass


class ChallengeError(EtimadError):
    """ردّ اعتماد بصفحة التحدي بدل البيانات."""


# ================================================================ التحليل (دوال نقية)

@dataclass
class Relations:
    classification: str | None = None      # «غير مطلوب» أو اسم المجال
    class_required: bool | None = None
    regions: list[str] = field(default_factory=list)
    cities: list[str] = field(default_factory=list)
    place_details: str | None = None
    inside_ksa: bool | None = None
    activities: list[str] = field(default_factory=list)
    has_supply_items: bool | None = None


def _text(fragment: str) -> str:
    t = re.sub(r"<[^>]+>", " ", fragment)
    return re.sub(r"\s+", " ", htmllib.unescape(t)).strip()


def _segments(doc: str) -> list[tuple[str, str]]:
    """يقسم المكوّن إلى أزواج (العنوان، محتوى القيمة HTML)."""
    out = []
    parts = re.split(r'<li class="list-group-item">', doc)
    for p in parts[1:]:
        m = re.search(r'etd-item-title">(.*?)</div>', p, re.S)
        if not m:
            continue
        title = _text(m.group(1))
        rest = p[m.end():]
        out.append((title, rest))
    return out


def parse_relations(raw_html: str) -> Relations:
    if "etd-item-title" not in raw_html:
        if "TSPD" in raw_html or "bobcmn" in raw_html:
            raise ChallengeError("صفحة التحدي بدل تفاصيل المنافسة")
        raise EtimadError("تعذر العثور على قسم التصنيف ومكان التنفيذ")
    doc = htmllib.unescape(raw_html)
    rel = Relations()
    for title, body in _segments(doc):
        t = re.sub(r"\s+", " ", title)
        if t == "مجال التصنيف":
            spans = re.findall(r"<span[^>]*>(.*?)</span>", body, re.S)
            vals = [_text(s) for s in spans if _text(s)]
            if not vals:
                vals = [_text(body.split("</li>")[0])]
            val = "، ".join(dict.fromkeys(v for v in vals if v))
            rel.classification = val or None
            if val:
                rel.class_required = not ("غير مطلوب" in val or val in ("لا يوجد", "لا"))
        elif t == "مكان التنفيذ":
            body = body.split('<li class="list-group-item">')[0]
            first_span = re.search(r"<span[^>]*>(.*?)</span>", body, re.S)
            if first_span:
                rel.inside_ksa = "داخل المملكة" in _text(first_span.group(1))
            cities = []
            for ul in re.findall(r"<ul>(.*?)</ul>", body, re.S):
                cities += [_text(c) for c in re.findall(r"<li[^>]*>(.*?)</li>", ul, re.S)]
            no_ul = re.sub(r"<ul>.*?</ul>", "", body, flags=re.S)
            regions = []
            for ol in re.findall(r"<ol>(.*?)</ol>", no_ul, re.S):
                for li in re.findall(r"<li[^>]*>(.*?)(?=<div|</li>)", ol, re.S):
                    v = _text(li)
                    if v:
                        regions.append(v)
            rel.regions = list(dict.fromkeys(regions))
            rel.cities = list(dict.fromkeys(c for c in cities if c))
        elif t == "التفاصيل" and rel.place_details is None:
            sp = re.search(r"<span[^>]*>(.*?)</span>", body, re.S)
            rel.place_details = _text(sp.group(1)) if sp else None
        elif t == "نشاط المنافسة":
            ol = re.search(r"<ol>(.*?)</ol>", body, re.S)
            if ol:
                rel.activities = [_text(x) for x in re.findall(r"<li[^>]*>(.*?)</li>", ol.group(1), re.S) if _text(x)]
        elif t.startswith("تشمل المنافسة على بنود توريد"):
            sp = re.search(r"<span[^>]*>(.*?)</span>", body, re.S)
            if sp:
                rel.has_supply_items = _text(sp.group(1)) == "نعم"
    if rel.classification is None:
        raise EtimadError("لم يُعثر على حقل «مجال التصنيف»")
    return rel


@dataclass
class BasicInfo:
    """من «المعلومات الأساسية» في صفحة المنافسة."""
    contract_duration: str | None = None    # مثل «6 شهر» أو «3 سنة»
    booklet_price: float | None = None      # «قيمة وثائق المنافسة»


def parse_basic_info(raw_html: str) -> BasicInfo:
    if "etd-item-title" not in raw_html:
        if "TSPD" in raw_html or "bobcmn" in raw_html:
            raise ChallengeError("صفحة التحدي بدل صفحة المنافسة")
        raise EtimadError("تعذر العثور على المعلومات الأساسية")
    doc = htmllib.unescape(raw_html)
    info = BasicInfo()
    found = False
    for title, body in _segments(doc):
        t = re.sub(r"\s+", " ", title)
        val_m = re.search(r'etd-item-info">(.*?)</div>', body, re.S)
        val = _text(val_m.group(1)) if val_m else ""
        if t.rstrip(" :：") in ("مدة العقد", "مدة التنفيذ", "مدة تنفيذ العقد", "مدة تنفيذ المشروع", "مدة تنفيذ المنافسة"):
            found = True
            if val and (not info.contract_duration or "تنفيذ" in t):
                info.contract_duration = val
        elif t == "قيمة وثائق المنافسة":
            m = re.search(r"\d[\d,]*(?:\.\d+)?", val)
            if m:
                info.booklet_price = float(m.group(0).replace(",", ""))
    if not found and info.booklet_price is None:
        raise EtimadError("لم يُعثر على «مدة العقد» في صفحة المنافسة")
    return info


def parse_list(payload: dict | str) -> tuple[list[dict], int | None]:
    if isinstance(payload, str):
        s = payload.lstrip()
        if not s.startswith("{"):
            if "TSPD" in s or "bobcmn" in s or s.startswith("<"):
                raise ChallengeError("صفحة التحدي بدل قائمة المنافسات")
            raise EtimadError("رد غير متوقع من قائمة المنافسات")
        payload = json.loads(s)
    if "data" not in payload:
        raise EtimadError("رد القائمة بلا حقل data")
    return payload["data"] or [], payload.get("totalCount")


def normalize_item(it: dict) -> dict:
    """تحويل عنصر القائمة إلى الحقول التي نحفظها."""
    clean = lambda s: re.sub(r"\s+", " ", s).strip() if isinstance(s, str) else s  # noqa: E731
    return {
        "ref": str(it.get("referenceNumber") or "").strip(),
        "tender_id": it.get("tenderId"),
        "id_str": it.get("tenderIdString"),
        "name": clean(it.get("tenderName")),
        "agency": clean(it.get("agencyName")),
        "branch": clean(it.get("branchName")),
        "activity": clean(it.get("tenderActivityName")),
        "ttype": clean(it.get("tenderTypeName")),
        "booklet_price": it.get("condetionalBookletPrice"),
        "published_at": it.get("submitionDate"),
        "last_enquiry": it.get("lastEnqueriesDate"),
        "deadline": it.get("lastOfferPresentationDate"),
        "opening": it.get("offersOpeningDate"),
    }


# ================================================================ المصادر

class Source:
    """واجهة مصدر البيانات (الحقيقي أو الوهمي في الاختبارات)."""
    used_browser = False

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        await self.close()

    async def close(self):
        pass

    async def list_page(self, page: int, size: int) -> tuple[list[dict], int | None]:
        raise NotImplementedError

    async def by_ref(self, ref: str) -> dict | None:
        raise NotImplementedError

    async def relations(self, id_str: str) -> Relations:
        raise NotImplementedError

    async def basic_info(self, id_str: str) -> BasicInfo | None:
        """مدة العقد وقيمة الكراسة؛ المصدر الذي لا يدعمها يعيد None."""
        return None

    async def active_page(self, area_ids: list[int], page: int, size: int) -> tuple[list[dict], int | None]:
        """المنافسات النشطة في مناطق محددة؛ المصدر الذي لا يدعمها يعيد قائمة فارغة."""
        return [], 0

    async def relations_many(self, id_strs: list[str], concurrency: int = 4) -> dict[str, Relations | Exception]:
        sem = asyncio.Semaphore(concurrency)
        out: dict[str, Relations | Exception] = {}

        async def one(s):
            async with sem:
                try:
                    out[s] = await self.relations(s)
                except Exception as e:  # noqa: BLE001 — نسجل الخطأ لكل منافسة على حدة
                    out[s] = e
        await asyncio.gather(*(one(s) for s in id_strs))
        return out


class EtimadSource(Source):
    """HTTP مباشر أولًا ثم متصفح Chromium عند الحاجة."""

    def __init__(self, force_browser: bool = False, timeout: float = 20.0, concurrency: int = 1,
                 delay: float = 1.0):
        self.force_browser = force_browser
        self.timeout = timeout
        self.delay = delay
        self.min_delay = delay
        self.retry_400 = True        # جمع الأرشيف يوقفها: خطأ 400 هناك ثابت، وإعادته 4 مرات تضيع دقيقة
        self._ok_streak = 0
        self._pace = asyncio.Semaphore(concurrency)
        self._http_broken = False
        self._http = None
        self._pw = None
        self._browser = None
        self._page = None
        self._lock = asyncio.Lock()

    # ---------- HTTP
    async def _http_get(self, path: str, ajax: bool = True) -> str:
        import httpx
        if self._http is None:
            self._http = httpx.AsyncClient(base_url=BASE, timeout=self.timeout, follow_redirects=True,
                                           headers={"User-Agent": UA, "Accept-Language": "ar-SA,ar;q=0.9"})
        headers = {"X-Requested-With": "XMLHttpRequest"} if ajax else {}
        r = await self._http.get(path, headers=headers)
        r.raise_for_status()
        if "bobcmn" in r.text[:4000] or "/TSPD/" in r.text[:4000]:
            raise ChallengeError("challenge")
        return r.text

    # ---------- المتصفح
    async def _ensure_browser(self):
        async with self._lock:
            if self._page is not None:
                return
            from playwright.async_api import async_playwright
            log.info("تشغيل Chromium لتجاوز صفحة التحقق في اعتماد")
            self._pw = await async_playwright().start()
            self._browser = await self._pw.chromium.launch(
                headless=True, args=["--no-sandbox", "--disable-dev-shm-usage", "--disable-gpu"])
            ctx = await self._browser.new_context(locale="ar-SA", user_agent=UA,
                                                  timezone_id="Asia/Riyadh")
            # لا حاجة لتحميل الصور والخطوط
            await ctx.route("**/*", lambda route: route.abort()
                            if route.request.resource_type in ("image", "font", "media") else route.continue_())
            self._page = await ctx.new_page()
            # domcontentloaded لا networkidle: صفحة اعتماد تبقي اتصالات مفتوحة فلا «تهدأ» الشبكة أحيانًا
            # (ظهر ذلك على خوادم GitHub: تجاوز 90 ثانية). ما يلزمنا هو كعكة الجلسة بعد صفحة التحقق.
            await self._page.goto(BASE + LIST_PAGE, wait_until="domcontentloaded", timeout=self.timeout * 4000)
            await self._page.wait_for_timeout(3000)
            self.used_browser = True

    async def _browser_get(self, path: str) -> str:
        # كل عملية في المتصفح بحد زمني؛ evaluate في Playwright بلا حد افتراضي فقد يتعلّق للأبد
        limit = self.timeout * 3
        await asyncio.wait_for(self._ensure_browser(), timeout=self.timeout * 6)
        res = await asyncio.wait_for(self._page.evaluate(
            """async (u) => { const r = await fetch(u, {headers: {'X-Requested-With':'XMLHttpRequest'}});
                              return {s: r.status, b: await r.text()}; }""", path), timeout=limit)
        if res["s"] >= 400:
            raise EtimadError(f"HTTP {res['s']} من اعتماد")
        if "bobcmn" in res["b"][:4000]:
            # انتهت صلاحية الجلسة: إعادة تحميل الصفحة مرة واحدة
            await self._page.goto(BASE + LIST_PAGE, wait_until="domcontentloaded", timeout=self.timeout * 4000)
            await self._page.wait_for_timeout(3000)
            res = await asyncio.wait_for(self._page.evaluate(
                "async (u) => (await fetch(u, {headers: {'X-Requested-With':'XMLHttpRequest'}})).text()", path),
                timeout=limit)
            if "bobcmn" in res[:4000]:
                raise ChallengeError("تعذر تجاوز التحقق حتى بالمتصفح")
            return res
        return res["b"]

    async def get(self, path: str) -> str:
        async with self._pace:
            await asyncio.sleep(self.delay)          # تهذيب الطلبات حتى لا نثقل على اعتماد
            out = await self._get(path)
            self._ok_streak += 1
            if self._ok_streak >= 15:                # تسريع تدريجي بعد نجاحات متتالية
                self._ok_streak = 0
                self.delay = max(self.min_delay, self.delay * 0.8)
            return out

    async def _get(self, path: str) -> str:
        """HTTP مباشر؛ عند صفحة التحقق ينتقل إلى المتصفح لبقية الجلسة. عند تحديد المعدل
        (403/429/503) أو انقطاع الشبكة يتراجع ويعيد المحاولة بفواصل متزايدة."""
        import httpx
        last: Exception | None = None
        for attempt in range(4):
            if attempt:
                await asyncio.sleep(min(30.0, 4.0 * 2 ** attempt))       # 8، 16، 30 ثانية
            browser = self.force_browser or self._http_broken
            try:
                return await (self._browser_get(path) if browser else self._http_get(path))
            except ChallengeError as e:
                last = e
                if not browser:
                    log.info("اعتماد طلب التحقق — المتابعة عبر المتصفح لبقية الجولة")
                    self._http_broken = True
            except httpx.HTTPStatusError as e:
                code = e.response.status_code
                last = EtimadError(f"HTTP {code}")
                if code in (403, 429, 503):
                    self._ok_streak = 0
                    self.delay = min(8.0, self.delay * 2)              # اعتماد يحدّ المعدل: نبطئ
                    ra = e.response.headers.get("retry-after", "")
                    if ra.isdigit():
                        await asyncio.sleep(min(60, int(ra)))
                log.warning("اعتماد رد HTTP %s (محاولة %s) — تراجع، الفاصل الآن %.1f ث", code, attempt + 1, self.delay)
            except Exception as e:  # noqa: BLE001
                last = e
                if any(f"HTTP {c}" in str(e) for c in (403, 429, 503)):   # الحد نفسه عبر المتصفح
                    self._ok_streak = 0
                    self.delay = min(8.0, self.delay * 2)
                log.warning("طلب اعتماد تعذر (محاولة %s): %s", attempt + 1, str(e)[:120] or type(e).__name__)
                if not self.retry_400 and attempt and "HTTP 400" in str(e):
                    break                                            # أُعيد مرة واحدة للتأكد
        raise EtimadError(f"تعذر جلب {path.split('?')[0]}: {last}")

    async def list_page(self, page: int, size: int):
        q = urllib.parse.urlencode({"PageSize": size, "PageNumber": page})
        return parse_list(await self.get(f"{LIST_API}?{q}"))

    async def active_page(self, area_ids: list[int], page: int, size: int):
        """المنافسات النشطة (مرحلة تقديم العروض) في مناطق محددة، بغض النظر عن تاريخ نشرها.
        TenderCategory=2 هي «المنافسات النشطة (تقديم العروض)» في بحث اعتماد، وPublishDateId=1 «في أي وقت»."""
        q = urllib.parse.urlencode({"TenderAreasIdString": ",".join(map(str, area_ids)), "TenderCategory": 2,
                                    "PublishDateId": 1, "IsSearch": "true", "PageSize": size, "PageNumber": page})
        return parse_list(await self.get(f"{LIST_API}?{q}"))

    async def by_ref(self, ref: str):
        q = urllib.parse.urlencode({"PageSize": 5, "PageNumber": 1, "ReferenceNumber": ref})
        items, _ = parse_list(await self.get(f"{LIST_API}?{q}"))
        for it in items:
            if str(it.get("referenceNumber")) == str(ref):
                return it
        return None

    async def relations(self, id_str: str) -> Relations:
        return parse_relations(await self.get(RELATIONS + urllib.parse.quote(id_str, safe="")))

    async def basic_info(self, id_str: str) -> BasicInfo:
        path = details_url(id_str)[len(BASE):]
        return parse_basic_info(await self.get(path))

    async def close(self):
        if self._http is not None:
            await self._http.aclose()
        if self._browser is not None:
            await self._browser.close()
        if self._pw is not None:
            await self._pw.stop()
