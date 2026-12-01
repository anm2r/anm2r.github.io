"""مزامنة قائمة «سأتقدم لها» من الراصد على جهازك إلى سرّ RASED_FOLLOWED في مستودع GitHub.

الأسرار في GitHub مشفّرة ولا تظهر في المستودع العام، ويقرؤها مسار العمل فقط ليرسل تنبيهات
التغيير والتذكير قبل الإغلاق. تعمل إذا ضُبط RASED_GITHUB_REPO (يضبطه start-rased.ps1) وكانت أداة gh
مسجّلة الدخول على الجهاز.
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


def _gh() -> str | None:
    found = shutil.which("gh")
    if found:
        return found
    default = r"C:\Program Files\GitHub CLI\gh.exe"
    return default if os.path.exists(default) else None


def applying_list(con: sqlite3.Connection) -> list[str]:
    return sorted(r["ref"] for r in con.execute("SELECT ref FROM feedback WHERE decision='applying'"))


def sync_followed(con: sqlite3.Connection) -> str:
    """يرفع القائمة الحالية إلى GitHub. يعيد وصفًا للنتيجة ويحفظ الحالة في kv(followed_sync)."""
    repo = os.environ.get("RASED_GITHUB_REPO", "").strip()
    if not repo:
        return "المزامنة غير مفعّلة (RASED_GITHUB_REPO غير مضبوط)"
    gh = _gh()
    if not gh:
        return "أداة gh غير مثبتة"
    refs = applying_list(con)
    with _lock:
        try:
            subprocess.run([gh, "secret", "set", "RASED_FOLLOWED", "-R", repo, "--body", json.dumps(refs)],
                           check=True, capture_output=True, timeout=60,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            msg = f"زُومنت {len(refs)} منافسة مع GitHub"
            kv_set(con, "followed_sync", {"ok": True, "count": len(refs), "at": timeutil.iso(timeutil.now())})
        except (subprocess.SubprocessError, OSError) as e:
            err = getattr(e, "stderr", b"") or b""
            msg = f"تعذرت المزامنة: {err.decode('utf-8', 'replace')[:200] or e}"
            kv_set(con, "followed_sync", {"ok": False, "error": msg, "at": timeutil.iso(timeutil.now())})
            log.warning(msg)
    return msg


def sync_in_background(con: sqlite3.Connection) -> None:
    """بعد تغيير القرار: المزامنة في الخلفية حتى لا يتأخر حفظ القرار في الواجهة."""
    if os.environ.get("RASED_GITHUB_REPO"):
        threading.Thread(target=sync_followed, args=(con,), daemon=True).start()
