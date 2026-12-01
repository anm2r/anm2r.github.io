"""فحص ملاءمة المنصة — يُشغَّل على الخادم المرشح قبل اعتماده:

1) الوصول إلى اعتماد وقراءة تفاصيل منافسة حقيقية (التصنيف ومكان التنفيذ) من الخادم نفسه.
2) تشغيل متصفح Chromium عند الحاجة وقياس الذاكرة.
3) زمن جولة كاملة تقريبية × عدد الجولات اليومية مقارنة بموارد المنصة.
4) الحفظ بين عمليات التشغيل: علامة في قاعدة البيانات تُقرأ في التشغيل التالي.
"""
from __future__ import annotations

import asyncio
import os
import platform
import shutil
import socket
import time
import uuid

from . import timeutil
from .config import Infra, read_secret_json
from .db import connect, kv_get, kv_set
from .etimad import ChallengeError, EtimadSource, normalize_item

OK, WARN, FAIL = "✔", "⚠", "✘"


def _mem_mb() -> tuple[int | None, int | None]:
    try:
        info = {}
        with open("/proc/meminfo") as f:
            for line in f:
                k, v = line.split(":", 1)
                info[k] = int(v.strip().split()[0]) // 1024
        return info.get("MemTotal"), info.get("MemAvailable")
    except OSError:
        return None, None


def _peak_child_rss_mb() -> int | None:
    try:
        import resource
        return resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss // 1024
    except Exception:  # noqa: BLE001
        return None


def _mount_of(path: str) -> str | None:
    try:
        best = ("", "")
        with open("/proc/mounts") as f:
            for line in f:
                dev, mnt, fstype = line.split()[:3]
                if path.startswith(mnt) and len(mnt) > len(best[0]):
                    best = (mnt, fstype)
        return best[1] or None
    except OSError:
        return None


async def _etimad_checks(lines: list[str]) -> dict:
    out = {"http_direct": None, "browser": False, "list_ok": False, "detail_ok": False, "round_secs": None}
    async with EtimadSource() as src:
        # (أ) طلب مباشر دون متصفح
        try:
            await src._http_get("/Tender/AllSupplierTendersForVisitorAsync?PageSize=1&PageNumber=1")
            out["http_direct"] = True
            lines.append(f"{OK} اعتماد يجيب الطلب المباشر دون متصفح")
        except ChallengeError:
            out["http_direct"] = False
            lines.append(f"{WARN} اعتماد يرد بصفحة تحقق على الطلب المباشر — سيُستخدم المتصفح (متوقع)")
        except Exception as e:  # noqa: BLE001
            out["http_direct"] = False
            lines.append(f"{WARN} الطلب المباشر تعذر: {type(e).__name__}: {e}")
        # (ب) القائمة والتفاصيل
        t0 = time.time()
        try:
            items, total = await src.list_page(1, 24)
            out["list_ok"] = bool(items)
            out["browser"] = src.used_browser
            lines.append(f"{OK} قائمة المنافسات: {len(items)} عنصرًا (الإجمالي المعلن {total})"
                         + (" عبر Chromium" if src.used_browser else ""))
        except Exception as e:  # noqa: BLE001
            lines.append(f"{FAIL} تعذر جلب قائمة المنافسات من هذا الخادم: {e}")
            return out
        prefer = [i for i in items if "مقاولات" in (i.get("tenderActivityName") or "")] or items
        sample = [normalize_item(i) for i in prefer[:6]]
        rels = await src.relations_many([i["id_str"] for i in sample])
        good = [(i, rels[i["id_str"]]) for i in sample if not isinstance(rels.get(i["id_str"]), Exception)]
        if good:
            it, rel = good[0]
            out["detail_ok"] = True
            lines.append(f"{OK} تفاصيل منافسة حقيقية {it['ref']}: مجال التصنيف «{rel.classification}»، "
                         f"المكان: {rel.place_details or '، '.join(rel.regions) or '—'}")
            lines.append(f"     {it['name'][:90]}")
        else:
            errs = {type(v).__name__ for v in rels.values()}
            lines.append(f"{FAIL} تعذرت قراءة التفاصيل ({', '.join(errs)})")
        per_detail = (time.time() - t0) / max(1, len(sample) + 1)
        # اعتماد يحد المعدل فعليًا إلى قرابة طلب كل 6 ثوانٍ عند الاستمرار (قيس في 28/11/2026)
        # تقدير جولة: 3 صفحات + تفاصيل 40 منافسة جديدة + 10 متابَعات
        out["round_secs"] = round(53 * max(per_detail, 6.0), 1)
    return out


