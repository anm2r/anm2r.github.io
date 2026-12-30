"""ربط الجولة بالتنبيهات والتقرير اليومي."""
from __future__ import annotations

import hashlib
import logging
import sqlite3
from datetime import date, datetime

from . import report as report_mod
from . import scoring, settings as settings_mod, timeutil
from .db import kv_get, kv_set, row_to_dict
from .rounds import ALERT_PENDING, RoundResult, queue_alerts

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


def reminder_events(t, now):
    end = timeutil.from_iso(t["deadline"])
    if not end or end <= now:
        return
    hours = (end - now).total_seconds() / 3600
    for limit, stage, label in [(3, "h3", "3 ساعات"), (24, "d1", "24 ساعة"),
                                (72, "d3", "3 أيام"), (168, "d7", "7 أيام")]:
        if hours <= limit:
            if (end.date()-now.date()).days == 1:
                label += " (غدًا)"
            yield f"reminder:{stage}:{t['deadline']}", f"يغلق التقديم خلال {label} أو أقل", end
            break
    enquiry = timeutil.from_iso(t["last_enquiry"])
    if enquiry and 0 < (enquiry - now).total_seconds() <= 48 * 3600:
        yield f"enquiry:48:{t['last_enquiry']}", "تنتهي الاستفسارات خلال 48 ساعة أو أقل", enquiry


def deadline_reminders(con, s, notifier, public_url, run_id):
    """Notify at the first scan inside a window, never replay earlier stages."""
    from .rounds import applying_refs
    sent, now = [], timeutil.now()
    for ref in applying_refs(con) - set(s.get("muted_tenders", [])):
        t = con.execute("SELECT * FROM tenders WHERE ref=?", (ref,)).fetchone()
        if not t:
            continue
        for fp, title, at in reminder_events(t, now):
            if _alerted(con, ref, fp):
                continue
            kind = fp.split(":")[0]
            label = timeutil.ar_datetime(at)
            ch = notifier.short_alert(s, f"{title} | {t['name'][:65]}",
                                      f"{t['agency']} · {label}", f"{public_url}/t/{ref}", f"{kind}-{ref}")
            if ch:
                con.execute("INSERT INTO alerts(ref,kind,fingerprint,sent_at,channels,run_id) VALUES(?,?,?,?,?,?)",
                            (ref, kind, fp, timeutil.iso(now), ",".join(ch), run_id))
                sent.append({"ref": ref, "kind": kind, "channels": ch})
    return sent


def _pending(con) -> list[dict]:
    """المنافسات الجديدة التي لم يُحسم تنبيهها وما زالت مفتوحة."""
    now, out = timeutil.now(), []
    for ref in kv_get(con, ALERT_PENDING) or []:
        t = row_to_dict(con.execute("SELECT * FROM tenders WHERE ref=?", (ref,)).fetchone())
        if not t:
            continue
        end = timeutil.from_iso(t["deadline"])
        if end is None or end > now:
            out.append(t)
    return out


def _keep_unread(con) -> None:
    """يبقى في الانتظار ما لم تُقرأ تفاصيله ولم يُنبَّه إليه."""
    done = {r["ref"] for r in con.execute("SELECT ref FROM alerts WHERE kind='new_fit'")}
    kv_set(con, ALERT_PENDING, [t["ref"] for t in _pending(con) if not t["details_ok"] and t["ref"] not in done])


def new_fit_alerts(con: sqlite3.Connection, s: dict, notifier, public_url: str, run_id: int | None = None) -> list[dict]:
    """تنبيه الفرص الجديدة عالية الملاءمة: بعد الجولة، وبعد الاستكمال لما تأخرت قراءة تفاصيله.
    ما لم يُقرأ تصنيفه لا يمكن الحكم عليه، فيبقى في الانتظار حتى تُقرأ تفاصيله أو يُغلق."""
    if not s["alerts_enabled"]:
        return []
    sent: list[dict] = []
    model = scoring.train(con)
    now = timeutil.iso(timeutil.now())
    muted = set(s.get("muted_tenders", []))
    for t in _pending(con):
        ref = t["ref"]
        if ref in muted:
            continue
        fit = scoring.evaluate(t, s, model)
        priority = scoring.priority(t, s, fit)
        if s.get("smart_alerts"):
            if fit.score < s["alert_min_score"] or not priority["eligible"] or (priority["score"] < 90 and not (fit.candidate and scoring.is_makkah(t))):
                continue
        elif not fit.candidate or fit.score < s["alert_min_score"]:
            continue
        fp = fingerprint(t)
        if _alerted(con, ref, fp):
            continue
        dl = timeutil.deadline_label(timeutil.from_iso(t["deadline"]))
        duration = t.get("contract_duration") or "قيد الجلب"
        body = f"مدة التنفيذ {duration} · {t['agency']}\n{fit.class_label}\nآخر موعد: {dl}"
        metric = f"أولوية {priority['score']}" if s.get("smart_alerts") else f"ملاءمة {fit.score}"
        ch = notifier.short_alert(s, f"فرصة مناسبة ({metric}): {t['name'][:70]}", body,
                                  f"{public_url}/t/{ref}", f"t-{ref}")
        if ch:
            con.execute("INSERT INTO alerts(ref,kind,fingerprint,sent_at,channels,run_id) VALUES(?,?,?,?,?,?)",
                        (ref, "new_fit", fp, now, ",".join(ch), run_id))
            sent.append({"ref": ref, "kind": "new_fit", "channels": ch})
    _keep_unread(con)
    return sent


def after_round(con: sqlite3.Connection, s: dict, res: RoundResult, notifier, public_url: str,
                is_final: bool) -> list[dict]:
    """تنبيهات ما بعد الجولة. تعيد قائمة التنبيهات المرسلة."""
    if not s["alerts_enabled"]:
        kv_set(con, ALERT_PENDING, [])          # حتى لا تنهال تنبيهات قديمة عند إعادة تفعيلها
        return []
    if not res.ok:
        return []                               # الجديد يبقى في قائمة الانتظار حتى جولة ناجحة
    queue_alerts(con, res.new_refs)
    # تذكيرات «سأتقدم لها» قبل الإغلاق تُرسل في أي جولة (حتى الختامية)
    sent = deadline_reminders(con, s, notifier, public_url, res.run_id)
    if is_final and not s["alert_after_final_round"]:
        # التقرير يلي الجولة الختامية ويغطي ما قُرئت تفاصيله؛ وما لم تُقرأ يُنبَّه إليه عند اكتماله
        _keep_unread(con)
        return sent
    now = timeutil.iso(timeutil.now())
    muted = set(s.get("muted_tenders", []))

    # 1) فرصة جديدة عالية الملاءمة
    sent += new_fit_alerts(con, s, notifier, public_url, res.run_id)

    # 2) تغير شرط تصنيف أو موعد إغلاق منافسة أتابعها
    if s["alert_on_followed_changes"]:
        by_ref: dict[str, list[dict]] = {}
        for c in res.changes:
            by_ref.setdefault(c["ref"], []).append(c)
        for ref, cs in by_ref.items():
            if ref in muted:
                continue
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
