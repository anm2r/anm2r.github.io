"""خادم الواجهة (PWA) وواجهة البرمجة. كل البيانات خلف تسجيل الدخول."""
from __future__ import annotations

import json
import logging
import secrets
from datetime import date
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import pipeline, report as report_mod, scoring, settings as settings_mod, timeutil
from .auth import SESSION_COOKIE, SESSION_DAYS, Sessions, Throttle, load_auth, verify_password
from .config import Infra, auth_disabled, load_infra, mask_email, read_secret_json
from .db import connect, kv_get, kv_set, row_to_dict
from .notify import NotifyError, Notifier, send_ntfy, send_push, vapid_keys
from .rounds import backlog_count, last_success
from .settings import ALLOWED_REASONS, DECISIONS, SettingsError
from .sync import sync_in_background

log = logging.getLogger("rased.web")
STATIC = Path(__file__).parent / "static"
SPA_ROUTES = ["/awards", "/", "/all", "/markets", "/today", "/makkah", "/candidates", "/applying", "/settings", "/status", "/login"]


class LoginIn(BaseModel):
    password: str


class FeedbackIn(BaseModel):
    decision: str
    reason: str | None = None
    note: str | None = None


class PushSubIn(BaseModel):
    endpoint: str
    keys: dict
    ua: str | None = None


