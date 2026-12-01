"""التوقيت: كل الحسابات بتوقيت مكة المكرمة Asia/Riyadh (UTC+3 بلا توقيت صيفي)."""
from __future__ import annotations

from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Asia/Riyadh")

AR_DAYS = ["الاثنين", "الثلاثاء", "الأربعاء", "الخميس", "الجمعة", "السبت", "الأحد"]
AR_MONTHS = ["يناير", "فبراير", "مارس", "أبريل", "مايو", "يونيو", "يوليو",
             "أغسطس", "سبتمبر", "أكتوبر", "نوفمبر", "ديسمبر"]


def now() -> datetime:
    return datetime.now(TZ)


def parse_hhmm(s: str) -> time:
    h, m = s.strip().split(":")
    return time(int(h), int(m))


def at(d: date, hhmm: str) -> datetime:
    return datetime.combine(d, parse_hhmm(hhmm), tzinfo=TZ)


def parse_etimad(s: str | None) -> datetime | None:
    """تواريخ اعتماد بصيغة ISO دون منطقة زمنية وهي بتوقيت المملكة."""
    if not s or s.startswith("0001-"):
        return None
    s = s.strip()
    # اقتطاع أجزاء الثانية الزائدة عن 6 خانات
    if "." in s:
        head, frac = s.split(".", 1)
        tz = ""
        for sep in ("+", "-", "Z"):
            if sep in frac:
                i = frac.index(sep)
                frac, tz = frac[:i], frac[i:]
                break
        s = f"{head}.{frac[:6]}{tz}"
    dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=TZ)
    return dt.astimezone(TZ)


def iso(dt: datetime | None) -> str | None:
    return dt.astimezone(TZ).isoformat(timespec="seconds") if dt else None


def from_iso(s: str | None) -> datetime | None:
    if not s:
        return None
    dt = datetime.fromisoformat(s)
    return (dt if dt.tzinfo else dt.replace(tzinfo=TZ)).astimezone(TZ)


def ar_date(d: date) -> str:
    return f"{AR_DAYS[d.weekday()]} {d.day} {AR_MONTHS[d.month - 1]} {d.year}"


def ar_time(dt: datetime) -> str:
    dt = dt.astimezone(TZ)
    h = dt.hour % 12 or 12
    suffix = "ص" if dt.hour < 12 else "م"
    return f"{h}:{dt.minute:02d} {suffix}"


def ar_datetime(dt: datetime | None) -> str:
    if not dt:
        return "غير متاح"
    dt = dt.astimezone(TZ)
    return f"{ar_date(dt.date())} {ar_time(dt)}"


def ar_short(dt: datetime | None, ref: datetime | None = None) -> str:
    """صيغة مختصرة للشاشات الضيقة: «اليوم 7:24 ص»، «أمس 6:00 م»، «26/11 6:00 م»."""
    if not dt:
        return "—"
    dt = dt.astimezone(TZ)
    ref = (ref or now()).astimezone(TZ)
    delta = (ref.date() - dt.date()).days
    day = "اليوم" if delta == 0 else "أمس" if delta == 1 else f"{dt.day}/{dt.month}"
    return f"{day} {ar_time(dt)}"


def change_value(field: str, v: str | None) -> str:
    if not v:
        return "—"
    if field == "deadline":
        return ar_datetime(from_iso(v))
    return v


def days_left(deadline: datetime | None, ref: datetime | None = None) -> int | None:
    if not deadline:
        return None
    ref = ref or now()
    return (deadline.date() - ref.date()).days


def deadline_label(deadline: datetime | None, ref: datetime | None = None) -> str:
    if not deadline:
        return "موعد التقديم غير متاح"
    d = days_left(deadline, ref)
    base = f"{deadline.day}/{deadline.month}/{deadline.year} {ar_time(deadline)}"
    if d is None:
        return base
    if d < 0:
        return f"{base} (انتهى)"
    if d == 0:
        return f"{base} (اليوم)"
    if d == 1:
        return f"{base} (غدًا)"
    return f"{base} (بعد {d} يومًا)"


def day_window(d: date) -> tuple[datetime, datetime]:
    start = datetime.combine(d, time(0, 0), tzinfo=TZ)
    return start, start + timedelta(days=1)
