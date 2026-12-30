"""العامل المستقل: ينفذ الجولات في مواعيدها بتوقيت مكة ويرسل التقرير بعد الجولة الختامية.

- يقرأ المواعيد من الإعدادات في كل دورة، فأي تعديل من شاشة الإعدادات يسري دون إعادة تشغيل.
- كل موعد يُنفَّذ مرة واحدة يوميًا؛ إن تعذر يُعاد حتى round_retry_attempts خلال مهلة الموعد.
- إن فات موعدٌ بسبب توقف الخادم ينفَّذ متأخرًا ضمن slot_grace_minutes، وإلا يُترك لأن الجولة
  التالية تستأنف من آخر فحص ناجح فلا يضيع شيء.
- بعد الجولة الختامية (نجحت أو تعذرت) يُرسل تقرير اليوم: كامل، أو «تغطية جزئية»، أو «تعذر الرصد».
"""
from __future__ import annotations

import asyncio
import logging
import sqlite3
from datetime import datetime, timedelta

from . import pipeline, settings as settings_mod, timeutil
from .config import Infra
from .db import kv_get, kv_set
from .rounds import PROGRESS, RoundResult, backlog_count, enrich_backlog, run_round

log = logging.getLogger("rased.scheduler")


def slot_state(con: sqlite3.Connection, d: str, hhmm: str) -> tuple[bool, int, datetime | None]:
    """(نجح؟، عدد المحاولات، وقت آخر محاولة)"""
    rows = con.execute("SELECT status, started_at FROM runs WHERE kind='scheduled' AND slot_date=? AND slot_time=?",
                       (d, hhmm)).fetchall()
    ok = any(r["status"] == "ok" for r in rows)
    last = max((timeutil.from_iso(r["started_at"]) for r in rows), default=None)
    return ok, len(rows), last


def due_slots(con, s: dict, now: datetime) -> list[tuple[str, int]]:
    """المواعيد المستحقة الآن: [(HH:MM, رقم المحاولة)]"""
    if now.weekday() not in s["schedule_days"]:
        return []
    d = now.date()
    out = []
    for hhmm in sorted(s["schedule_times"]):
        slot = timeutil.at(d, hhmm)
        if now < slot or now > slot + timedelta(minutes=s["slot_grace_minutes"]):
            continue
        ok, n, last = slot_state(con, d.isoformat(), hhmm)
        if ok or n >= s["round_retry_attempts"]:
            continue
        if last and now < last + timedelta(minutes=s["round_retry_minutes"]):
            continue
        out.append((hhmm, n + 1))
    return out


def report_due(con, s: dict, now: datetime) -> bool:
    """يُستحق التقرير بعد حسم الجولة الختامية: نجاحها، أو استنفاد محاولاتها، أو انقضاء مهلتها."""
    if now.weekday() not in s["schedule_days"]:
        return False
    d = now.date()
    fin = settings_mod.final_time(s)
    slot = timeutil.at(d, fin)
    if now < slot or pipeline.report_sent(con, d):
        return False
    ok, n, last = slot_state(con, d.isoformat(), fin)
    settled = ok or n >= s["round_retry_attempts"] or now > slot + timedelta(minutes=s["slot_grace_minutes"])
    if not settled:
        return False
    # إعادة محاولة إرسال البريد كل 15 دقيقة عند تعذره، حتى نهاية اليوم
    r = con.execute("SELECT MAX(cutoff) c FROM reports WHERE kind='daily' AND report_date=?", (d.isoformat(),)).fetchone()
    if r and r["c"] and now < timeutil.from_iso(r["c"]) + timedelta(minutes=15):
        return False
    return True


