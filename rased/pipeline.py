"""ربط الجولة بالتنبيهات والتقرير اليومي."""
from __future__ import annotations

import hashlib
import logging
import sqlite3
from datetime import date, datetime

from . import report as report_mod
from . import scoring, settings as settings_mod, timeutil
from .db import kv_get, kv_set, row_to_dict
from .rounds import RoundResult

log = logging.getLogger("rased.pipeline")


def fingerprint(t: dict) -> str:
    """بصمة «التغيير المؤثر»: لا يتكرر تنبيه الفرصة نفسها إلا إن تغير موعد الإغلاق أو شرط التصنيف."""
    return hashlib.sha1(f"{t.get('deadline')}|{t.get('classification')}".encode()).hexdigest()[:16]


def _alerted(con, ref: str, fp: str) -> bool:
    return con.execute("SELECT 1 FROM alerts WHERE ref=? AND fingerprint=?", (ref, fp)).fetchone() is not None


def _fmt_change(c: dict) -> str:
    if c["field"] == "deadline":
        o, n = timeutil.from_iso(c["old"]), timeutil.from_iso(c["new"])
        return f"تغيّر موعد الإغلاق: {timeutil.ar_datetime(o)} ← {timeutil.ar_datetime(n)}"
    return f"تغيّر شرط التصنيف: {c['old'] or '—'} ← {c['new'] or '—'}"


def _reminder_stage(days: int | None) -> tuple[str, str] | None:
    """مرحلة التذكير: بعد 3 أيام أو أقل، ثم غدًا، ثم اليوم — كلٌّ مرة واحدة."""
    if days is None or days < 0:
        return None
    if days == 0:
        return "d0", "يُغلق التقديم اليوم"
    if days == 1:
        return "d1", "يُغلق التقديم غدًا"
    if days <= 3:
        return "d3", f"يُغلق التقديم خلال {days} أيام"
    return None


def deadline_reminders(con: sqlite3.Connection, s: dict, notifier, public_url: str, run_id) -> list[dict]:
    """تذكير بالمنافسات التي «سأتقدم لها» قبل إغلاقها."""
    from .rounds import applying_refs
    refs = applying_refs(con)
    if not refs:
        return []
    sent, now = [], timeutil.now()
    q = ",".join("?" * len(refs))
    for t in con.execute(f"SELECT * FROM tenders WHERE ref IN ({q})", tuple(refs)).fetchall():
        dl = timeutil.from_iso(t["deadline"])
        if not dl or dl < now:
            continue
        stage = _reminder_stage(timeutil.days_left(dl, now))
        fp = f"reminder:{stage[0]}:{t['deadline']}" if stage else ""   # تمديد الموعد يعيد التذكيرات
        if not stage or _alerted(con, t["ref"], fp):
            continue
        ch = notifier.short_alert(s, f"تذكير — {stage[1]}: {t['name'][:70]}",
                                  f"{t['agency']}\nآخر موعد: {timeutil.deadline_label(dl, now)}",
                                  f"{public_url}/t/{t['ref']}", f"r-{t['ref']}")
        if ch:
            con.execute("INSERT INTO alerts(ref,kind,fingerprint,sent_at,channels,run_id) VALUES(?,?,?,?,?,?)",
                        (t["ref"], "reminder", fp, timeutil.iso(now), ",".join(ch), run_id))
            sent.append({"ref": t["ref"], "kind": "reminder", "channels": ch})
    return sent


