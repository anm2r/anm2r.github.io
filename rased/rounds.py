"""جولة البحث: جلب المنشور منذ آخر فحص ناجح، قراءة التفاصيل، ورصد تغيّرات ما أتابعه."""
from __future__ import annotations

import json
import logging
import os
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from . import timeutil
from .db import kv_get, kv_set, row_to_dict
from .etimad import AREAS, Relations, Source, normalize_item

log = logging.getLogger("rased.rounds")

WATERMARK = "last_success_at"          # وقت بدء آخر جولة ناجحة (بتوقيت مكة)


@dataclass
class RoundResult:
    run_id: int
    ok: bool
    new_refs: list[str] = field(default_factory=list)
    changes: list[dict] = field(default_factory=list)
    backfilled: list[str] = field(default_factory=list)   # أُضيفت في أول مسح شامل (بلا تنبيهات فردية)
    fetched: int = 0
    error: str | None = None


def last_success(con: sqlite3.Connection) -> datetime | None:
    return timeutil.from_iso(kv_get(con, WATERMARK))


def close_stale_runs(con: sqlite3.Connection) -> int:
    """جولات بقيت «جارية» بسبب انقطاع العامل تُسجَّل متعذرة عند بدء التشغيل."""
    cur = con.execute("UPDATE runs SET status='failed', error='انقطعت الجولة (إعادة تشغيل العامل أو الخادم)', "
                      "finished_at=? WHERE status='running'", (timeutil.iso(timeutil.now()),))
    return cur.rowcount


def followed_env() -> set[str]:
    """RASED_FOLLOWED: قائمة «سأتقدم لها» القادمة من جهازك إلى أسرار GitHub (لا تُحفظ في المستودع العام)."""
    raw = os.environ.get("RASED_FOLLOWED", "").lstrip("﻿").strip()
    if not raw:
        return set()
    try:
        return {str(x).strip() for x in json.loads(raw) if str(x).strip()}
    except ValueError:
        log.warning("RASED_FOLLOWED ليس قائمة JSON صالحة — تُجوهل")
        return set()


def applying_refs(con: sqlite3.Connection) -> set[str]:
    """«سأتقدم لها»: من تقييماتك المحلية ومن قائمة GitHub."""
    local = {r["ref"] for r in con.execute("SELECT ref FROM feedback WHERE decision='applying'")}
    return local | followed_env()


ALERT_PENDING = "alert_pending"        # جديدة لم يُحسم تنبيهها بعد (لم تكتمل تفاصيلها، أو انقطعت جولتها)


def queue_alerts(con: sqlite3.Connection, refs) -> None:
    kv_set(con, ALERT_PENDING, list(dict.fromkeys([*(kv_get(con, ALERT_PENDING) or []), *refs])))


def monitored_refs(con: sqlite3.Connection) -> list[str]:
    """المنافسات التي أتابعها (تناسبني/سأتقدم لها) + ما نُبّهت إليه ولم أرفضه، ولم يُغلق بعد."""
    now = timeutil.iso(timeutil.now())
    rows = con.execute(
        """SELECT DISTINCT t.ref FROM tenders t
           LEFT JOIN feedback f ON f.ref=t.ref
           WHERE (f.decision IN ('fits','applying')
                  OR (f.ref IS NULL AND t.ref IN (SELECT ref FROM alerts WHERE kind='new_fit')))
             AND (t.deadline IS NULL OR t.deadline >= ?)""", (now,)).fetchall()
    refs = [r["ref"] for r in rows]
    env = followed_env() - set(refs)
    if env:
        q = ",".join("?" * len(env))
        refs += [r["ref"] for r in con.execute(
            f"SELECT ref FROM tenders WHERE ref IN ({q}) AND (deadline IS NULL OR deadline >= ?)", (*env, now))]
    return refs


def _apply_relations(con, ref: str, rel: Relations, at: str):
    con.execute(
        """UPDATE tenders SET classification=?, class_required=?, regions=?, cities=?, place_details=?,
               activities=?, details_ok=1, last_checked_at=? WHERE ref=?""",
        (rel.classification, None if rel.class_required is None else int(rel.class_required),
         json.dumps(rel.regions, ensure_ascii=False), json.dumps(rel.cities, ensure_ascii=False),
         rel.place_details, json.dumps(rel.activities, ensure_ascii=False), at, ref))


def _record_change(con, ref, fld, old, new, at, run_id) -> dict:
    con.execute("INSERT INTO tender_changes(ref,field,old,new,detected_at,run_id) VALUES(?,?,?,?,?,?)",
                (ref, fld, old, new, at, run_id))
    return {"ref": ref, "field": fld, "old": old, "new": new}