async def _guarded_round(con, s, source_factory, clock, **kw):
    """جولة بحد زمني صارم: إن تجاوزته (تعلّق المتصفح أو الشبكة) تُسجَّل متعذرة ولا يبقى المؤشر يدور."""
    async with source_factory() as src:
        try:
            return await asyncio.wait_for(run_round(con, src, s, clock=clock, **kw),
                                          timeout=s["round_timeout_minutes"] * 60)
        except asyncio.TimeoutError:
            log.error("تجاوزت الجولة %s دقيقة — أُوقفت", s["round_timeout_minutes"])
            con.execute("UPDATE runs SET status='failed', finished_at=?, error=? WHERE status='running'",
                        (timeutil.iso(clock()), f"أُوقفت الجولة بعد تجاوز {s['round_timeout_minutes']} دقيقة"))
            kv_set(con, PROGRESS, None)
            return RoundResult(run_id=0, ok=False, error="timeout")


def _round_wanted(con, s, clock) -> bool:
    """هل طُلبت جولة فورية أو حان موعد جولة؟ (لإيقاف الاستكمال في الخلفية فورًا)"""
    return bool(kv_get(con, "manual_request")) or bool(due_slots(con, s, clock()))


async def tick(con, infra: Infra, notifier, source_factory, clock=timeutil.now, background: bool = False, market_scan=None) -> dict:
    """دورة واحدة من العامل (قابلة للاختبار بساعة وهمية)."""
    s = settings_mod.get_all(con)
    now = clock()
    did: dict = {"rounds": [], "report": None, "backlog": None}
    fin = settings_mod.final_time(s)
    for hhmm, attempt in due_slots(con, s, now):
        res = await _guarded_round(con, s, source_factory, clock, slot_date=now.date().isoformat(),
                                   slot_time=hhmm, kind="scheduled", attempt=attempt)
        pipeline.after_round(con, s, res, notifier, infra.public_url, is_final=(hhmm == fin))
        did["rounds"].append((hhmm, res.ok))
    if kv_get(con, "manual_request"):
        # يبقى الطلب قائمًا حتى تنتهي الجولة، فلا تظهر الواجهة «خاملة» بين جولة مجدولة والجولة الفورية
        try:
            res = await _guarded_round(con, s, source_factory, clock, kind="manual")
        finally:
            kv_set(con, "manual_request", None)
        pipeline.after_round(con, s, res, notifier, infra.public_url, is_final=False)
        did["rounds"].append(("manual", res.ok))
    now = clock()
    kv_set(con, "worker_heartbeat", timeutil.iso(now))
    if market_scan and did["rounds"]:
        await market_scan(con, s, notifier, infra.public_url, now)
    if report_due(con, s, now):
        rep = pipeline.send_daily_report(con, s, now.date(), notifier, infra.public_url, cutoff=now)
        did["report"] = rep.coverage
    # استكمال التفاصيل المتأخرة في الخلفية، على دفعة قصيرة تتوقف فور طلب جولة
    if background and not did["rounds"] and backlog_count(con):
        async with source_factory() as src:
            try:
                did["backlog"] = await asyncio.wait_for(
                    enrich_backlog(con, src, s["backlog_chunk_minutes"],
                                   should_stop=lambda: _round_wanted(con, s, clock), clock=clock),
                    timeout=s["backlog_chunk_minutes"] * 60 + 120)
            except asyncio.TimeoutError:
                log.warning("تعلّقت دفعة الاستكمال في الخلفية — أُوقفت")
        pipeline.new_fit_alerts(con, s, notifier, infra.public_url)      # ما اكتملت تفاصيله الآن
    return did


async def run_forever(con, infra: Infra, notifier, source_factory, interval: float = 5.0):
    # 5 ثوانٍ حتى يبدأ زر «رصد الآن» فورًا تقريبًا؛ الدورة مجرد قراءات SQLite خفيفة.
    log.info("بدء العامل — التوقيت Asia/Riyadh")
    from .rounds import close_stale_runs
    n = close_stale_runs(con)
    if n:
        log.warning("سُجّلت %s جولة منقطعة كمتعذرة", n)
    from .markets import scan
    while True:
        try:
            await tick(con, infra, notifier, source_factory, background=True, market_scan=scan)
        except Exception:  # noqa: BLE001
            log.exception("خطأ غير متوقع في دورة العامل")
        await asyncio.sleep(interval)