def after_round(con: sqlite3.Connection, s: dict, res: RoundResult, notifier, public_url: str,
                is_final: bool) -> list[dict]:
    """تنبيهات ما بعد الجولة. تعيد قائمة التنبيهات المرسلة."""
    if not res.ok or not s["alerts_enabled"]:
        return []
    # تذكيرات «سأتقدم لها» قبل الإغلاق تُرسل في أي جولة (حتى الختامية)
    sent = deadline_reminders(con, s, notifier, public_url, res.run_id)
    if is_final and not s["alert_after_final_round"]:
        return sent
    model = scoring.train(con)
    now = timeutil.iso(timeutil.now())

    # 1) فرصة جديدة عالية الملاءمة
    for ref in res.new_refs:
        t = row_to_dict(con.execute("SELECT * FROM tenders WHERE ref=?", (ref,)).fetchone())
        fit = scoring.evaluate(t, s, model)
        if not fit.candidate or fit.score < s["alert_min_score"]:
            continue
        fp = fingerprint(t)
        if _alerted(con, ref, fp):
            continue
        dl = timeutil.deadline_label(timeutil.from_iso(t["deadline"]))
        body = f"{t['agency']}\n{fit.class_label}\nآخر موعد: {dl}"
        ch = notifier.short_alert(s, f"فرصة مناسبة ({fit.score}): {t['name'][:70]}", body,
                                  f"{public_url}/t/{ref}", f"t-{ref}")
        if ch:
            con.execute("INSERT INTO alerts(ref,kind,fingerprint,sent_at,channels,run_id) VALUES(?,?,?,?,?,?)",
                        (ref, "new_fit", fp, now, ",".join(ch), res.run_id))
            sent.append({"ref": ref, "kind": "new_fit", "channels": ch})

    # 2) تغير شرط تصنيف أو موعد إغلاق منافسة أتابعها
    if s["alert_on_followed_changes"]:
        by_ref: dict[str, list[dict]] = {}
        for c in res.changes:
            by_ref.setdefault(c["ref"], []).append(c)
        for ref, cs in by_ref.items():
            t = row_to_dict(con.execute("SELECT * FROM tenders WHERE ref=?", (ref,)).fetchone())
            fp = fingerprint(t)
            if _alerted(con, ref, fp):
                continue
            body = "\n".join(_fmt_change(c) for c in cs)
            ch = notifier.short_alert(s, f"تغيير في منافسة تتابعها: {t['name'][:70]}", body,
                                      f"{public_url}/t/{ref}", f"t-{ref}")
            if ch:
                con.execute("INSERT INTO alerts(ref,kind,fingerprint,sent_at,channels,run_id) VALUES(?,?,?,?,?,?)",
                            (ref, "change", fp, now, ",".join(ch), res.run_id))
                sent.append({"ref": ref, "kind": "change", "channels": ch})
    return sent


def report_sent(con, d: date) -> bool:
    return con.execute("SELECT 1 FROM reports WHERE kind='daily' AND report_date=? AND (sent_at IS NOT NULL OR channels IN ('ntfy','push','push,ntfy'))",
                       (d.isoformat(),)).fetchone() is not None


def send_daily_report(con: sqlite3.Connection, s: dict, d: date, notifier, public_url: str,
                      cutoff: datetime | None = None, kind: str = "daily") -> report_mod.DayReport:
    cutoff = cutoff or timeutil.now()
    rep = report_mod.build(con, s, d, public_url, cutoff)
    channels, err = [], None
    mobile = s.get("mobile_only", False)
    subject = rep.subject
    if not mobile:
        try:
            if rep.coverage == "failed":
                subject, html, text = report_mod.render_failure(rep)
            else:
                subject = rep.subject
                html, text = report_mod.render_email(rep, s)
            if kind == "test":
                subject = "[تجريبي] " + subject
            notifier.email(s, subject, html, text)
            channels.append("email")
        except Exception as e:  # noqa: BLE001
            err = f"{type(e).__name__}: {e}"
            log.error("تعذر إرسال التقرير: %s", err)
            subject = rep.subject
    if (kind == "daily" and not kv_get(con, f"report_notice:{d.isoformat()}")) or (mobile and kind == "test"):
        title = "تعذر الرصد اليوم" if rep.coverage == "failed" else \
            f"تقرير اليوم: {len(rep.new)} جديدة، {len(rep.candidates)} مرشحة"
        body = report_mod.coverage_line(rep)
        pushed = notifier.push_report_notice(s, title, body, f"{public_url}/today")
        if pushed and kind == "daily":
            kv_set(con, f"report_notice:{d.isoformat()}", timeutil.iso(cutoff))
        channels += pushed
    sent_ok = bool(channels) if mobile else "email" in channels
    if mobile and not sent_ok:
        err = "تعذّر إرسال إشعار الجوال"
    con.execute(
        """INSERT INTO reports(report_date,kind,coverage,window_from,cutoff,last_success,new_count,cand_count,subject,
               sent_at,channels,error) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
        (d.isoformat(), kind, rep.coverage, timeutil.iso(rep.window_from), timeutil.iso(cutoff),
         timeutil.iso(rep.last_success), len(rep.new), len(rep.candidates), subject,
         timeutil.iso(timeutil.now()) if sent_ok else None, ",".join(channels), err))
    return rep


def current_settings(con) -> dict:
    return settings_mod.get_all(con)
