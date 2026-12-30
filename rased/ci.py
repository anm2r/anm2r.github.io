"""تشغيل الراصد على GitHub Actions بلا خادم دائم.

كل تشغيل للمسار المجدول:
1) يستعيد قاعدة البيانات من فرع state (يتولاه مسار العمل).
2) ينفذ الجولة المستحقة بتوقيت مكة (أو جولة فورية عند التشغيل اليدوي)، ثم التقرير إن حان.
3) يستكمل تفاصيل المتأخر لدقائق محددة.
4) يصدّر صفحة ثابتة (GitHub Pages) من واجهة الراصد نفسها: نفس الـAPI محفوظًا كملفات JSON.

الأسرار (موضوع ntfy، البريد) تأتي من RASED_SETTINGS_JSON ولا تُحفظ في القاعدة لأن المستودع عام.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
from pathlib import Path

from . import timeutil
from .config import Infra
from .db import connect, kv_get, kv_set
from .scoring import reveals_decisions

log = logging.getLogger("rased.ci")
STATIC = Path(__file__).parent / "static"
SPA_DIRS = ["awards", "all", "markets", "today", "makkah", "candidates", "applying", "status", "settings", "login"]
# لا تُصدَّر قوائم «سأتقدم لها»/«تناسبني» ولا القرارات: الصفحة عامة
VIEWS = ["all", "makkah", "candidates"]
PRIVATE_KEYS = {"decision", "decision_label", "feedback", "changes"}


def _blank(v):
    return [] if isinstance(v, list) else 0 if isinstance(v, int) and not isinstance(v, bool) else None


def _public_field(k, v):
    if k in PRIVATE_KEYS:
        return _blank(v)
    if k == "fit_reasons" and isinstance(v, list):
        return [x for x in v if not reveals_decisions(str(x))]
    return _public(v)


def _public(obj):
    """يفرّغ من ردود الـAPI كل ما يكشف قراراتك أو ما تتابعه (القرار، وسجل تغييرات المتابَعة، وأسباب
    الدرجة المتعلَّمة من قراراتك)،
    مع إبقاء الحقول نفسها فارغة حتى تعمل الواجهة كما هي."""
    if isinstance(obj, dict):
        return {k: _public_field(k, v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_public(v) for v in obj]
    return obj


DECISION_VARS = ("RASED_FEEDBACK", "RASED_FOLLOWED")


def load_decisions(client=None) -> bool:
    """يقرأ قراراتك من متغيرات المستودع عبر واجهة GitHub مباشرة. لا تُمرَّر عبر ‎env:‎ في مسار العمل لأن GitHub
    يطبع قيمها في سجل عام، ورمز التشغيل المؤقت لا يقرأ المتغيرات، فيلزم السرّ RASED_VARS_TOKEN (قراءة فقط).
    عند غياب السرّ أو تعذر القراءة تبقى آخر قرارات محفوظة في القاعدة المشفّرة سارية."""
    repo, token = os.environ.get("GITHUB_REPOSITORY"), os.environ.get("RASED_VARS_TOKEN", "").strip()
    if not repo or os.environ.get("GITHUB_ACTIONS") != "true":
        return False
    if not token:
        print("::warning::السرّ RASED_VARS_TOKEN غير موجود: لن تصل قراراتك الجديدة إلى الراصد، ويستمر بآخر ما حُفظ")
        return False
    import httpx
    http = client or httpx.Client(timeout=20)
    got = {}
    try:
        for name in DECISION_VARS:
            r = http.get(f"https://api.github.com/repos/{repo}/actions/variables/{name}",
                         headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
                                  "X-GitHub-Api-Version": "2022-11-28"})
            if r.status_code == 404:
                continue
            r.raise_for_status()
            got[name] = str(r.json()["value"])
    except Exception as exc:  # noqa: BLE001
        code = getattr(getattr(exc, "response", None), "status_code", "")
        print(f"::warning::تعذرت قراءة قراراتك من GitHub ({type(exc).__name__} {code}): يستمر الراصد بآخر ما حُفظ")
        return False
    finally:
        if client is None:
            http.close()
    if "RASED_FEEDBACK" not in got:
        # ‏404 قد يعني مفتاحًا بلا صلاحية، لا غياب المتغير
        print("::warning::لم يُعثر على قراراتك في GitHub: تحقق من صلاحية RASED_VARS_TOKEN (‏Variables: Read)")
    os.environ.update(got)
    return "RASED_FEEDBACK" in got


def import_feedback(con) -> int | None:
    """RASED_FEEDBACK (متغير المستودع، يكتبه الجوال وجهازك) ← جدول التقييمات. هو المصدر الوحيد للتقييمات
    على GitHub، فيُستبدل الجدول بمحتواه. منه يتعلم الترتيب، ومنه «سأتقدم لها» للتنبيهات والتذكير."""
    raw = os.environ.get("RASED_FEEDBACK", "").lstrip("﻿").strip()
    if not raw:
        return None
    from .settings import ALLOWED_REASONS, DECISIONS
    try:
        data = json.loads(raw)
    except ValueError:
        log.warning("RASED_FEEDBACK ليس JSON صالحًا — تُجوهل")
        return None
    now = timeutil.iso(timeutil.now())
    con.execute("DELETE FROM feedback")
    n = 0
    for ref, v in (data.items() if isinstance(data, dict) else []):
        d = (v or {}).get("d")
        if d not in DECISIONS:
            continue
        r = (v or {}).get("r")
        r = r if r in ALLOWED_REASONS else None
        at = (v or {}).get("t") or now
        con.execute("INSERT INTO feedback(ref,decision,reason,note,created_at,updated_at) VALUES(?,?,?,?,?,?)",
                    (str(ref), d, r, None, at, at))
        n += 1
    log.info("التقييمات من GitHub: %s", n)
    return n


async def run_ci(infra: Infra, manual: bool, backlog_minutes: float, markets_only: bool = False) -> dict:
    from .etimad import EtimadSource
    from .notify import Notifier
    from .rounds import enrich_backlog
    from .scheduler import due_slots, tick
    from . import settings as settings_mod

    con = connect(infra.db_path)
    os.environ["RASED_MOBILE_ONLY"] = "1"
    load_decisions()
    import_feedback(con)
    s = settings_mod.get_all(con)
    from .markets import scan
    if markets_only:
        try:
            await scan(con, s, Notifier(con, infra), infra.public_url, timeutil.now())
        finally:
            con.close()
        return {"rounds": [], "report": None}
    # «رصد الآن» وقتَ موعدٍ مستحق: تكفي جولة الموعد (لا جولة يدوية ثانية تكرر الجلب نفسه وتضغط اعتماد)
    if manual and not due_slots(con, s, timeutil.now()):
        kv_set(con, "manual_request", timeutil.iso(timeutil.now()))
    did = await tick(con, infra, Notifier(con, infra), lambda: EtimadSource(), background=False, market_scan=scan)
    log.info("الجولات: %s · التقرير: %s", did["rounds"] or "لا جولة مستحقة", did["report"] or "—")
    if not did["rounds"] and not did["report"]:
        # إيقاظ بلا موعد مستحق (الجدول مرتان كل ساعة): استكمال قصير فقط
        backlog_minutes = min(backlog_minutes, 3)
    if backlog_minutes > 0:
        async with EtimadSource() as src:
            try:
                did["backlog"] = await asyncio.wait_for(
                    enrich_backlog(con, src, backlog_minutes), timeout=backlog_minutes * 60 + 120)
            except asyncio.TimeoutError:
                log.warning("تجاوز الاستكمال وقته — يكمل في التشغيل القادم")
        log.info("الاستكمال: %s", did.get("backlog"))
        from .pipeline import new_fit_alerts
        new_fit_alerts(con, s, Notifier(con, infra), infra.public_url)      # ما اكتملت تفاصيله الآن
    if did["rounds"] and not manual:
        from .awards import scheduled
        try:
            did["awards"] = await scheduled(con)
            log.info("Award scan: %s",did["awards"])
        except Exception as exc:
            log.warning("Award sync deferred: %s",type(exc).__name__)
    kv_set(con, "worker_heartbeat", timeutil.iso(timeutil.now()))
    con.execute("PRAGMA wal_checkpoint(TRUNCATE)")      # ملف واحد يُحفظ في فرع state
    con.close()
    return did


def export_site(infra: Infra, out: Path, repo: str | None = None) -> int:
    """يولّد الموقع الثابت: ملفات الواجهة + ردود الـAPI كملفات JSON. يعيد عدد البطاقات المصدّرة."""
    os.environ["RASED_AUTH"] = "off"                    # قراءة الـAPI محليًا داخل التشغيل فقط
    from fastapi.testclient import TestClient
    from .web import create_app

    con = connect(infra.db_path)
    client = TestClient(create_app(infra, con))
    if out.exists():
        shutil.rmtree(out)
    api = out / "api"
    (api / "t").mkdir(parents=True)

    def save(path: str, name: str):
        r = client.get(path)
        r.raise_for_status()
        data = _public(r.json())
        (api / name).write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        return data

    save("/api/me", "me.json")
    save("/api/report", "report.json")
    from .awards import export
    records = export(con)["items"]
    (api / "awards.json").write_text(json.dumps({"items": records}, ensure_ascii=False), encoding="utf-8")
    save("/api/markets", "markets.json")
    save("/api/scan", "scan.json")
    save("/api/status", "status.json")
    refs: set[str] = set()
    for v in VIEWS:
        data = save(f"/api/tenders?view={v}", f"tenders-{v}.json")
        refs.update(t["ref"] for t in data["items"])
    for ref in sorted(refs):
        save(f"/api/tenders/{ref}", f"t/{ref}.json")
    # لا تُصدَّر /api/settings: فيها ما جاء من الأسرار (موضوع ntfy)

    # الواجهة: نفس الملفات + علامة الوضع الثابت
    shutil.copytree(STATIC, out / "static")
    shutil.copy(STATIC / "sw.js", out / "sw.js")
    shutil.copy(STATIC / "manifest.webmanifest", out / "manifest.webmanifest")
    actions = f"https://github.com/{repo}/actions/workflows/rased.yml" if repo else None
    mode = {"generated_at": timeutil.iso(timeutil.now()), "actions_url": actions, "repo": repo}
    (out / "static" / "mode.js").write_text(
        "window.RASED_STATIC = " + json.dumps(mode, ensure_ascii=False) + ";\n", encoding="utf-8")
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    html = html.replace('<script src="/static/app.js', '<script src="/static/mode.js"></script>\n<script src="/static/app.js', 1)
    (out / "index.html").write_text(html, encoding="utf-8")
    (out / "404.html").write_text(html, encoding="utf-8")       # مسارات غير معروفة تفتح الواجهة
    for d in SPA_DIRS:
        (out / d).mkdir(exist_ok=True)
        (out / d / "index.html").write_text(html, encoding="utf-8")
    for ref in refs:                                             # روابط ntfy: /t/<ref> بحالة 200
        (out / "t" / ref).mkdir(parents=True, exist_ok=True)
        (out / "t" / ref / "index.html").write_text(html, encoding="utf-8")
    (out / ".nojekyll").write_text("", encoding="utf-8")
    con.close()
    return len(refs)