# ================================================================ التقدم والتفاصيل

PROGRESS = "round_progress"
_CORE_WORDS = ("مقاولات", "صيانة", "التشغيل", "إنشاءات", "تشييد")


def _progress(con, run_id, phase: str, done: int | None = None, total: int | None = None) -> None:
    """مرحلة الجولة الجارية لتعرضها الواجهة على زر «رصد الآن»."""
    kv_set(con, PROGRESS, {"run_id": run_id, "phase": phase, "done": done, "total": total,
                           "at": timeutil.iso(timeutil.now())})


def _core_prio(con, ref: str) -> int:
    r = con.execute("SELECT activity FROM tenders WHERE ref=?", (ref,)).fetchone()
    return 0 if r and any(w in (r["activity"] or "") for w in _CORE_WORDS) else 1


async def _read_details(con, src: Source, items, at: str, budget_end, clock, on_step=None, should_stop=None):
    """التصنيف ومكان التنفيذ بالتتابع (اعتماد يحدّ المعدل)، يُحفظ كلٌّ فور وصوله. يعيد (المتعذر، المنجز)."""
    failed = done = 0
    for ref, id_str in items:
        if clock() >= budget_end or (should_stop and should_stop()):
            break
        if on_step:
            on_step(done + 1, len(items))
        try:
            _apply_relations(con, ref, await src.relations(id_str), at)
        except Exception as e:  # noqa: BLE001
            failed += 1
            _note_fail(con, ref, clock().date().isoformat())
            log.warning("تعذرت تفاصيل %s: %s", ref, e)
        done += 1
    return failed, done


MAX_DETAIL_FAILS = 3      # منافسة تتعذر تفاصيلها 3 مرات تُترك بقية اليوم، ثم تُعاد مرة واحدة كل يوم


def _fail_state(con, ref: str, kind: str = "detail") -> tuple[int, str | None]:
    v = kv_get(con, f"{kind}_fail:{ref}")
    if isinstance(v, dict):
        return int(v.get("n") or 0), v.get("day")
    return int(v or 0), None           # الصيغة القديمة: عدد فقط


def _fail_count(con, ref: str, kind: str = "detail") -> int:
    return _fail_state(con, ref, kind)[0]


def _note_fail(con, ref: str, day: str, kind: str = "detail") -> None:
    kv_set(con, f"{kind}_fail:{ref}", {"n": _fail_count(con, ref, kind) + 1, "day": day})


def _gave_up(con, ref: str, today: str | None = None, kind: str = "detail") -> bool:
    """بلا منطقة ولا تصنيف لا تظهر المنافسة في «مكة» ولا «المرشحة»، فلا تُترك نهائيًا:
    بعد 3 محاولات متعذرة تُؤجَّل إلى اليوم التالي، وتُعاد بعدها محاولة واحدة يوميًا."""
    n, day = _fail_state(con, ref, kind)
    if n < MAX_DETAIL_FAILS:
        return False
    today = today or timeutil.now().date().isoformat()
    return day == today                # الصيغة القديمة (بلا يوم) تُعاد فورًا


async def _read_basic(con, src: Source, refs, budget_end, clock, should_stop=None) -> int:
    """مدة العقد وقيمة الكراسة من صفحة المنافسة."""
    done = 0
    for ref in refs:
        if clock() >= budget_end or (should_stop and should_stop()):
            break
        r = con.execute("SELECT id_str, basic_ok FROM tenders WHERE ref=?", (ref,)).fetchone()
        if not r or r["basic_ok"]:
            continue
        try:
            info = await src.basic_info(r["id_str"])
        except Exception as e:  # noqa: BLE001
            _note_fail(con, ref, clock().date().isoformat(), "basic")
            log.warning("تعذرت المعلومات الأساسية %s: %s", ref, e)
            continue
        if info is None:        # مصدر لا يدعمها
            break
        con.execute("UPDATE tenders SET contract_duration=?, booklet_price=COALESCE(?, booklet_price), basic_ok=1 "
                    "WHERE ref=?", (info.contract_duration, info.booklet_price, ref))
        done += 1
    return done


_OPEN = "(deadline IS NULL OR deadline>=?)"
_CORE_SQL = ("(CASE WHEN activity LIKE '%مقاولات%' OR activity LIKE '%صيانة%' OR activity LIKE '%التشغيل%' "
             "OR activity LIKE '%إنشاءات%' OR activity LIKE '%تشييد%' THEN 0 ELSE 1 END)")