def create_app(infra: Infra | None = None, con=None, notifier=None) -> FastAPI:
    infra = infra or load_infra()
    con = con or connect(infra.db_path)
    notifier = notifier or Notifier(con, infra)
    load_auth(infra)
    throttle = Throttle()
    secure_cookie = infra.public_url.startswith("https://")

    app = FastAPI(title="راصد اعتماد", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.con, app.state.infra, app.state.notifier = con, infra, notifier

    @app.middleware("http")
    async def headers(request: Request, call_next):
        resp = await call_next(request)
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["Referrer-Policy"] = "same-origin"
        resp.headers["X-Frame-Options"] = "DENY"
        resp.headers["Content-Security-Policy"] = (
            "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; script-src 'self'; "
            "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
        if secure_cookie:
            resp.headers["Strict-Transport-Security"] = "max-age=31536000"
        if request.url.path.startswith("/api/"):
            resp.headers["Cache-Control"] = "no-store"
        return resp

    # ------------------------------------------------------------ المصادقة
    # RASED_AUTH=off (التشغيل المحلي على 127.0.0.1): لا كلمة مرور. يبقى رمز X-CSRF مطلوبًا للتعديل
    # حتى لا تستطيع صفحة خارجية في المتصفح تسجيل تقييم أو تغيير الإعدادات.
    no_auth = auth_disabled()
    local_session = {"u": "owner", "csrf": secrets.token_urlsafe(24)}

    def session(request: Request) -> dict:
        if no_auth:
            return local_session
        sessions = Sessions(load_auth(infra)["session_secret"])
        sess = sessions.read(request.cookies.get(SESSION_COOKIE))
        if not sess:
            raise HTTPException(401, "يلزم تسجيل الدخول")
        return sess

    def mutating(request: Request, sess: dict = Depends(session)) -> dict:
        if request.headers.get("X-CSRF") != sess.get("csrf"):
            raise HTTPException(403, "رمز الحماية غير صحيح — أعد تحميل الصفحة")
        return sess

    @app.post("/api/login")
    def login(body: LoginIn, request: Request, response: Response):
        ip = request.headers.get("X-Forwarded-For", request.client.host if request.client else "?").split(",")[0]
        if throttle.blocked(ip):
            raise HTTPException(429, "محاولات كثيرة، انتظر 15 دقيقة")
        auth = load_auth(infra)
        stored = auth.get("password_hash")
        if not stored:
            raise HTTPException(503, "لم تُعيَّن كلمة مرور بعد: python -m rased set-password")
        if not verify_password(body.password, stored):
            throttle.fail(ip)
            raise HTTPException(401, "كلمة المرور غير صحيحة")
        throttle.ok(ip)
        token, csrf = Sessions(auth["session_secret"]).issue()
        response.set_cookie(SESSION_COOKIE, token, max_age=SESSION_DAYS * 86400, httponly=True,
                            secure=secure_cookie, samesite="lax", path="/")
        return {"ok": True, "csrf": csrf}

    @app.post("/api/logout")
    def logout(response: Response, _=Depends(mutating)):
        response.delete_cookie(SESSION_COOKIE, path="/")
        return {"ok": True}

    @app.get("/api/me")
    def me(sess: dict = Depends(session)):
        s = settings_mod.get_all(con)
        ls = last_success(con)
        return {"csrf": sess["csrf"], "auth": not no_auth, "last_success": timeutil.iso(ls),
                "last_success_label": timeutil.ar_datetime(ls) if ls else "لا يوجد فحص ناجح بعد",
                "last_success_short": timeutil.ar_short(ls) if ls else "لا يوجد بعد",
                "channel_mode": s["channel_mode"], "vapid_public": (vapid_keys(infra) or {}).get("public_key")}

    # ------------------------------------------------------------ البيانات
    def _fb() -> dict:
        return {r["ref"]: dict(r) for r in con.execute("SELECT * FROM feedback")}

    def _enrich_rows(rows, s=None, model=None):
        s = s or settings_mod.get_all(con)
        model = model or scoring.train(con)
        fb = _fb()
        out = [report_mod.enrich(row_to_dict(r), s, model, infra.public_url, fb.get(r["ref"])) for r in rows]
        for t in out:
            t.pop("raw", None)
        return out

    def _public_card(t: dict) -> dict:
        keep = ["ref", "name", "agency", "branch", "activity", "ttype", "booklet_price", "published_at", "deadline",
                "last_enquiry", "opening", "regions", "cities", "place", "activities", "classification",
                "class_required", "class_status", "class_label", "score", "priority", "candidate", "fit_reasons",
                "deadline_label", "days_left", "is_makkah", "etimad_url", "decision", "decision_label",
                "first_seen_at", "details_ok", "category", "category_label", "contract_duration", "basic_ok", "main_activity"]
        return {k: t.get(k) for k in keep} | {
            "deadline_display": timeutil.ar_datetime(timeutil.from_iso(t["deadline"])) if t["deadline"] else None
        }

    @app.get("/api/report")
    def get_report(d: str | None = None, _=Depends(session)):
        s = settings_mod.get_all(con)
        day = date.fromisoformat(d) if d else timeutil.now().date()
        sent = con.execute("SELECT * FROM reports WHERE kind='daily' AND report_date=? AND (sent_at IS NOT NULL OR channels IN ('ntfy','push','push,ntfy')) "
                           "ORDER BY id DESC LIMIT 1", (day.isoformat(),)).fetchone()
        cutoff = timeutil.from_iso(sent["cutoff"]) if sent else None
        rep = report_mod.build(con, s, day, infra.public_url, cutoff)
        final_passed = timeutil.now() >= timeutil.at(day, settings_mod.final_time(s)) or day < timeutil.now().date()
        return {
            "date": day.isoformat(), "date_label": timeutil.ar_date(day),
            "status": "sent" if sent else ("pending" if not final_passed else "not_sent"),
            "coverage": rep.coverage if (sent or final_passed) else "in_progress",
            "coverage_line": report_mod.coverage_line(rep),
            "last_success_label": timeutil.ar_datetime(rep.last_success) if rep.last_success else "لا يوجد",
            "rounds_ok": rep.rounds_ok, "schedule": s["schedule_times"],
            "counts": {"new": len(rep.new), "candidates": len(rep.candidates), "makkah": len(rep.makkah)},
            "candidates": [_public_card(t) for t in rep.candidates],
            "makkah": [_public_card(t) for t in rep.makkah],
            "other_regions": rep.other_regions,
            "all": [_public_card(t) for t in rep.new],
            "changes": rep.changes,
        }

    @app.get("/api/tenders")
    def list_tenders(view: str = "candidates", _=Depends(session)):
        s = settings_mod.get_all(con)
        now = timeutil.iso(timeutil.now())
        if view == "applying":
            rows = con.execute("SELECT t.* FROM tenders t JOIN feedback f ON f.ref=t.ref WHERE f.decision='applying' "
                               "ORDER BY t.deadline").fetchall()
            items = _enrich_rows(rows, s)
        else:
            rows = con.execute("SELECT * FROM tenders WHERE deadline IS NULL OR deadline>=? ORDER BY first_seen_at DESC "
                               "LIMIT 3000", (now,)).fetchall()
            items = _enrich_rows(rows, s)
            if view == "makkah":
                items = [t for t in items if t["is_makkah"]]
            elif view == "candidates":
                items = [t for t in items if t["candidate"] and t["decision"] != "not_fit"]
                items.sort(key=lambda t: -t["score"])
            elif view == "fits":
                items = [t for t in items if t["decision"] in ("fits", "applying")]
        return {"view": view, "count": len(items), "items": [_public_card(t) for t in items[:2000]]}

    @app.get("/api/tenders/{ref}")
    def get_tender(ref: str, _=Depends(session)):
        """قراءة فقط — فتح البطاقة من البريد أو الإشعار لا يسجل أي تقييم."""
        r = con.execute("SELECT * FROM tenders WHERE ref=?", (ref,)).fetchone()
        if not r:
            raise HTTPException(404, "المنافسة غير موجودة في سجل الرصد")
        t = _public_card(_enrich_rows([r])[0])
        fb = con.execute("SELECT * FROM feedback WHERE ref=?", (ref,)).fetchone()
        t["feedback"] = dict(fb) if fb else None
        if fb:
            t["feedback"]["updated_label"] = timeutil.ar_datetime(timeutil.from_iso(fb["updated_at"]))
        t["changes"] = [{"field": x["field"], "old": timeutil.change_value(x["field"], x["old"]),
                         "new": timeutil.change_value(x["field"], x["new"]),
                         "detected_label": timeutil.ar_datetime(timeutil.from_iso(x["detected_at"]))}
                        for x in con.execute("SELECT field,old,new,detected_at FROM tender_changes WHERE ref=? "
                                             "ORDER BY id DESC", (ref,))]
        t["reasons_catalog"] = {k: v[0] for k, v in ALLOWED_REASONS.items()}
        t["decisions_catalog"] = DECISIONS
        return t

    @app.post("/api/tenders/{ref}/feedback")
    def put_feedback(ref: str, body: FeedbackIn, _=Depends(mutating)):
        if body.decision not in DECISIONS:
            raise HTTPException(422, "قرار غير معروف")
        if body.reason and body.reason not in ALLOWED_REASONS:
            raise HTTPException(422, "سبب غير معروف")
        if not con.execute("SELECT 1 FROM tenders WHERE ref=?", (ref,)).fetchone():
            raise HTTPException(404, "المنافسة غير موجودة")
        now = timeutil.iso(timeutil.now())
        note = (body.note or "").strip()[:500] or None
        con.execute(
            """INSERT INTO feedback(ref,decision,reason,note,created_at,updated_at) VALUES(?,?,?,?,?,?)
               ON CONFLICT(ref) DO UPDATE SET decision=excluded.decision, reason=excluded.reason,
               note=excluded.note, updated_at=excluded.updated_at""",
            (ref, body.decision, body.reason, note, now, now))
        con.execute("INSERT INTO feedback_history(ref,decision,reason,note,at) VALUES(?,?,?,?,?)",
                    (ref, body.decision, body.reason, note, now))
        sync_in_background(con, ref, body.decision, body.reason)   # تقييماتك ↔ GitHub (التعلم والتنبيهات)
        return {"ok": True, "saved_at": now, "saved_label": timeutil.ar_datetime(timeutil.from_iso(now)),
                "decision": body.decision}

    @app.delete("/api/tenders/{ref}/feedback")
    def del_feedback(ref: str, _=Depends(mutating)):
        con.execute("DELETE FROM feedback WHERE ref=?", (ref,))
        con.execute("INSERT INTO feedback_history(ref,decision,reason,note,at) VALUES(?,?,?,?,?)",
                    (ref, None, None, "إلغاء القرار", timeutil.iso(timeutil.now())))
        sync_in_background(con, ref, None)
        return {"ok": True}

    # ------------------------------------------------------------ الإعدادات والحالة
    @app.get("/api/settings")
    def get_settings(_=Depends(session)):
        s = settings_mod.get_all(con)
        gm = read_secret_json(infra, "gmail_token.json")
        return {"settings": s, "final_time": settings_mod.final_time(s),
                "transport_ready": {"gmail_api": bool(gm and gm.get("refresh_token")),
                                    "smtp": bool(read_secret_json(infra, "smtp.json"))},
                "gmail_sender": mask_email((gm or {}).get("email")),
                "push_devices": con.execute("SELECT COUNT(*) c FROM push_subs").fetchone()["c"],
                "vapid_ready": bool(vapid_keys(infra)),
                "reasons": {k: v[0] for k, v in ALLOWED_REASONS.items()}}

    @app.put("/api/settings")
    async def put_settings(request: Request, _=Depends(mutating)):
        try:
            patch = await request.json()
            s = settings_mod.update(con, patch)
        except SettingsError as e:
            raise HTTPException(422, str(e))
        except json.JSONDecodeError:
            raise HTTPException(400, "JSON غير صالح")
        return {"ok": True, "settings": s}

    @app.get("/api/awards")
    def award_records(_=Depends(session)):
        from .awards import export
        return export(con)

    @app.get("/api/markets")
    def markets(_=Depends(session)):
        from .markets import snapshot
        return snapshot(con)

    @app.get("/api/status")
    def status(_=Depends(session)):
        ls = last_success(con)
        runs = [dict(r) for r in con.execute(
            "SELECT id,slot_date,slot_time,kind,attempt,started_at,finished_at,status,fetched,new_count,changes,"
            "used_browser,error FROM runs ORDER BY id DESC LIMIT 40")]
        reports = [dict(r) for r in con.execute(
            "SELECT report_date,kind,coverage,cutoff,new_count,cand_count,sent_at,channels,error FROM reports "
            "ORDER BY id DESC LIMIT 14")]
        return {"last_success": timeutil.iso(ls),
                "last_success_label": timeutil.ar_datetime(ls) if ls else "لا يوجد فحص ناجح بعد",
                "worker_heartbeat": kv_get(con, "worker_heartbeat"),
                "runs": runs, "reports": reports, "manual_requested": kv_get(con, "manual_request")}

    def scan_state() -> dict:
        """حالة الرصد الفوري: مطلوب؟ جولة جارية؟ وآخر جولة منتهية."""
        running = con.execute("SELECT id,kind,slot_time,started_at,fetched FROM runs WHERE status='running' "
                              "ORDER BY id DESC LIMIT 1").fetchone()
        last = con.execute("SELECT id,kind,status,finished_at,fetched,new_count,error FROM runs "
                           "WHERE status!='running' ORDER BY id DESC LIMIT 1").fetchone()
        return {"requested": kv_get(con, "manual_request"),
                "running": dict(running) if running else None,
                "progress": kv_get(con, "round_progress") if running else None,
                "backlog": backlog_count(con),
                "last": dict(last) if last else None,
                "worker_heartbeat": kv_get(con, "worker_heartbeat")}

    @app.get("/api/scan")
    def scan_status(_=Depends(session)):
        return scan_state()

    @app.post("/api/run-now")
    def run_now(_=Depends(mutating)):
        st = scan_state()
        if st["running"]:
            msg = "جولة رصد جارية الآن"
            if st["running"]["kind"] != "manual":
                kv_set(con, "manual_request", timeutil.iso(timeutil.now()))
                msg += "؛ ستُنفَّذ جولتك الفورية بعدها مباشرة"
            return {"ok": True, "message": msg, **scan_state()}
        if not st["requested"]:
            kv_set(con, "manual_request", timeutil.iso(timeutil.now()))
        return {"ok": True, "message": "بدأ الرصد الفوري؛ يستغرق عادةً بضع دقائق", **scan_state()}

    @app.post("/api/report/test")
    def report_test(_=Depends(mutating)):
        s = settings_mod.get_all(con)
        rep = pipeline.send_daily_report(con, s, timeutil.now().date(), notifier, infra.public_url, kind="test")
        row = con.execute("SELECT error, sent_at FROM reports ORDER BY id DESC LIMIT 1").fetchone()
        if not row["sent_at"]:
            raise HTTPException(502, row["error"] or "تعذر الإرسال")
        return {"ok": True, "subject": rep.subject, "to": mask_email(s["email_to"])}

    # ------------------------------------------------------------ الإشعارات
    @app.post("/api/push/subscribe")
    def push_subscribe(body: PushSubIn, _=Depends(mutating)):
        if not body.endpoint.startswith("https://"):
            raise HTTPException(422, "اشتراك غير صالح")
        con.execute("INSERT INTO push_subs(endpoint,keys,ua,created_at) VALUES(?,?,?,?) ON CONFLICT(endpoint) "
                    "DO UPDATE SET keys=excluded.keys, ua=excluded.ua",
                    (body.endpoint, json.dumps(body.keys), (body.ua or "")[:200], timeutil.iso(timeutil.now())))
        return {"ok": True}

    @app.post("/api/push/unsubscribe")
    def push_unsubscribe(body: PushSubIn, _=Depends(mutating)):
        con.execute("DELETE FROM push_subs WHERE endpoint=?", (body.endpoint,))
        return {"ok": True}

    def _sample_ref() -> tuple[str | None, str]:
        r = con.execute("SELECT ref, name FROM tenders ORDER BY first_seen_at DESC LIMIT 1").fetchone()
        return (r["ref"], r["name"]) if r else (None, "")

    @app.post("/api/push/test")
    def push_test(_=Depends(mutating)):
        ref, name = _sample_ref()
        url = f"{infra.public_url}/t/{ref}" if ref else f"{infra.public_url}/settings"
        try:
            res = send_push(con, infra, "اختبار إشعارات راصد اعتماد",
                            f"اضغط لفتح بطاقة: {name[:80]}" if ref else "الإشعارات تعمل", url, "test")
        except NotifyError as e:
            raise HTTPException(502, str(e))
        return {"ok": True, **res, "opens": url, "ref": ref}

    @app.post("/api/ntfy/test")
    def ntfy_test(_=Depends(mutating)):
        s = settings_mod.get_all(con)
        ref, name = _sample_ref()
        url = f"{infra.public_url}/t/{ref}" if ref else infra.public_url
        try:
            send_ntfy(s, "اختبار راصد اعتماد", name[:100] or "ntfy يعمل", url)
        except NotifyError as e:
            raise HTTPException(502, str(e))
        return {"ok": True, "opens": url}

    # ------------------------------------------------------------ الصحة والملفات
    @app.get("/healthz")
    def healthz():
        ls = last_success(con)
        return {"ok": True, "last_success": timeutil.iso(ls)}

    @app.get("/sw.js")
    def sw():
        return FileResponse(STATIC / "sw.js", media_type="application/javascript",
                            headers={"Cache-Control": "no-cache", "Service-Worker-Allowed": "/"})

    @app.get("/manifest.webmanifest")
    def manifest():
        return FileResponse(STATIC / "manifest.webmanifest", media_type="application/manifest+json")

    app.mount("/static", StaticFiles(directory=STATIC), name="static")

    index_html = (STATIC / "index.html").read_text(encoding="utf-8")

    def spa():
        return HTMLResponse(index_html, headers={"Cache-Control": "no-cache"})

    for p in SPA_ROUTES:
        app.add_api_route(p, spa, methods=["GET"], include_in_schema=False)
    app.add_api_route("/t/{ref}", lambda ref: spa(), methods=["GET"], include_in_schema=False)
    app.add_api_route("/day/{d}", lambda d: spa(), methods=["GET"], include_in_schema=False)

    @app.exception_handler(HTTPException)
    async def http_exc(request: Request, exc: HTTPException):
        return JSONResponse({"error": exc.detail}, status_code=exc.status_code)

    return app
