"""إعدادات المستخدم — تُحفظ في قاعدة البيانات وتُعدَّل من شاشة الإعدادات أو سطر الأوامر.

كل مفتاح له قيمة افتراضية؛ القيم المحفوظة تتجاوز الافتراضية.
"""
from __future__ import annotations

import copy
import json
import os
import re
import sqlite3

DEFAULTS: dict = {
    # ---------------- الجدول (توقيت مكة) — يوميًا بما فيه الجمعة والسبت
    "schedule_times": ["10:00", "12:00", "14:00", "16:00", "18:00"],
    "schedule_days": [0, 1, 2, 3, 4, 5, 6],     # 0=الاثنين ... 4=الجمعة 5=السبت 6=الأحد
    "round_retry_attempts": 3,                  # محاولات الجولة الواحدة عند التعذر
    "round_retry_minutes": 7,                   # الفاصل بين المحاولات
    "slot_grace_minutes": 50,                   # آخر مهلة لتنفيذ جولة فاتت (إعادة تشغيل الخادم مثلًا)
    "initial_lookback_hours": 36,               # أول تشغيل بلا فحص سابق
    "overlap_minutes": 45,                      # تداخل أمان عند الاستئناف من آخر فحص ناجح
    "max_pages": 80,
    "round_details_minutes": 3,                 # حد تفاصيل ما اكتُشف في الجولة نفسها؛ الباقي في الخلفية
    "backlog_chunk_minutes": 4,                 # دفعة الاستكمال في الخلفية بين الجولات
    "round_timeout_minutes": 40,                # حد أقصى صارم للجولة الواحدة
    "min_pages": 3,                            # حد أدنى من الصفحات لالتقاط ما يُنشر متأخرًا بتاريخ أقدم
    "page_size": 24,
    # المسح الشامل: كل المنافسات النشطة في هذه المناطق مهما كان تاريخ نشرها (رقم المنطقة في اعتماد: 2 = مكة المكرمة)
    "sweep_area_ids": [2],
    "sweep_max_pages": 60,

    # ---------------- القنوات
    "channel_mode": "email",                    # email | email_push
    "email_to": "",
    "email_transport": "gmail_api",             # gmail_api | smtp
    "email_from_name": "راصد اعتماد",
    "ntfy_enabled": False,
    "ntfy_server": "https://ntfy.sh",
    "ntfy_topic": "",
    "telegram_enabled": False,                  # اختياري بالكامل، لا يلزم للتشغيل

    # ---------------- قواعد التنبيه بعد الجولات
    "alerts_enabled": True,
    "smart_alerts": True,
    "muted_tenders": [],
    "market_failure_limit": 3,
    "experience_terms": [],
    "max_project_value": 0,
    "max_contract_days": 0,
    "alert_min_score": 75,                      # «عالية الملاءمة»
    "alert_on_followed_changes": True,          # تغيّر التصنيف أو موعد الإغلاق لمنافسة أتابعها
    "alert_after_final_round": False,           # جولة 18:00 يتبعها التقرير مباشرة
    "alert_email_when_no_push": True,           # في وضع «البريد فقط» يُرسل التنبيه المختصر بالبريد

    # ---------------- الملاءمة
    "my_classifications": [],                   # مجالات التصنيف التي أحملها، مثل "قطاع التشييد والبناء"
    "candidate_min_score": 55,
    "home_region": "مكة المكرمة",
    "preferred_cities": ["مكة المكرمة", "مكة", "جدة", "الطائف", "رابغ", "الجموم", "بحرة", "الليث", "القنفذة"],
    # أسماء الأنشطة كما تظهر في اعتماد (مطابقة جزئية)
    "preferred_activities": [
        "مقاولات عامة للمباني", "مقاولات الإنشاءات العامة", "التشغيل والصيانة والنظافة للمنشآت", "مقاولات",
    ],
    "preferred_keywords": [
        "مبنى", "مباني", "ترميم", "صيانة", "تشطيب", "إنشاء", "انشاء", "تأهيل", "تعديلات",
        "مدرسة", "مسجد", "مستوصف", "مركز صحي", "سور", "مظلات", "أرصفة", "دهانات", "عزل",
    ],
    "excluded_keywords": ["توريد", "قطع غيار", "مستلزمات", "رخص", "برامج", "اشتراك", "إعاشة", "تذاكر", "أدوية"],
    "min_days_left": 3,
}

ALLOWED_REASONS = {
    # أسباب القبول/الرفض وفئة الخصائص التي يؤثر عليها كل سبب في التعلم
    "activity_fit": ("النشاط مناسب", "activity"),
    "activity_unfit": ("النشاط غير مناسب", "activity"),
    "location_fit": ("الموقع مناسب", "location"),
    "location_unfit": ("الموقع بعيد", "location"),
    "agency_fit": ("الجهة مناسبة", "agency"),
    "agency_unfit": ("الجهة غير مناسبة", "agency"),
    "classification_missing": ("يشترط تصنيفًا لا أملكه", "classification"),
    "scope_fit": ("نطاق الأعمال مناسب", "scope"),
    "scope_unfit": ("نطاق الأعمال غير مناسب", "scope"),
    "size_unfit": ("الحجم أو التكلفة غير مناسبة", "scope"),
    "time_unfit": ("الوقت المتبقي قصير", "time"),
    "experience": ("لدي خبرة مماثلة", "scope"),
    "other": ("سبب آخر", None),
}