# ترتيب الاستكمال: مكة أولًا، ثم المقاولات والصيانة، ثم الأقرب إغلاقًا (ما يُغلق قريبًا يُحتاج قبل غيره)
_PRIO_SQL = (f"(CASE WHEN COALESCE(regions,'') LIKE '%مكة%' THEN 0 ELSE 1 END), {_CORE_SQL}, "
             "COALESCE(deadline,'9999'), first_seen_at DESC")


def backlog_count(con, at: str | None = None) -> int:
    """منافسات مفتوحة لم تكتمل تفاصيلها (التصنيف أو مدة العقد)."""
    at = at or timeutil.iso(timeutil.now())
    rows = con.execute(f"SELECT ref, details_ok, basic_ok FROM tenders WHERE (details_ok=0 OR COALESCE(basic_ok,0)=0) AND {_OPEN}",
                       (at,)).fetchall()
    # ما تعذرت قراءته 3 مرات لا يُحسب متأخرًا بقية اليوم (التفاصيل والمعلومات الأساسية كلٌّ بعدّاده)
    day = at[:10]
    return sum(1 for r in rows if (not r["details_ok"] and not _gave_up(con, r["ref"], day))
               or (not r["basic_ok"] and not _gave_up(con, r["ref"], day, "basic")))


def _by_past_failures(con, items, ref_of, kind: str = "detail") -> list:
    """ما تكرر تعذره يُعاد بعد غيره، حتى لا يستهلك وقت الاستكمال قبل منافسات قابلة للقراءة."""
    return sorted(items, key=lambda x: _fail_count(con, ref_of(x), kind) >= MAX_DETAIL_FAILS)


async def enrich_backlog(con, src: Source, budget_minutes: float, should_stop=None, clock=timeutil.now) -> dict:
    """يستكمل في الخلفية تفاصيل المنافسات المفتوحة المتأخرة، على دفعات قصيرة بين الجولات.
    يتوقف فورًا إذا طُلبت جولة (should_stop)، والأولوية لأنشطة المقاولات والصيانة."""
    at = timeutil.iso(clock())
    day = clock().date().isoformat()
    end = clock() + timedelta(minutes=budget_minutes)
    rel = [(r["ref"], r["id_str"]) for r in con.execute(
        f"SELECT ref, id_str FROM tenders WHERE details_ok=0 AND {_OPEN} ORDER BY {_PRIO_SQL}",
        (at,)) if not _gave_up(con, r["ref"], day)]
    rel = _by_past_failures(con, rel, lambda x: x[0])
    _, d1 = await _read_details(con, src, rel, at, end, clock, should_stop=should_stop)
    basic = [r["ref"] for r in con.execute(
        f"SELECT ref FROM tenders WHERE COALESCE(basic_ok,0)=0 AND {_OPEN} "
        # ما قُرئت تفاصيله أولًا: صفحة غيره تتعذر غالبًا أيضًا، وكل محاولة متعذرة تستغرق نحو دقيقة
        f"ORDER BY details_ok DESC, {_PRIO_SQL}", (at,)) if not _gave_up(con, r["ref"], day, "basic")]
    basic = _by_past_failures(con, basic, lambda x: x, "basic")
    d2 = await _read_basic(con, src, basic, end, clock, should_stop=should_stop)
    left = backlog_count(con, at)
    kv_set(con, "backlog", {"left": left, "at": timeutil.iso(clock())})
    return {"details": d1, "basic": d2, "left": left}


