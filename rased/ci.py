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

log = logging.getLogger("rased.ci")
STATIC = Path(__file__).parent / "static"
SPA_DIRS = ["all", "today", "makkah", "candidates", "applying", "status", "settings", "login"]
# لا تُصدَّر قوائم «سأتقدم لها»/«تناسبني» ولا القرارات: الصفحة عامة
VIEWS = ["all", "makkah", "candidates"]
PRIVATE_KEYS = {"decision", "decision_label", "feedback", "changes"}


def _blank(v):
    return [] if isinstance(v, list) else 0 if isinstance(v, int) and not isinstance(v, bool) else None


def _public(obj):
    """يفرّغ من ردود الـAPI كل ما يكشف قراراتك أو ما تتابعه (القرار، وسجل تغييرات المتابَعة)،
    مع إبقاء الحقول نفسها فارغة حتى تعمل الواجهة كما هي."""
    if isinstance(obj, dict):
        return {k: (_blank(v) if k in PRIVATE_KEYS else _public(v)) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_public(v) for v in obj]
    return obj


async def run_ci(infra: Infra, manual: bool, backlog_minutes: float) -> dict:
    from .etimad import EtimadSource
    from .notify import Notifier
    from .rounds import enrich_backlog
    from .scheduler import tick
    from . import settings as settings_mod

    con = connect(infra.db_path)
    s = settings_mod.get_all(con)
    if manual:
        kv_set(con, "manual_request", timeutil.iso(timeutil.now()))
    did = await tick(con, infra, Notifier(con, infra), lambda: EtimadSource(), background=False)
    log.info("الجولات: %s · التقرير: %s", did["rounds"] or "لا جولة مستحقة", did["report"] or "—")
    if backlog_minutes > 0:
        async with EtimadSource() as src:
            try:
                did["backlog"] = await asyncio.wait_for(
                    enrich_backlog(con, src, backlog_minutes), timeout=backlog_minutes * 60 + 120)
            except asyncio.TimeoutError:
                log.warning("تجاوز الاستكمال وقته — يكمل في التشغيل القادم")
        log.info("الاستكمال: %s", did.get("backlog"))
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
