"""مزامنة «سأتقدم لها» بين الراصد على جهازك ومتغير المستودع RASED_FOLLOWED في GitHub.

المتغير هو المصدر المشترك: يعدّله تطبيق الجوال مباشرة، ويقرؤه مسار العمل ليرسل تنبيهات التغيير
والتذكير قبل الإغلاق. متغيرات المستودع لا تظهر للعامة. المزامنة من الجهاز إضافة/حذف لمنافسة
واحدة (لا استبدال للقائمة كلها) حتى لا تضيع اختيارات الجوال. تتطلب RASED_GITHUB_REPO (يضبطه
start-rased.ps1) وأداة gh مسجّلة الدخول.
"""
from __future__ import annotations

import json
import logging
import os
import shutil
import sqlite3
import subprocess
import threading

from . import timeutil
from .db import kv_set

log = logging.getLogger("rased.sync")
_lock = threading.Lock()
VAR = "RASED_FOLLOWED"
_NOWIN = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _gh() -> str | None:
    found = shutil.which("gh")
    if found:
        return found
    default = r"C:\Program Files\GitHub CLI\gh.exe"
    return default if os.path.exists(default) else None


def _repo() -> str:
    return os.environ.get("RASED_GITHUB_REPO", "").strip()


FB_VAR = "RASED_FEEDBACK"     # {رقم مرجعي: {d: القرار، r: السبب، t: الوقت}} — المصدر المشترك مع الجوال


def _get_var(gh: str, repo: str, name: str, default):
    r = subprocess.run([gh, "variable", "get", name, "-R", repo], capture_output=True, text=True,
                       timeout=60, creationflags=_NOWIN)
    if r.returncode != 0:            # لم يُنشأ بعد
        return default
    try:
        return json.loads(r.stdout.strip() or json.dumps(default))
    except ValueError:
        return default


def _set_var(gh: str, repo: str, name: str, value) -> None:
    subprocess.run([gh, "variable", "set", name, "-R", repo, "--body", json.dumps(value, ensure_ascii=True)],
                   check=True, capture_output=True, timeout=60, creationflags=_NOWIN)


def remote_feedback(gh: str, repo: str) -> dict:
    data = _get_var(gh, repo, FB_VAR, None)
    if isinstance(data, dict):
        return data
    # ترحيل: القائمة القديمة RASED_FOLLOWED («سأتقدم لها» فقط)
    return {str(ref): {"d": "applying", "r": None} for ref in _get_var(gh, repo, VAR, [])}


def _record(con, ok: bool, msg: str, count: int | None = None) -> str:
    kv_set(con, "followed_sync", {"ok": ok, "message": msg, "count": count, "at": timeutil.iso(timeutil.now())})
    if not ok:
        log.warning(msg)
    return msg


def _err(e) -> str:
    err = getattr(e, "stderr", b"") or b""
    return (err.decode("utf-8", "replace") if isinstance(err, bytes) else str(err))[:200] or str(e)


def sync_change(con: sqlite3.Connection, ref: str, decision: str | None, reason: str | None = None) -> str:
    """تسجيل قرار منافسة واحدة في GitHub (أو حذفه إن كان None) دون المساس بقرارات الجوال الأخرى."""
    repo, gh = _repo(), _gh()
    if not repo or not gh:
        return "المزامنة غير مفعّلة"
    with _lock:
        try:
            fb = remote_feedback(gh, repo)
            if decision:
                fb[str(ref)] = {"d": decision, "r": reason, "t": timeutil.iso(timeutil.now())}
            else:
                fb.pop(str(ref), None)
            _set_var(gh, repo, FB_VAR, fb)
            return _record(con, True, f"تقييماتك في GitHub: {len(fb)}", len(fb))
        except (subprocess.SubprocessError, OSError) as e:
            return _record(con, False, f"تعذرت المزامنة: {_err(e)}")


def sync_followed(con: sqlite3.Connection) -> str:
    """دمج تقييمات جهازك مع تقييمات GitHub (قرار جهازك يغلب للمنافسة نفسها):
    python -m rased sync-followed"""
    repo, gh = _repo(), _gh()
    if not repo or not gh:
        return "المزامنة غير مفعّلة (RASED_GITHUB_REPO أو gh غير متوفر)"
    with _lock:
        try:
            fb = remote_feedback(gh, repo)
            for r in con.execute("SELECT ref, decision, reason, updated_at FROM feedback"):
                fb[str(r["ref"])] = {"d": r["decision"], "r": r["reason"], "t": r["updated_at"]}
            _set_var(gh, repo, FB_VAR, fb)
            return _record(con, True, f"تقييماتك في GitHub: {len(fb)}", len(fb))
        except (subprocess.SubprocessError, OSError) as e:
            return _record(con, False, f"تعذرت المزامنة: {_err(e)}")


def sync_in_background(con: sqlite3.Connection, ref: str, decision: str | None, reason: str | None = None) -> None:
    """بعد تغيير القرار في الواجهة: المزامنة في الخلفية حتى لا يتأخر الحفظ."""
    if _repo():
        threading.Thread(target=sync_change, args=(con, ref, decision, reason), daemon=True).start()