async def run_round(con: sqlite3.Connection, src: Source, s: dict, *, slot_date: str | None = None,
                    slot_time: str | None = None, kind: str = "scheduled", attempt: int = 1,
                    clock=timeutil.now) -> RoundResult:
    started = clock()
    wm = last_success(con)
    since = (wm - timedelta(minutes=s["overlap_minutes"])) if wm else \
        started - timedelta(hours=s["initial_lookback_hours"])
    cur = con.execute(
        "INSERT INTO runs(slot_date,slot_time,kind,attempt,started_at,status,watermark_used) VALUES(?,?,?,?,?,?,?)",
        (slot_date or started.date().isoformat(), slot_time, kind, attempt, timeutil.iso(started), "running",
         timeutil.iso(wm)))
    run_id = cur.lastrowid
    res = RoundResult(run_id=run_id, ok=False)
    at = timeutil.iso(started)
    try:
        # ---------- 1) القائمة: من الأحدث حتى تجاوز آخر فحص ناجح
        seen: dict[str, dict] = {}
        oldest = None
        reached = False
        page = 0
        for page in range(1, s["max_pages"] + 1):
            _progress(con, run_id, "القائمة", page)
            items, _total = await src.list_page(page, s["page_size"])
            if not items:
                reached = True
                break
            for raw in items:
                it = normalize_item(raw)
                if not it["ref"]:
                    continue
                pub = timeutil.parse_etimad(it["published_at"])
                if pub and (oldest is None or pub < oldest):
                    oldest = pub
                # بعد أول فحص ناجح: كل ما لم يُرصد من قبل في الصفحات الممسوحة يُعد جديدًا، حتى لو
                # كان تاريخ تقديمه أقدم (منافسة اعتُمد نشرها متأخرًا). في أول تشغيل تُطبَّق فترة البداية.
                if wm is not None or pub is None or pub >= since:
                    seen.setdefault(it["ref"], {**it, "_raw": raw})
            if oldest is not None and oldest < since and page >= s["min_pages"]:
                reached = True
                break
        if not reached:
            raise RuntimeError(f"لم تصل الجولة إلى آخر فحص ناجح خلال {s['max_pages']} صفحة")

        # ---------- 1ب) المسح الشامل: كل المنافسات النشطة في مناطق الاهتمام مهما كان تاريخ نشرها
        # (القائمة الزمنية أعلاه لا تلتقط منافسة نُشرت قبل بدء الرصد وما زالت مفتوحة)
        areas = s.get("sweep_area_ids") or []
        first_sweep = not kv_get(con, "sweep_done")
        sweep_complete = True
        if areas:
            area_name = AREAS.get(areas[0]) if len(areas) == 1 else None
            got, total = 0, None
            sweep_refs = set()
            sweep_complete = False
            for spage in range(1, s["sweep_max_pages"] + 1):
                _progress(con, run_id, "المسح الشامل", spage,
                          -(-total // s["page_size"]) if spage > 1 and total else None)
                items, page_total = await src.active_page(areas, spage, s["page_size"])
                if page_total is not None:
                    total = page_total
                if not items:
                    sweep_complete = total is None or got >= total
                    break
                before = len(sweep_refs)
                for raw in items:
                    it = normalize_item(raw)
                    if it["ref"]:
                        sweep_refs.add(it["ref"])
                    dl = timeutil.parse_etimad(it["deadline"])
                    if not it["ref"] or (dl is not None and dl < started):
                        continue        # «نشطة» في اعتماد أحيانًا رغم انقضاء موعدها
                    seen.setdefault(it["ref"], {**it, "_raw": raw, "_area": area_name, "_sweep": True})
                got = len(sweep_refs)
                if got == before:
                    log.warning("المسح الشامل أعاد صفحة مكررة")
                    break
                if total is not None and got >= total:
                    sweep_complete = True
                    break
        res.fetched = len(seen)

        # ---------- 2) حفظ مع إزالة التكرار بالرقم المرجعي
        need_details: list[tuple[str, str]] = []
        changed_deadlines: dict[str, str] = {}
        for ref, it in seen.items():
            old = con.execute("SELECT * FROM tenders WHERE ref=?", (ref,)).fetchone()
            if old is None:
                con.execute(
                    """INSERT INTO tenders(ref,tender_id,id_str,name,agency,branch,activity,ttype,booklet_price,
                         published_at,last_enquiry,deadline,opening,first_seen_run,first_seen_at,last_seen_at,raw)
                       VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (ref, it["tender_id"], it["id_str"], it["name"], it["agency"], it["branch"], it["activity"],
                     it["ttype"], it["booklet_price"], timeutil.iso(timeutil.parse_etimad(it["published_at"])),
                     timeutil.iso(timeutil.parse_etimad(it["last_enquiry"])),
                     timeutil.iso(timeutil.parse_etimad(it["deadline"])),
                     timeutil.iso(timeutil.parse_etimad(it["opening"])), run_id, at, at,
                     json.dumps(it["_raw"], ensure_ascii=False)))
                if it.get("_area"):     # منطقة مبدئية من بحث اعتماد حتى تُقرأ التفاصيل
                    con.execute("UPDATE tenders SET regions=? WHERE ref=?",
                                (json.dumps([it["_area"]], ensure_ascii=False), ref))
                # أول مسح شامل يجلب كل المفتوح دفعة واحدة: يُحفظ دون تنبيهات فردية حتى لا تنهال التنبيهات
                if first_sweep and it.get("_sweep"):
                    res.backfilled.append(ref)
                else:
                    res.new_refs.append(ref)
                need_details.append((ref, it["id_str"]))
            else:
                deadline = timeutil.iso(timeutil.parse_etimad(it["deadline"]))
                if old["deadline"] and deadline and deadline != old["deadline"]:
                    changed_deadlines[ref] = old["deadline"]
                con.execute("UPDATE tenders SET last_seen_at=?, deadline=COALESCE(?, deadline), last_enquiry=COALESCE(?,last_enquiry) WHERE ref=?",
                            (at, deadline, timeutil.iso(timeutil.parse_etimad(it["last_enquiry"])), ref))
                if not old["details_ok"]:
                    need_details.append((ref, it["id_str"]))

        # تُحفظ قبل قراءة التفاصيل: إن انقطعت الجولة فلن تعود هذه المنافسات «جديدة» في الجولة التالية
        queue_alerts(con, res.new_refs)

        # ---------- 3) تفاصيل ما اكتُشف في هذه الجولة فقط (التصنيف والمكان، ثم مدة العقد والكراسة)
        # الجولة تبقى قصيرة: المتأخر من الجولات السابقة (مثل ما أضافه أول مسح شامل) يُستكمل في الخلفية
        # عبر enrich_backlog بين الجولات، لا داخل الجولة، حتى لا يبقى زر «رصد الآن» يدور طويلًا.
        new_set = set(res.new_refs)
        mine = [x for x in need_details if x[0] in new_set]
        mine.sort(key=lambda x: _core_prio(con, x[0]))
        budget_end = clock() + timedelta(minutes=s["round_details_minutes"])
        failed_details, _ = await _read_details(con, src, mine, at, budget_end, clock,
                                                lambda d, n: _progress(con, run_id, "التفاصيل", d, n))

        # ---------- 3ب) مدة العقد وقيمة الكراسة لما اكتُشف في هذه الجولة
        await _read_basic(con, src, [r for r, _ in mine], budget_end, clock)

        deferred = backlog_count(con, at)

        # ---------- 4) المنافسات التي أتابعها: تغير الموعد أو شرط التصنيف
        _progress(con, run_id, "المتابَعة")
        for ref in monitored_refs(con):
            if ref in new_set:
                continue
            old = row_to_dict(con.execute("SELECT * FROM tenders WHERE ref=?", (ref,)).fetchone())
            try:
                item = seen.get(ref, {}).get("_raw") or await src.by_ref(ref)
                if item:
                    nd = timeutil.iso(timeutil.parse_etimad(item.get("lastOfferPresentationDate")))
                    enquiry = timeutil.iso(timeutil.parse_etimad(item.get("lastEnqueriesDate")))
                    if enquiry:
                        con.execute("UPDATE tenders SET last_enquiry=? WHERE ref=?", (enquiry,ref))
                    previous = changed_deadlines.get(ref, old["deadline"])
                    if nd and previous and nd != previous:
                        res.changes.append(_record_change(con, ref, "deadline", previous, nd, at, run_id))
                    if nd:
                        con.execute("UPDATE tenders SET deadline=? WHERE ref=?", (nd, ref))
                rel = await src.relations(old["id_str"])
                newc = rel.classification
                if old["details_ok"] and newc and newc != old["classification"]:
                    res.changes.append(_record_change(con, ref, "classification", old["classification"], newc,
                                                      at, run_id))
                _apply_relations(con, ref, rel, at)
            except Exception as e:  # noqa: BLE001
                # سجل التشغيل عام: لا يُكتب فيه رقم المنافسة التي تتابعها
                log.warning("تعذر تحديث منافسة متابَعة: %s", type(e).__name__)

        finished = clock()
        con.execute(
            """UPDATE runs SET finished_at=?, status=?, covered_from=?, pages=?, fetched=?, new_count=?,
                   changes=?, used_browser=?, error=? WHERE id=?""",
            (timeutil.iso(finished), "ok" if sweep_complete else "partial", timeutil.iso(oldest),
             page, res.fetched, len(res.new_refs),
             len(res.changes), int(src.used_browser),
             "؛ ".join(x for x in ("لم يكتمل المسح الشامل ضمن حد الصفحات" if not sweep_complete else "",
                                   f"تعذرت تفاصيل {failed_details} منافسة" if failed_details else "",
                                   f"تفاصيل {deferred} منافسة تُستكمل في الخلفية" if deferred else "") if x)
             or None, run_id))
        if sweep_complete:
            kv_set(con, WATERMARK, timeutil.iso(started))
        if areas and sweep_complete:
            kv_set(con, "sweep_done", True)
        res.ok = True
    except Exception as e:  # noqa: BLE001
        res.error = f"{type(e).__name__}: {e}"
        log.error("فشلت الجولة %s: %s", run_id, res.error)
        con.execute("UPDATE runs SET finished_at=?, status='failed', error=?, used_browser=? WHERE id=?",
                    (timeutil.iso(clock()), res.error[:800], int(src.used_browser), run_id))
    finally:
        kv_set(con, PROGRESS, None)
    return res
