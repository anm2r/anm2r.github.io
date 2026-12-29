"""Read the public contractor marketplaces and keep their identities separate from Etimad."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
import hashlib
import logging
import re
import ssl
from urllib.parse import parse_qs, urljoin, urlsplit

from bs4 import BeautifulSoup
import httpx

from . import timeutil
from .db import kv_get, kv_set

log = logging.getLogger(__name__)
SOURCES = {
    "muqawil": ("مقاول", "https://muqawil.org/ar/market/list"),
    "baten": ("باطن", "https://www.batengate.com/"),
    "furs": ("فُرَص", "https://furs.sa/ar/projects"),
    "saqf": ("سقف", "https://saqf.sa/opportunities"),
    "contractor": ("مركز المقاول", "https://contractor.sa/tenders"),
}
MONTH = re.compile(r"(\d{1,2})\s+(" + "|".join(timeutil.AR_MONTHS) + r")\s+(\d{4})")
CONTACT = re.compile(r"[\w.+-]+@[\w.-]+\.\w+|(?<!\d)(?:(?:\+?966|00966)\s*|0)5(?:[\s-]*\d){8}(?!\d)")


def arabic_date(text):
    m = MONTH.search(text)
    if m:
        return date(int(m[3]), timeutil.AR_MONTHS.index(m[2]) + 1, int(m[1]))
    return None


def clean(text):
    return CONTACT.sub("", " ".join(text.split())).strip()


@dataclass(frozen=True)
class Offer:
    key: str
    title: str
    city: str
    url: str
    end: date | None
    kind: str
    description: str = ""


def linked(source, a, segment, **fields):
    url = urlsplit(urljoin(SOURCES[source][1], a["href"]))
    if url.scheme != "https" or url.hostname != urlsplit(SOURCES[source][1]).hostname:
        raise ValueError("Unexpected project host")
    path = url.path.rstrip("/")
    key = path.rsplit("/", 1)[-1]
    if segment not in path or not re.fullmatch(r"[A-Za-z0-9-]{8,80}", key):
        raise ValueError("Unexpected project URL")
    return Offer(key, clean(a.get_text(" ", strip=True)), url=f"https://{url.netloc}{path}", **fields)


def parse_page(source, soup, today):
    """Return observed listings, including expired IDs, separately from currently open offers."""
    items = []
    if source == "muqawil":
        for card in soup.select(".profile__projects__cards__card"):
            a = card.select_one('a[href*="/market/projects/"]')
            words = list(card.stripped_strings)
            end = None
            timer = card.select_one(".js-proposal-deadline-popover")
            m = re.search(r"(\d+)\s*يوم متبقي", timer.get_text(" ", strip=True)) if timer else None
            if m:
                end = today + timedelta(days=int(m[1]))
            city = words[words.index("النشاط") - 1] if "النشاط" in words and "المكان" in words else ""
            items.append(linked(source, a, "/market/projects/", city=city, end=end, kind="موعد الترسية التقريبي"))
    elif source == "contractor":
        for a in soup.select('a[href*="/project-requests/"]'):
            parts = list(a.stripped_strings)
            if "مدة استقبال العروض:" not in parts:
                continue
            remaining = parts[parts.index("مدة استقبال العروض:") + 1]
            days = re.search(r"(\d+)\s*(?:أيام|يوم)", remaining)
            count = int(days[1]) if days else 2 if "يومان" in remaining else 1 if "يوم " in remaining else 0
            item = linked(source, a, "/project-requests/", city=parts[1].partition(":")[2].strip(),
                          end=today + timedelta(days=count), kind="موعد الإغلاق التقريبي")
            items.append(replace(item, title=clean(parts[0])))
    elif source == "baten":
        for a in soup.select('a[href*="/qoutationsreq/"]'):
            if "تقديم عرض" in a.get_text(" ", strip=True):
                continue
            for card in a.parents:
                words = list(card.stripped_strings)
                if len(words) > 24:
                    raise ValueError("Missing quotation deadline")
                if any("آخر موعد" in w for w in words):
                    break
            ix = next(i for i, w in enumerate(words) if "آخر موعد" in w)
            title = a.get_text(" ", strip=True)
            items.append(linked(source, a, "/qoutationsreq/", city=words[words.index(title)+1],
                                end=arabic_date(words[ix-1]), kind="آخر موعد لاستلام الأسعار"))
    elif source == "furs":
        for a in soup.select('article h3 a[href*="/ar/projects/"]'):
            card = a.find_parent("article")
            city_icon = card.select_one(".lucide-map-pin")
            if "مفتوح" not in list(card.stripped_strings):
                continue
            items.append(linked(source, a, "/ar/projects/", city=city_icon.parent.get_text(strip=True) if city_icon else "",
                                end=None, kind="الموعد غير معلن", description=card.p.get_text(strip=True) if card.p else ""))
    elif source == "saqf":
        for card in soup.select("article"):
            code, title = card.select_one("code"), card.select_one("h3")
            if not code or not title:
                continue
            key = code.get_text(strip=True).lstrip("#")
            if not re.fullmatch(r"[0-9A-Fa-f]{8,}", key):
                raise ValueError("Unknown request reference")
            words = list(card.stripped_strings)
            times = card.select("time[datetime]")
            end = date.fromisoformat(times[-1]["datetime"][:10]) if "يُغلق" in words and times else None
            pos = words.index(title.get_text(strip=True))
            items.append(Offer(key, clean(words[pos]), clean(words[pos+3]), SOURCES[source][1], end,
                               "آخر موعد للتقديم", words[pos+1]))
    if not items and not (source == "furs" and soup.select_one("article h3 a")) and not any(s in soup.get_text(" ", strip=True) for s in
                             ("لا توجد مشاريع", "لا توجد فرص", "لا توجد طلبات", "0 مناقصة", "عرض 0 نتائج", "لا توجد مناقصات")):
        raise ValueError("Unrecognized listing page")
    return items


async def contractor_page(today):
    from playwright.async_api import async_playwright
    async with async_playwright() as pw:
        browser = await pw.chromium.launch()
        try:
            page = await browser.new_page(locale="ar-SA")
            await page.goto(SOURCES["contractor"][1], wait_until="domcontentloaded")
            # The server initially renders an older search index. Wait for the live open filter.
            await page.get_by_role("button", name=re.compile(r"الحالة\s*متاحة")).wait_for()
            await page.locator('a[href*="/project-requests/"]').filter(
                has_text="مدة استقبال العروض").first.or_(page.get_by_text("لا توجد مناقصات", exact=False)).first.wait_for()
            html = await page.content()
            return parse_page("contractor", BeautifulSoup(html, "html.parser"), today)
        finally:
            await browser.close()


async def furs_deadline(client, item):
    response = await client.get(item.url)
    response.raise_for_status()
    detail = BeautifulSoup(response.content.decode("utf-8-sig"), "html.parser")
    if not detail.find("h1"):
        raise ValueError("Missing project detail")
    label = detail.find(string=lambda t: t and t.strip() == "الموعد النهائي")
    if label:
        end = arabic_date(label.parent.get_text(" ", strip=True))
        if not end:
            end = arabic_date(label.parent.parent.get_text(" ", strip=True))
        if end:
            return replace(item, end=end, kind="آخر موعد للتقديم")
    return item


async def collect(client, source, today):
    if source == "contractor":
        return await contractor_page(today)
    base = SOURCES[source][1]
    url = base
    rows = {}
    for page in range(1, 21):
        response = await client.get(url)
        response.raise_for_status()
        soup = await asyncio.to_thread(BeautifulSoup, response.content.decode("utf-8-sig"), "html.parser")
        batch = parse_page(source, soup, today)
        rows.update((item.key, item) for item in batch)
        if source == "muqawil" and not any(item.end for item in batch):
            break  # The marketplace lists opportunities with time remaining ahead of its archive.
        next_url = None
        for a in soup.select('a[href*="page="]'):
            candidate = urlsplit(urljoin(base, a["href"]))
            if (candidate.scheme, candidate.netloc, candidate.path) != ("https", urlsplit(base).netloc, urlsplit(base).path):
                continue
            if parse_qs(candidate.query).get("page") == [str(page + 1)]:
                next_url = candidate.geturl()
                break
        if not next_url:
            break
        url = next_url
    else:
        raise ValueError("Pagination limit reached")
    items = list(rows.values())
    if source == "furs":
        # Keep requests with explicitly open status even when the owner provided no deadline.
        for start in range(0, len(items), 4):
            items[start:start + 4] = await asyncio.gather(*(furs_deadline(client, item) for item in items[start:start + 4]))
    return items


def normalized(value):
    return " ".join(re.findall(r"[\w]+", value.casefold().translate(str.maketrans("أإآى", "اااي"))))


def is_open(source, item, today):
    return item.end >= today if item.end else source == "furs" and item.kind == "الموعد غير معلن"


def description_terms(text):
    return set(re.findall(r"[a-zA-Z\u0621-\u064a]+|\d+", normalized(clean(text))))


def identity(con, source, item):
    # An identical generic heading alone can belong to different buyers.
    desc = normalized(clean(item.description))
    if len(desc.split()) >= 7 and item.city:
        terms = description_terms(desc)
        for row in con.execute("SELECT group_id,description FROM market_offers WHERE title=? AND city=?",
                               (item.title, item.city)):
            other = description_terms(row["description"])
            if len(terms & other) >= 7 and len(terms & other) / len(terms | other) >= 0.80:
                return row["group_id"]
        stable = "|".join((normalized(item.title), normalized(item.city), desc))
    else:
        stable = source + ":" + item.key
    return hashlib.sha256(stable.encode()).hexdigest()


def apply_scan(con, source, items, now):
    at, today = timeutil.iso(now), now.date()
    con.execute("BEGIN IMMEDIATE")
    try:
        baseline = kv_get(con, "market-ok-" + source) is None
        # A complete fresh listing supersedes that source's previous public snapshot.
        con.execute("UPDATE market_offers SET active=0 WHERE source=?", (source,))
        for item in items:
            if not is_open(source, item, today):
                continue
            link_id = identity(con, source, item)
            previous = con.execute("SELECT group_id FROM market_offers WHERE source=? AND source_key=?",
                                   (source, item.key)).fetchone()
            if previous:
                link_id = previous[0]
            if not con.execute("SELECT 1 FROM market_offers WHERE group_id=?", (link_id,)).fetchone():
                con.execute("INSERT OR IGNORE INTO market_alerts(group_id,pending) VALUES(?,?)", (link_id, int(not baseline)))
            con.execute("""INSERT INTO market_offers(source,source_key,group_id,title,city,url,end_date,kind,first_seen,description,active)
                VALUES(?,?,?,?,?,?,?,?,?,?,1) ON CONFLICT(source,source_key) DO UPDATE SET title=excluded.title,
                city=excluded.city,url=excluded.url,end_date=excluded.end_date,kind=excluded.kind,description=excluded.description,active=1""",
                        (source, item.key, link_id, item.title, item.city, item.url, item.end.isoformat() if item.end else "", item.kind, at, clean(item.description)))
        kv_set(con, "market-ok-" + source, at)
        kv_set(con, "market-error-" + source, None)
        con.commit()
    except Exception:
        con.rollback()
        raise


def snapshot(con, now=None):
    now = now or timeutil.now()
    groups = {}
    for row in con.execute("""SELECT * FROM market_offers WHERE active=1 AND (end_date='' OR end_date>=?)
            ORDER BY first_seen DESC, end_date,source,source_key""", (now.date().isoformat(),)):
        item = groups.setdefault(row["group_id"], dict(id=row["group_id"], title=row["title"], city=row["city"],
                                     end=row["end_date"], kind=row["kind"], sources=[]))
        item["sources"].append(dict(name=SOURCES[row["source"]][0], url=row["url"], ref=row["source_key"]))
    return dict(items=list(groups.values()), sources=[
        dict(name=name, checked=kv_get(con, "market-ok-" + src), via_local=bool(kv_get(con, "market-relay-" + src)), error=bool(kv_get(con, "market-error-" + src)))
        for src, (name, _) in SOURCES.items()])


def send_new(con, settings, notifier, public_url, now):
    # Claim before contacting any external channel so overlapping workers cannot send the same batch.
    con.execute("BEGIN IMMEDIATE")
    try:
        pending = con.execute("""SELECT a.group_id, min(o.title) FROM market_alerts a JOIN market_offers o USING(group_id)
            WHERE a.pending=1 AND o.active=1 AND (o.end_date='' OR o.end_date>=?) GROUP BY a.group_id ORDER BY a.group_id""",
                              (now.date().isoformat(),)).fetchall()
        ids = [(r[0],) for r in pending]
        con.executemany("UPDATE market_alerts SET pending=2 WHERE group_id=?", ids)
        con.commit()
    except Exception:
        con.rollback()
        raise
    if not ids:
        return
    tag = hashlib.sha256("".join(r[0] for r in ids).encode()).hexdigest()[:20]
    # تنبيهات المنصات على الجوال فقط في التشغيل السحابي.
    mobile = {**settings, "alert_email_when_no_push": False}
    if settings.get("mobile_only"):
        mobile["telegram_enabled"] = False
    channels = notifier.short_alert(mobile,
                                    f"فرص المنصات الجديدة ({len(ids)})", pending[0][1],
                                    public_url.rstrip("/") + "/markets/", "markets-" + tag)
    con.executemany("UPDATE market_alerts SET pending=? WHERE group_id=?", [(0 if channels else 1, i) for (i,) in ids])


async def cached_muqawil(client, con, now):
    url = "https://raw.githubusercontent.com/anm2r/anm2r.github.io/market-feed/muqawil.json"
    response = await client.get(url)
    response.raise_for_status()
    data = response.json()
    at = datetime.fromisoformat(data["checked"])
    if at.tzinfo is None or at > now + timedelta(minutes=5) or now - at > timedelta(days=2):
        raise ValueError("Feed outside freshness window")
    if not isinstance(data["items"], list):
        raise ValueError("Invalid feed")
    rows = []
    for record in data["items"]:
        key = record["key"]
        if not re.fullmatch(r"[0-9a-fA-F-]{36}", key) or not record["title"]:
            raise ValueError("Invalid project reference")
        rows.append(Offer(key, clean(record["title"]), clean(record["city"]),
                          "https://muqawil.org/ar/market/projects/" + key,
                          date.fromisoformat(record["end"]), "موعد الترسية التقريبي"))
    previous = kv_get(con, "market-ok-muqawil")
    if not previous or at >= datetime.fromisoformat(previous):
        apply_scan(con, "muqawil", rows, at)
        kv_set(con, "market-relay-muqawil", True)
    return at


async def collect_with_retry(client, source, today):
    try:
        return await collect(client, source, today)
    except httpx.HTTPStatusError as error:
        if error.response.status_code not in {502, 503, 504}:
            raise
    except (httpx.TimeoutException, httpx.NetworkError):
        pass
    await asyncio.sleep(2)
    return await collect(client, source, today)


async def scan(con, settings, notifier, public_url, now):
    async with httpx.AsyncClient(timeout=20, follow_redirects=True, verify=ssl.create_default_context()) as client:
        results = await asyncio.gather(*(asyncio.wait_for(collect_with_retry(client, src, now.date()), 120)
                                         for src in SOURCES), return_exceptions=True)
        if isinstance(results[0], Exception):
            try:
                checked = await cached_muqawil(client, con, now)
                log.info("Muqawil public feed verified at %s", checked)
            except (ValueError, KeyError, TypeError, httpx.HTTPError) as error:
                log.warning("Muqawil public feed unavailable: %s", type(error).__name__)
    for source, result in zip(SOURCES, results):
        if isinstance(result, BaseException):
            kv_set(con, "market-error-" + source, type(result).__name__)
            log.warning("Marketplace %s failed: %s", source, type(result).__name__)
            continue
        apply_scan(con, source, result, now)
        kv_set(con, "market-relay-" + source, False)
        log.info("Marketplace %s: %d observed, %d open", source, len(result),
                 sum(is_open(source, i, now.date()) for i in result))
    send_new(con, settings, notifier, public_url, now)
