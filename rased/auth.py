"""تسجيل دخول خاص لمستخدم واحد: كلمة مرور مُجزّأة بـ scrypt وجلسة موقّعة في ملف تعريف ارتباط.

- الجلسة HttpOnly وSecure (عبر HTTPS) وSameSite=Lax حتى تفتح روابط البريد البطاقة مباشرة.
- كل طلب يغيّر بيانات (تقييم، إعدادات، اشتراك إشعارات) يتطلب ترويسة X-CSRF تطابق رمز الجلسة،
  فلا يمكن لمعاينة رابط أو صفحة خارجية أن تسجل تقييمًا.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import time

from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer

from .config import Infra, read_secret_json, write_secret_json

SESSION_COOKIE = "rased_session"
SESSION_DAYS = 120


def hash_password(pw: str) -> str:
    salt = secrets.token_bytes(16)
    h = hashlib.scrypt(pw.encode(), salt=salt, n=2 ** 14, r=8, p=1, dklen=32)
    return "scrypt$" + base64.b64encode(salt).decode() + "$" + base64.b64encode(h).decode()


def verify_password(pw: str, stored: str) -> bool:
    try:
        _, salt_b64, h_b64 = stored.split("$")
        salt, h = base64.b64decode(salt_b64), base64.b64decode(h_b64)
    except ValueError:
        return False
    cand = hashlib.scrypt(pw.encode(), salt=salt, n=2 ** 14, r=8, p=1, dklen=32)
    return hmac.compare_digest(cand, h)


def load_auth(infra: Infra) -> dict:
    """auth.json في مجلد الأسرار: {password_hash, session_secret}"""
    a = read_secret_json(infra, "auth.json") or {}
    if not a.get("session_secret"):
        a["session_secret"] = secrets.token_urlsafe(48)
        write_secret_json(infra, "auth.json", a)
    return a


def set_password(infra: Infra, pw: str) -> None:
    if len(pw) < 8:
        raise ValueError("كلمة المرور يجب ألا تقل عن 8 أحرف")
    a = load_auth(infra)
    a["password_hash"] = hash_password(pw)
    a["session_secret"] = secrets.token_urlsafe(48)   # إبطال الجلسات القديمة
    write_secret_json(infra, "auth.json", a)


class Sessions:
    def __init__(self, secret: str):
        self.s = URLSafeTimedSerializer(secret, salt="rased-session")

    def issue(self) -> tuple[str, str]:
        csrf = secrets.token_urlsafe(24)
        return self.s.dumps({"u": "owner", "csrf": csrf, "t": int(time.time())}), csrf

    def read(self, token: str | None) -> dict | None:
        if not token:
            return None
        try:
            return self.s.loads(token, max_age=SESSION_DAYS * 86400)
        except (BadSignature, SignatureExpired):
            return None


class Throttle:
    """إبطاء محاولات الدخول الخاطئة."""

    def __init__(self):
        self.fails: dict[str, list[float]] = {}

    def blocked(self, ip: str) -> bool:
        now = time.time()
        lst = [t for t in self.fails.get(ip, []) if now - t < 900]
        self.fails[ip] = lst
        return len(lst) >= 8

    def fail(self, ip: str):
        self.fails.setdefault(ip, []).append(time.time())

    def ok(self, ip: str):
        self.fails.pop(ip, None)
