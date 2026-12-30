"""تقدير ملاءمة المنافسة والتعلم من التقييم.

ترتيب القرار:
1) بوابة التصنيف (أولوية مطلقة): إن اشترطت المنافسة تصنيفًا لا أحمله فليست مرشحة مهما
   ارتفعت درجتها أو أُعجبت بمنافسات مشابهة. إن لم تُقرأ حالة التصنيف تبقى «تحتاج تحقق».
2) درجة أساسية من الإعدادات: النشاط، المنطقة والمدينة، الكلمات المفتاحية، الوقت المتبقي.
3) تعديل متعلَّم من تقييماتي: لكل خاصية (الجهة، النشاط، المدينة، كلمات العنوان) وزن يُستنتج
   من قراراتي وأسبابها، فيرتفع ترتيب المشابه لما قبلته وينخفض المشابه لما رفضته.
"""
from __future__ import annotations

import math
import re
import sqlite3
from dataclasses import dataclass, field

from . import timeutil
from .settings import ALLOWED_REASONS

_DIAC = re.compile(r"[ً-ْـ]")
STOP = {"في", "من", "على", "الى", "إلى", "عن", "مع", "و", "او", "أو", "لـ", "ال", "بال", "لل",
        "مشروع", "منافسة", "عملية", "اعمال", "أعمال", "تنفيذ", "لمدة", "عام", "سنة", "سنوات",
        "التابعة", "التابع", "بمحافظة", "محافظة", "بمنطقة", "منطقة", "مدينة", "رقم", "وفق", "حسب"}


def norm(s: str | None) -> str:
    if not s:
        return ""
    s = _DIAC.sub("", s)
    s = re.sub("[إأآا]", "ا", s)
    s = s.replace("ى", "ي").replace("ة", "ه").replace("ؤ", "و").replace("ئ", "ي")
    return re.sub(r"\s+", " ", s).strip().lower()


def tokens(s: str | None) -> list[str]:
    out = []
    for w in re.findall(r"[\w؀-ۿ]+", norm(s)):
        if w.startswith("وال") and len(w) > 5:
            w = w[3:]
        elif w.startswith("ال") and len(w) > 4:
            w = w[2:]
        elif w.startswith(("بال", "لل")) and len(w) > 5:
            w = w[3:] if w.startswith("بال") else w[2:]
        if len(w) >= 3 and w not in {norm(x) for x in STOP} and not w.isdigit():
            out.append(w)
    return out


def contains(hay: str | None, needle: str) -> bool:
    return bool(needle) and norm(needle) in norm(hay)


# ---------------------------------------------------------------- فئة النشاط
# فرز المنافسة إلى: مقاولات / صيانة / توريد / أخرى، من نشاطها في اعتماد أولًا ثم من اسمها.
CATEGORIES = {"contracting": "مقاولات", "maintenance": "صيانة", "supply": "توريد", "other": "أخرى"}
_CAT_ACTIVITY = [   # الترتيب مهم: «تجارة مواد البناء» توريد لا مقاولات
    ("supply", ("تجاره", "صنع ", "صنع", "توريد")),
    ("contracting", ("مقاولات", "انشاءات", "تشييد")),
    ("maintenance", ("صيانه", "التشغيل", "اصلاح", "نظافه")),
]
_CAT_NAME = [
    ("supply", ("توريد", "شراء", "قطع غيار")),
    ("maintenance", ("صيانه", "تشغيل", "نظافه", "اصلاح")),
    ("contracting", ("انشاء", "ترميم", "تاهيل", "بناء مبن", "تشييد", "سفلته", "رصف", "تعديلات")),
]


def category(t: dict) -> str:
    # النشاط الرئيسي أولًا، ثم الأنشطة الإضافية في صفحة التفاصيل، ثم اسم المنافسة
    for acts in ([t.get("activity") or ""], list(t.get("activities") or [])):
        for key, words in _CAT_ACTIVITY:
            if any(norm(w) in norm(a) for a in acts for w in words):
                return key
    name = norm(t.get("name"))
    if name.startswith("تامين "):          # «تأمين ...» في اعتماد = شراء
        return "supply"
    for key, words in _CAT_NAME:
        if any(norm(w) in name for w in words):
            return key
    return "other"


def is_makkah(t: dict) -> bool:
    regions = t.get("regions") or []
    if any(contains(r, "مكة") for r in regions):
        return True
    return contains(t.get("place_details"), "مكة")