def run_doctor(infra: Infra, rounds_per_day: int = 5) -> int:
    lines: list[str] = []
    fails = 0
    lines.append(f"راصد اعتماد — فحص المنصة · {timeutil.ar_datetime(timeutil.now())}")
    lines.append(f"الخادم: {socket.gethostname()} · {platform.system()} {platform.machine()} · Python {platform.python_version()}")

    # 0) التوقيت
    lines.append(f"{OK} المنطقة الزمنية المستخدمة: Asia/Riyadh — الساعة الآن {timeutil.ar_time(timeutil.now())}")

    # 1-3) اعتماد والمتصفح والزمن
    try:
        res = asyncio.run(_etimad_checks(lines))
    except Exception as e:  # noqa: BLE001
        lines.append(f"{FAIL} تعذر تشغيل فحص اعتماد/المتصفح: {type(e).__name__}: {e}")
        res = {"list_ok": False, "detail_ok": False, "round_secs": None, "browser": False}
    if not (res["list_ok"] and res["detail_ok"]):
        fails += 1
        lines.append("     ← هذا المزود لا يصلح ما لم يُحل الوصول؛ جرّب منطقة Jeddah/Riyadh أو مزودًا آخر.")
    peak = _peak_child_rss_mb()
    total, avail = _mem_mb()
    if res.get("browser"):
        lines.append(f"{OK} Chromium يعمل على هذا الخادم" + (f" — ذروة ذاكرة المتصفح ≈ {peak} م.ب" if peak else ""))
    if total:
        sym = OK if total >= 900 else WARN
        lines.append(f"{sym} الذاكرة: الإجمالي {total} م.ب، المتاح {avail} م.ب"
                     + ("" if total >= 1800 else " — يُنصح بملف swap بحجم 2 ج.ب"))
    if res["round_secs"]:
        daily = res["round_secs"] * rounds_per_day / 60
        lines.append(f"{OK} زمن الجولة التقديري ≈ {res['round_secs'] / 60:.1f} دقيقة (أغلبه انتظار لحد معدل اعتماد، "
                     f"لا معالجة)؛ {rounds_per_day} جولات يوميًا ≈ {daily:.0f} دقيقة — الخادم الدائم المجاني لا يحتسب "
                     "دقائق تشغيل، والفاصل بين الجولات ساعتان")

    # 4) الحفظ بين التشغيلات
    con = connect(infra.db_path)
    prev = kv_get(con, "doctor_marker")
    marker = {"id": uuid.uuid4().hex[:8], "at": timeutil.iso(timeutil.now()), "host": socket.gethostname()}
    kv_set(con, "doctor_marker", marker)
    back = kv_get(con, "doctor_marker")
    if back != marker:
        fails += 1
        lines.append(f"{FAIL} تعذرت الكتابة في قاعدة البيانات {infra.db_path}")
    else:
        fs = _mount_of(str(infra.data_dir.resolve()))
        if fs in ("tmpfs", "overlay") and not os.environ.get("RASED_IN_DOCKER_VOLUME"):
            lines.append(f"{WARN} مجلد البيانات على {fs} — تأكد أنه مجلد دائم (volume)")
        if prev:
            lines.append(f"{OK} البيانات محفوظة بين التشغيلات: وُجدت علامة الفحص السابق ({prev['at']}، {prev['id']})")
        else:
            lines.append(f"{WARN} أول فحص على هذا الخادم — أعد تشغيل الخادم/الحاوية ثم شغّل doctor مرة ثانية "
                         "للتحقق من بقاء العلامة")
    free = shutil.disk_usage(infra.data_dir).free // (1024 ** 3)
    lines.append(f"{OK if free >= 2 else WARN} المساحة الحرة في مجلد البيانات: {free} ج.ب")
    ls = kv_get(con, "last_success_at")
    lines.append(f"     آخر رصد ناجح مسجل: {timeutil.ar_datetime(timeutil.from_iso(ls)) if ls else 'لا يوجد بعد'}")

    # 5) القنوات (لا تُطبع الأسرار)
    gm = read_secret_json(infra, "gmail_token.json")
    smtp = read_secret_json(infra, "smtp.json")
    if gm and gm.get("refresh_token"):
        lines.append(f"{OK} تفويض Gmail موجود (صلاحية الإرسال فقط)")
    elif smtp:
        lines.append(f"{OK} إعداد SMTP موجود")
    else:
        lines.append(f"{WARN} البريد ينتظر التفويض: لا gmail_token.json ولا smtp.json في {infra.secrets_dir}")
    lines.append(f"{OK if read_secret_json(infra, 'vapid.json') else WARN} مفاتيح Web Push "
                 + ("موجودة" if read_secret_json(infra, "vapid.json") else "غير مولدة (python -m rased vapid)"))
    lines.append(f"{OK if (read_secret_json(infra, 'auth.json') or {}).get('password_hash') else WARN} كلمة مرور الدخول "
                 + ("معيّنة" if (read_secret_json(infra, 'auth.json') or {}).get('password_hash') else "غير معيّنة"))
    if not infra.public_url.startswith("https://"):
        lines.append(f"{WARN} RASED_PUBLIC_URL ليس HTTPS ({infra.public_url}) — الإشعارات وتثبيت التطبيق تتطلب HTTPS")

    lines.append("")
    lines.append("النتيجة: " + ("المنصة صالحة لتشغيل راصد اعتماد" if fails == 0 else f"{fails} شرط أساسي غير متحقق"))
    print("\n".join(lines))
    return 0 if fails == 0 else 2
