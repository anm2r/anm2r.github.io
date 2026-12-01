"""إعدادات البنية (مسارات البيانات والأسرار) — تُقرأ من متغيرات البيئة فقط.

الإعدادات التي يغيّرها المستخدم (البريد، المواعيد، قواعد التنبيه...) محفوظة في قاعدة
البيانات وتُدار من شاشة الإعدادات؛ انظر settings.py.
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path


# على Windows نتجنب AppData: التطبيقات المغلّفة (مثل تطبيق Claude) ترى نسخة افتراضية خاصة بها من
# AppData، فتعمل عمليات الراصد المشغّلة من هناك على قاعدة بيانات وأسرار غير التي تراها العمليات
# المشغّلة من سطح المكتب أو عند بدء Windows. مجلد المستخدم ‎%USERPROFILE%\.rased‎ واحد للجميع.
def _default_data_dir() -> Path:
    if os.name == "nt":
        return Path.home() / ".rased" / "data"
    return Path("/var/lib/rased")


def _default_secrets_dir() -> Path:
    if os.name == "nt":
        return Path.home() / ".rased" / "secrets"
    return Path("/etc/rased")


def auth_disabled() -> bool:
    """RASED_AUTH=off: بلا كلمة مرور — للتشغيل المحلي على 127.0.0.1 فقط (يفرضه أمر serve)."""
    return os.environ.get("RASED_AUTH", "on").strip().lower() in ("off", "0", "false", "no")


@dataclass(frozen=True)
class Infra:
    data_dir: Path
    secrets_dir: Path
    public_url: str
    tz: str = "Asia/Riyadh"

    @property
    def db_path(self) -> Path:
        return self.data_dir / "rased.db"

    def secret_path(self, name: str) -> Path:
        return self.secrets_dir / name


def load_infra() -> Infra:
    data = Path(os.environ.get("RASED_DATA_DIR") or _default_data_dir())
    secrets = Path(os.environ.get("RASED_SECRETS_DIR") or _default_secrets_dir())
    url = os.environ.get("RASED_PUBLIC_URL", "http://localhost:8080").rstrip("/")
    return Infra(data_dir=data, secrets_dir=secrets, public_url=url)


# ---------------------------------------------------------------- الأسرار
# تُحفظ الأسرار في ملفات داخل secrets_dir (خارج المستودع، صلاحية 600) ولا تُكتب في السجلات.

def read_secret_json(infra: Infra, name: str) -> dict | None:
    p = infra.secret_path(name)
    if not p.exists():
        return None
    return json.loads(p.read_text(encoding="utf-8"))


def write_secret_json(infra: Infra, name: str, data: dict) -> Path:
    infra.secrets_dir.mkdir(parents=True, exist_ok=True)
    p = infra.secret_path(name)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    tmp.replace(p)
    return p


def mask_email(addr: str | None) -> str:
    """إخفاء البريد في السجلات: ab***@gmail.com"""
    if not addr or "@" not in addr:
        return "—"
    user, dom = addr.split("@", 1)
    return f"{user[:2]}***@{dom}"