# ---------------------------------------------------------------- الخصائص

def features(t: dict) -> dict[str, set[str]]:
    """خصائص المنافسة مجمعة بالفئة التي تربطها أسباب التقييم."""
    f = {
        "agency": {f"agency:{norm(t.get('agency'))}"} if t.get("agency") else set(),
        "activity": {f"act:{norm(a)}" for a in ([t.get("activity")] + list(t.get("activities") or [])) if a},
        "location": ({f"city:{norm(c)}" for c in (t.get("cities") or [])}
                     | {f"region:{norm(r)}" for r in (t.get("regions") or [])}),
        "scope": {f"kw:{w}" for w in tokens(t.get("name"))},
        "classification": {f"class:{norm(t.get('classification'))}"} if t.get("class_required") else set(),
        "time": set(),
    }
    return f


# ---------------------------------------------------------------- التعلم

LEARNED = ("قبلتَ سابقًا ما يشبهها", "رفضتَ سابقًا ما يشبهها")


@dataclass
class Model:
    weights: dict[str, float] = field(default_factory=dict)
    n: int = 0

    def adjust(self, t: dict) -> tuple[float, list[str]]:
        if not self.weights:
            return 0.0, []
        contrib = []
        for cat, fs in features(t).items():
            for f in fs:
                w = self.weights.get(f)
                if w:
                    contrib.append((w, f))
        total = sum(w for w, _ in contrib)
        adj = 30.0 * math.tanh(total / 2.5)          # محصور بين −30 و +30
        contrib.sort(key=lambda x: -abs(x[0]))
        notes = []
        for w, f in contrib[:2]:
            kind, _, val = f.partition(":")
            label = {"agency": "الجهة", "act": "النشاط", "city": "المدينة", "region": "المنطقة",
                     "kw": "كلمة", "class": "التصنيف"}.get(kind, kind)
            notes.append(f"{LEARNED[0] if w > 0 else LEARNED[1]} ({label}: {val})")
        return adj, notes


def reveals_decisions(reason: str) -> bool:
    """هل يذكر السبب ما قبلتَه أو رفضتَه؟ (لا يُنشر في الصفحة العامة)"""
    return reason.startswith(LEARNED)


DECISION_SIGN = {"fits": 1.0, "applying": 1.5, "not_fit": -1.0}


def train(con: sqlite3.Connection) -> Model:
    """يُعاد بناء النموذج من جدول التقييمات في كل جولة وكل عرض — لا حالة مخفية."""
    from .db import row_to_dict
    rows = con.execute("SELECT f.decision, f.reason, t.* FROM feedback f JOIN tenders t ON t.ref=f.ref").fetchall()
    m = Model(n=len(rows))
    for r in rows:
        t = row_to_dict(r)
        sign = DECISION_SIGN.get(t["decision"], 0.0)
        cat = ALLOWED_REASONS.get(t.get("reason") or "", (None, None))[1]
        for c, fs in features(t).items():
            if cat:
                weight = 1.0 if c == cat else 0.0    # السبب يحدد ما يتعلمه النظام دون غيره
            else:
                # بلا سبب: تعلم أضعف يتركز على ما يميز المنافسة (الجهة وكلمات العنوان)، لا على
                # الخصائص المشتركة بين أغلب الفرص (منطقة مكة، نشاط المقاولات)
                weight = 0.5 if c in ("agency", "scope") else 0.1
            if c == "scope":
                weight *= 0.5 / max(1, len(fs)) ** 0.5
            for f in fs:
                m.weights[f] = m.weights.get(f, 0.0) + sign * weight
    return m


# ---------------------------------------------------------------- الدرجة

@dataclass
class Fit:
    score: int
    candidate: bool
    class_status: str          # ok | not_required | blocked | unknown
    class_label: str
    reasons: list[str]


def class_gate(t: dict, my_classes: list[str]) -> tuple[str, str]:
    req = t.get("class_required")
    val = t.get("classification")
    if req is None:
        return "unknown", "التصنيف: لم يُقرأ بعد — تحقق قبل التقديم"
    if not req:
        return "not_required", "تصنيف المقاولين: غير مطلوب"
    # العبارة المعروضة لا تقارن بتصنيفاتك (حتى لا تُستنتج من الصفحة العامة)؛ المقارنة داخلية للترشيح فقط
    label = f"تصنيف المقاولين مطلوب: {val}"
    if any(contains(val, c) or contains(c, val) for c in my_classes if c):
        return "ok", label
    return "blocked", label


