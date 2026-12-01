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


def remote_list(gh: str, repo: str) -> set[str]:
    r = subprocess.run([gh, "variable", "get", VAR, "-R", repo], capture_output=True, text=True,
                       timeout=60, creationflags=_NOWIN)
    if r.returncode != 0:            # لم يُنشأ بعد
        return set()
    try:
        return {str(x) for x in json.loads(r.stdout.strip() or "[]")}
    except ValueError:
        return set()


def _save(gh: str, repo: str, refs: set[str]) -> None:
    subprocess.run([gh, "variable", "set", VAR, "-R", repo, "--body", json.dumps(sorted(refs))],
                   check=True, capture_output=True, timeout=60, creationflags=_NOWIN)


def _record(con, ok: bool, msg: str, count: int | None = None) -> str:
    kv_set(con, "followed_sync", {"ok": ok, "message": msg, "count": count, "at": timeutil.iso(timeutil.now())})
    if not ok:
        log.warning(msg)
    return msg


def sync_change(con: sqlite3.Connection, ref: str, on: bool) -> str:
    """إضافة منافسة إلى «سأتقدم لها» في GitHub أو حذفها."""
    repo, gh = _repo(), _gh()
    if not repo or not gh:
        return "المزامنة غير مفعّلة"
    with _lock:
        try:
            refs = remote_list(gh, repo)
            before = set(refs)
            refs.add(str(ref)) if on else refs.discard(str(ref))
            if refs != before:
                _save(gh, repo, refs)
            return _record(con, True, f"«سأتقدم لها» في GitHub: {len(refs)} منافسة", len(refs))
        except (subprocess.SubprocessError, OSError) as e:
            err = getattr(e, "stderr", b"") or b""
            err = err.decode("utf-8", "replace") if isinstance(err, bytes) else str(err)
            return _record(con, False, f"تعذرت المزامنة: {err[:200] or e}")


def sync_followed(con: sqlite3.Connection) -> str:
    """دمج قائمة جهازك مع قائمة GitHub (اتحاد) — للمزامنة اليدوية: python -m rased sync-followed"""
    repo, gh = _repo(), _gh()
    if not repo or not gh:
        return "المزامنة غير مفعّلة (RASED_GITHUB_REPO أو gh غير متوفر)"
    local = {r["ref"] for r in con.execute("SELECT ref FROM feedback WHERE decision='applying'")}
    with _lock:
        try:
            refs = remote_list(gh, repo) | local
            _save(gh, repo, refs)
            return _record(con, True, f"«سأتقدم لها» في GitHub: {len(refs)} منافسة", len(refs))
        except (subprocess.SubprocessError, OSError) as e:
            return _record(con, False, f"تعذرت المزامنة: {e}")


def sync_in_background(con: sqlite3.Connection, ref: str, on: bool) -> None:
    """بعد تغيير القرار في الواجهة: المزامنة في الخلفية حتى لا يتأخر الحفظ."""
    if _repo():
        threading.Thread(target=sync_change, args=(con, ref, on), daemon=True).start()