DECISIONS = {"fits": "تناسبني", "not_fit": "لا تناسبني", "applying": "سأتقدم لها"}

_HHMM = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class SettingsError(ValueError):
    pass


def env_overrides() -> dict:
    """RASED_SETTINGS_JSON: إعدادات من البيئة (أسرار GitHub) تُطبَّق فوق المحفوظ ولا تُكتب في قاعدة البيانات.
    على GitHub تكون القاعدة في مستودع عام، فموضوع ntfy والبريد لا يُحفظان فيها أبدًا."""
    raw = os.environ.get("RASED_SETTINGS_JSON", "").lstrip("﻿").strip()   # BOM من أدوات Windows
    if not raw:
        return {}
    try:
        return validate({k: v for k, v in json.loads(raw).items() if k in DEFAULTS})
    except (ValueError, SettingsError) as e:
        raise SettingsError(f"RASED_SETTINGS_JSON غير صالح: {e}") from e


def get_all(con: sqlite3.Connection) -> dict:
    out = copy.deepcopy(DEFAULTS)
    for r in con.execute("SELECT key, value FROM settings"):
        if r["key"] in DEFAULTS:
            out[r["key"]] = json.loads(r["value"])
    out.update(env_overrides())
    if os.getenv("RASED_MOBILE_ONLY") == "1":
        out.update(mobile_only=True, alert_email_when_no_push=False, telegram_enabled=False, email_to="")
    return out


def get(con: sqlite3.Connection, key: str):
    return get_all(con)[key]


def validate(patch: dict) -> dict:
    clean = {}
    for k, v in patch.items():
        if k not in DEFAULTS:
            raise SettingsError(f"إعداد غير معروف: {k}")
        d = DEFAULTS[k]
        if k == "schedule_times":
            if not isinstance(v, list) or not v or not all(isinstance(t, str) and _HHMM.match(t) for t in v):
                raise SettingsError("المواعيد يجب أن تكون بصيغة HH:MM مثل 10:00")
            v = sorted(set(v))
            if len(v) > 12:
                raise SettingsError("الحد الأعلى 12 جولة يوميًا")
        elif k == "schedule_days":
            if not isinstance(v, list) or not all(isinstance(x, int) and 0 <= x <= 6 for x in v) or not v:
                raise SettingsError("أيام الفحص غير صحيحة")
            v = sorted(set(v))
        elif k == "sweep_area_ids":
            if not isinstance(v, list) or not all(isinstance(x, int) and 1 <= x <= 13 for x in v):
                raise SettingsError("أرقام المناطق من 1 إلى 13")
            v = sorted(set(v))
        elif k == "email_to":
            v = (v or "").strip()
            if v and not _EMAIL.match(v):
                raise SettingsError("عنوان البريد غير صحيح")
        elif k == "channel_mode" and v not in ("email", "email_push"):
            raise SettingsError("القناة: email أو email_push")
        elif k == "email_transport" and v not in ("gmail_api", "smtp"):
            raise SettingsError("وسيلة الإرسال: gmail_api أو smtp")
        elif k == "ntfy_topic":
            v = (v or "").strip()
            if v and not re.match(r"^[A-Za-z0-9_-]{6,64}$", v):
                raise SettingsError("اسم موضوع ntfy: حروف لاتينية وأرقام و- و_ (6 إلى 64)")
        elif isinstance(d, bool):
            if not isinstance(v, bool):
                raise SettingsError(f"{k}: قيمة منطقية مطلوبة")
        elif isinstance(d, int):
            if not isinstance(v, int) or isinstance(v, bool) or v < 0:
                raise SettingsError(f"{k}: رقم صحيح موجب مطلوب")
        elif isinstance(d, list):
            if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
                raise SettingsError(f"{k}: قائمة نصوص مطلوبة")
            v = [x.strip() for x in v if x.strip()]
        elif isinstance(d, str) and not isinstance(v, str):
            raise SettingsError(f"{k}: نص مطلوب")
        clean[k] = v
    return clean


def update(con: sqlite3.Connection, patch: dict) -> dict:
    clean = validate(patch)
    for k, v in clean.items():
        con.execute("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                    (k, json.dumps(v, ensure_ascii=False)))
    return get_all(con)


def final_time(s: dict) -> str:
    """آخر موعد في الجدول هو الجولة الختامية التي يتبعها التقرير اليومي."""
    return sorted(s["schedule_times"])[-1]