def evaluate(t: dict, s: dict, model: Model | None = None, ref_time=None) -> Fit:
    reasons: list[str] = []
    score = 20.0
    acts = [t.get("activity") or ""] + list(t.get("activities") or [])
    if any(contains(a, p) for a in acts for p in s["preferred_activities"]):
        score += 30
        reasons.append("النشاط ضمن أنشطتك")
    else:
        score -= 10
    if is_makkah(t):
        score += 20
        reasons.append("في منطقة مكة المكرمة")
    if any(contains(c, p) or contains(p, c) for c in (t.get("cities") or []) for p in s["preferred_cities"]):
        score += 10
        reasons.append("في مدينة مفضلة")
    kw_hits = [k for k in s["preferred_keywords"] if contains(t.get("name"), k)]
    if kw_hits:
        score += min(15, 6 * len(kw_hits))
        reasons.append("كلمات: " + "، ".join(kw_hits[:3]))
    if any(contains(t.get("name"), k) for k in s["excluded_keywords"]):
        score -= 35
        reasons.append("يحتوي كلمة مستبعدة")
    dl = timeutil.days_left(timeutil.parse_etimad(t.get("deadline")) if isinstance(t.get("deadline"), str)
                            else t.get("deadline"), ref_time)
    if dl is not None and dl < s["min_days_left"]:
        score -= 25
        reasons.append("الوقت المتبقي قصير")
    if model:
        adj, notes = model.adjust(t)
        score += adj
        reasons += notes

    status, label = class_gate(t, s["my_classifications"])
    if status == "unknown":
        score -= 5
    score_i = int(max(0, min(100, round(score))))
    candidate = status != "blocked" and score_i >= s["candidate_min_score"] and (dl is None or dl >= 0)
    return Fit(score_i, candidate, status, label, reasons)


def display_class_status(status: str) -> str:
    """حالة التصنيف للعرض: «مطلوب» واحدة سواء كان متوفرًا لديك أم لا (لا يُكشف ما تحمله)."""
    return "required" if status in ("ok", "blocked") else status


def priority(t, s, fit, ref_time=None):
    """Optional evidence-based ranking. Never infer capacity from booklet fees."""
    now = ref_time or timeutil.now()
    deadline = t.get("deadline")
    if isinstance(deadline, str):
        deadline = timeutil.parse_etimad(deadline)
    acts = [t.get("activity")] + list(t.get("activities") or [])
    factors = []
    def add(label, weight, value):
        if value is not None:
            factors.append((label, weight, float(value)))
    matched = any(contains(a, k) for a in acts if a for k in s["preferred_activities"])
    keyword = any(contains(t.get("name"), k) for k in s["preferred_keywords"])
    add("النشاط", 25, (0.8 * matched + 0.2 * keyword) if any(acts) else None)
    if t.get("regions") or t.get("cities") or t.get("place_details"):
        city = any(contains(c, p) for c in t.get("cities") or [] for p in s["preferred_cities"])
        add("الموقع", 20, 1 if city else 0.8 if is_makkah(t) else 0)
    if s.get("experience_terms"):
        add("الخبرة", 15, any(contains(t.get("name"), k) for k in s["experience_terms"]))
    if s.get("max_project_value") and t.get("estimated_value"):
        add("القدرة المالية", 15, float(t["estimated_value"]) <= s["max_project_value"])
    m = re.fullmatch(r"(\d+)\s*(يوم|شهر|سنة|أسبوع)", t.get("contract_duration") or "")
    if m and s.get("max_contract_days"):
        days = int(m[1]) * {"يوم":1, "شهر":30, "سنة":365, "أسبوع":7}[m[2]]
        add("المدة", 10, days <= s["max_contract_days"])
    if deadline:
        add("وقت الإعداد", 10, min(1, max(0,(deadline-now).total_seconds()/86400/max(1,s["min_days_left"]))))
    add("التفضيلات", 5, fit.score / 100)
    coverage = sum(x[1] for x in factors)
    score = round(100 * sum(w*v for _,w,v in factors) / coverage)
    excluded = any(contains(t.get("name"), k) for k in s["excluded_keywords"])
    eligible = bool(deadline and deadline > now and fit.class_status in ("ok", "not_required")
                    and matched and not excluded and fit.candidate)
    return dict(score=score, coverage=coverage, eligible=eligible,
                review=fit.class_status == "unknown" or not deadline or not any(acts))
