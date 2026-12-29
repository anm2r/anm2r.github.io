"""التقرير اليومي: يجمع حصيلة الجولات الخمس بعد الجولة الختامية، مع إزالة التكرار بالرقم المرجعي.

نافذة التقرير = (لحظة إغلاق التقرير السابق، لحظة إغلاق هذا التقرير]. كل منافسة تُحسب مرة واحدة
بحسب أول جولة رصدتها، فالتي ظهرت في ثلاث جولات تُعد مرة واحدة، وما اكتُشف في الجولة الختامية
نفسها يدخل لأن التقرير يُغلق بعد اكتمالها.
"""
from __future__ import annotations

import json
import sqlite3
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, select_autoescape

from . import scoring, timeutil
from .db import row_to_dict
from .etimad import details_url, main_activity
from .settings import DECISIONS, final_time

TEMPLATES = Path(__file__).parent / "templates"
_env = Environment(loader=FileSystemLoader(TEMPLATES), autoescape=select_autoescape(["html"]))


@dataclass
class DayReport:
    report_date: date
    coverage: str                         # full | partial | failed
    window_from: datetime | None
    cutoff: datetime
    last_success: datetime | None
    final_ok: bool
    rounds_ok: int
    rounds_failed: int
    sweep_incomplete: bool = False
    new: list[dict] = field(default_factory=list)
    candidates: list[dict] = field(default_factory=list)
    makkah: list[dict] = field(default_factory=list)
    other_regions: list[tuple[str, int]] = field(default_factory=list)
    other_top: list[dict] = field(default_factory=list)
    changes: list[dict] = field(default_factory=list)
    public_url: str = ""

    @property
    def subject(self) -> str:
        s = (f"راصد اعتماد | {timeutil.ar_date(self.report_date)} | {len(self.new)} فرصة جديدة | "
             f"{len(self.candidates)} مرشحة")
        if self.coverage == "partial":
            s += " | تغطية جزئية"
        return s


def place_label(t: dict) -> str:
    """المنطقة والمدينة باختصار؛ «التفاصيل» في اعتماد نص حر قد يكون طويلًا فلا يُستعمل إلا احتياطًا."""
    regions, cities = t.get("regions") or [], t.get("cities") or []
    if len(regions) > 3:
        mk = "، منها منطقة مكة المكرمة" if scoring.is_makkah(t) else ""
        return f"{len(regions)} مناطق{mk}"
    if regions or cities:
        return "، ".join(regions + cities[:4]) + (" وغيرها" if len(cities) > 4 else "")
    d = (t.get("place_details") or "").strip()
    return (d[:80] + "…" if len(d) > 80 else d) or "غير محدد"


def _activity_id(t: dict):
    try:
        return json.loads(t.get("raw") or "{}").get("tenderActivityId")
    except (ValueError, AttributeError):
        return None


def enrich(t: dict, s: dict, model, public_url: str, feedback: dict | None = None, ref_time=None) -> dict:
    fit = scoring.evaluate(t, s, model, ref_time)
    dl = timeutil.from_iso(t.get("deadline"))
    return {
        **t,
        "main_activity": main_activity(_activity_id(t), t.get("activity")),
        "score": fit.score,
        "priority": scoring.priority(t, s, fit, ref_time),
        "candidate": fit.candidate,
        "class_status": scoring.display_class_status(fit.class_status),
        "class_label": fit.class_label,
        "fit_reasons": fit.reasons,
        "deadline_label": timeutil.deadline_label(dl, ref_time),
        "days_left": timeutil.days_left(dl, ref_time),
        "is_makkah": scoring.is_makkah(t),
        "category": (cat := scoring.category(t)),
        "category_label": scoring.CATEGORIES[cat],
        "place": place_label(t),
        "etimad_url": details_url(t["id_str"]) if t.get("id_str") else "https://tenders.etimad.sa",
        "rate_url": f"{public_url}/t/{t['ref']}",
        "decision": (feedback or {}).get("decision"),
        "decision_label": DECISIONS.get((feedback or {}).get("decision") or "", ""),
    }


def _last_report_cutoff(con, before: datetime | None = None) -> datetime | None:
    q = "SELECT cutoff FROM reports WHERE kind='daily' AND (sent_at IS NOT NULL OR channels IN ('ntfy','push','push,ntfy'))"
    args: tuple = ()
    if before:
        q += " AND cutoff < ?"
        args = (timeutil.iso(before),)
    r = con.execute(q + " ORDER BY cutoff DESC LIMIT 1", args).fetchone()
    return timeutil.from_iso(r["cutoff"]) if r else None


def build(con: sqlite3.Connection, s: dict, d: date, public_url: str, cutoff: datetime | None = None) -> DayReport:
    cutoff = cutoff or timeutil.now()
    window_from = _last_report_cutoff(con, before=cutoff)
    day_start, day_end = timeutil.day_window(d)
    runs = con.execute("SELECT * FROM runs WHERE kind!='test' AND started_at>=? AND started_at<? AND started_at<=?",
                       (timeutil.iso(day_start), timeutil.iso(day_end), timeutil.iso(cutoff))).fetchall()
    ok_runs = [r for r in runs if r["status"] == "ok"]
    fin = final_time(s)
    final_ok = any(r["slot_time"] == fin and r["slot_date"] == d.isoformat() for r in ok_runs)
    last_ok = max((timeutil.from_iso(r["started_at"]) for r in ok_runs), default=None)
    if last_ok is None:
        r = con.execute("SELECT started_at FROM runs WHERE status='ok' AND started_at<=? ORDER BY started_at DESC "
                        "LIMIT 1", (timeutil.iso(cutoff),)).fetchone()
        last_any = timeutil.from_iso(r["started_at"]) if r else None
    else:
        last_any = last_ok
    sweep_incomplete = not final_ok and any(r["status"] == "partial" for r in runs)
    coverage = "full" if final_ok else ("partial" if ok_runs or sweep_incomplete else "failed")

    q = "SELECT * FROM tenders WHERE first_seen_at<=?"
    args: list = [timeutil.iso(cutoff)]
    if window_from:
        q += " AND first_seen_at>?"
        args.append(timeutil.iso(window_from))
    else:
        q += " AND first_seen_at>=?"
        args.append(timeutil.iso(day_start))
    model = scoring.train(con)
    fb = {r["ref"]: dict(r) for r in con.execute("SELECT * FROM feedback")}
    new = [enrich(row_to_dict(r), s, model, public_url, fb.get(r["ref"]), cutoff)
           for r in con.execute(q, args).fetchall()]
    new.sort(key=lambda x: (-x["score"], x["days_left"] if x["days_left"] is not None else 999))

    rep = DayReport(report_date=d, coverage=coverage, window_from=window_from, cutoff=cutoff,
                    last_success=last_any, final_ok=final_ok, rounds_ok=len(ok_runs),
                    rounds_failed=len({(r["slot_time"]) for r in runs if r["status"] == "failed"} -
                                      {(r["slot_time"]) for r in ok_runs}),
                    sweep_incomplete=sweep_incomplete, new=new, public_url=public_url)
    rep.candidates = [t for t in new if t["candidate"] and t["decision"] != "not_fit"]
    rep.makkah = [t for t in new if t["is_makkah"]]
    others = [t for t in new if not t["is_makkah"]]
    cnt = Counter((t["regions"][0] if t.get("regions") else "منطقة غير محددة") for t in others)
    rep.other_regions = cnt.most_common()
    rep.other_top = [t for t in others if t["score"] >= s["candidate_min_score"] and not t["candidate"]][:5]
    ch = con.execute(
        "SELECT c.*, t.name FROM tender_changes c JOIN tenders t ON t.ref=c.ref WHERE c.detected_at<=?"
        + (" AND c.detected_at>?" if window_from else " AND c.detected_at>=?"),
        (timeutil.iso(cutoff), timeutil.iso(window_from or day_start))).fetchall()
    rep.changes = [{**dict(r), "old": timeutil.change_value(r["field"], r["old"]),
                    "new": timeutil.change_value(r["field"], r["new"])} for r in ch]
    return rep


def coverage_line(rep: DayReport) -> str:
    last = timeutil.ar_datetime(rep.last_success) if rep.last_success else "لا يوجد"
    if rep.coverage == "full":
        return f"تغطية كاملة لجولات اليوم — آخر فحص ناجح: {last}"
    if rep.coverage == "partial":
        reason = "لم يكتمل المسح الشامل" if rep.sweep_incomplete else "لم تكتمل الجولة الختامية"
        return f"تغطية جزئية — {reason}. آخر فحص ناجح: {last}"
    return f"تعذر الرصد اليوم — لم تنجح أي جولة. آخر فحص ناجح: {last}"


def render_email(rep: DayReport, s: dict) -> tuple[str, str]:
    ctx = {"r": rep, "s": s, "coverage_line": coverage_line(rep), "ar_date": timeutil.ar_date,
           "ar_datetime": timeutil.ar_datetime, "full_list_url": f"{rep.public_url}/day/{rep.report_date}",
           "app_url": rep.public_url}
    html = _env.get_template("report_email.html").render(**ctx)
    text = _env.get_template("report_email.txt").render(**ctx)
    return html, text


def render_failure(rep: DayReport) -> tuple[str, str, str]:
    subject = f"راصد اعتماد | {timeutil.ar_date(rep.report_date)} | تعذر الرصد"
    ctx = {"r": rep, "coverage_line": coverage_line(rep), "ar_datetime": timeutil.ar_datetime,
           "app_url": rep.public_url}
    return subject, _env.get_template("failure_email.html").render(**ctx), coverage_line(rep)
