"""قنوات الإرسال: البريد (أساسي)، Web Push، ntfy (اختياري)، Telegram (اختياري بالكامل).

بيانات الاعتماد تُقرأ من مجلد الأسرار خارج المستودع ولا تُطبع في السجلات:
  gmail_token.json   ← scripts/gmail_authorize.py (صلاحية gmail.send فقط)
  smtp.json          ← {"host","port","user","password","from","security":"starttls|ssl"}
  vapid.json         ← python -m rased vapid
  telegram.json      ← {"token","chat_id"} (اختياري)
"""
from __future__ import annotations

import base64
import json
import logging
import smtplib
import ssl
import time
from email.message import EmailMessage
from email.utils import formataddr, make_msgid

import httpx

from .config import Infra, mask_email, read_secret_json, write_secret_json

log = logging.getLogger("rased.notify")

GMAIL_SCOPE = "https://www.googleapis.com/auth/gmail.send"


class NotifyError(RuntimeError):
    pass


# ================================================================ البريد

def build_message(to: str, subject: str, html: str, text: str, from_addr: str, from_name: str) -> EmailMessage:
    msg = EmailMessage()
    msg["To"] = to
    msg["From"] = formataddr((from_name, from_addr)) if from_addr else from_name
    msg["Subject"] = subject
    msg["Message-ID"] = make_msgid(domain="rased.local")
    msg.set_content(text or " ", charset="utf-8")
    msg.add_alternative(html, subtype="html", charset="utf-8")
    return msg


def _gmail_access_token(infra: Infra) -> tuple[str, dict]:
    tok = read_secret_json(infra, "gmail_token.json")
    if not tok:
        raise NotifyError("لم يُفوَّض Gmail بعد: شغّل scripts/gmail_authorize.py وانسخ gmail_token.json إلى مجلد الأسرار")
    if GMAIL_SCOPE not in (tok.get("scopes") or [GMAIL_SCOPE]):
        raise NotifyError("رمز Gmail لا يحمل صلاحية gmail.send")
    if tok.get("access_token") and tok.get("expiry", 0) > time.time() + 60:
        return tok["access_token"], tok
    r = httpx.post(tok.get("token_uri", "https://oauth2.googleapis.com/token"), data={
        "client_id": tok["client_id"], "client_secret": tok["client_secret"],
        "refresh_token": tok["refresh_token"], "grant_type": "refresh_token"}, timeout=30)
    if r.status_code != 200:
        err = r.json().get("error", r.status_code) if r.headers.get("content-type", "").startswith("application/json") else r.status_code
        raise NotifyError(f"تعذر تجديد رمز Gmail ({err}). إن كان التطبيق في وضع Testing فالرمز ينتهي بعد 7 أيام — "
                          "انقله إلى In production ثم أعد التفويض")
    j = r.json()
    tok["access_token"] = j["access_token"]
    tok["expiry"] = time.time() + int(j.get("expires_in", 3600))
    write_secret_json(infra, "gmail_token.json", tok)
    return tok["access_token"], tok


def send_email(infra: Infra, s: dict, subject: str, html: str, text: str = "") -> str:
    to = s.get("email_to")
    if not to:
        raise NotifyError("لم يُحدَّد بريد المستلم في الإعدادات")
    if s["email_transport"] == "gmail_api":
        access, tok = _gmail_access_token(infra)
        msg = build_message(to, subject, html, text, tok.get("email", ""), s["email_from_name"])
        raw = base64.urlsafe_b64encode(msg.as_bytes()).decode()
        r = httpx.post("https://gmail.googleapis.com/gmail/v1/users/me/messages/send",
                       headers={"Authorization": f"Bearer {access}"}, json={"raw": raw}, timeout=60)
        if r.status_code >= 300:
            raise NotifyError(f"رفض Gmail الإرسال (HTTP {r.status_code})")
        mid = r.json().get("id", "")
    else:
        cfg = read_secret_json(infra, "smtp.json")
        if not cfg:
            raise NotifyError("لا يوجد smtp.json في مجلد الأسرار")
        msg = build_message(to, subject, html, text, cfg.get("from") or cfg["user"], s["email_from_name"])
        ctx = ssl.create_default_context()
        port = int(cfg.get("port", 587))
        if cfg.get("security", "starttls") == "ssl":
            with smtplib.SMTP_SSL(cfg["host"], port, context=ctx, timeout=60) as sm:
                sm.login(cfg["user"], cfg["password"])
                sm.send_message(msg)
        else:
            with smtplib.SMTP(cfg["host"], port, timeout=60) as sm:
                sm.starttls(context=ctx)
                sm.login(cfg["user"], cfg["password"])
                sm.send_message(msg)
        mid = msg["Message-ID"]
    log.info("أُرسل البريد إلى %s: %s", mask_email(to), subject)
    return mid


# ================================================================ Web Push

def vapid_keys(infra: Infra) -> dict | None:
    return read_secret_json(infra, "vapid.json")


def generate_vapid(infra: Infra, contact: str = "mailto:admin@localhost") -> dict:
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    key = ec.generate_private_key(ec.SECP256R1())
    priv_pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                 serialization.NoEncryption()).decode()
    pub = key.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    data = {"private_pem": priv_pem, "public_key": base64.urlsafe_b64encode(pub).decode().rstrip("="),
            "contact": contact}
    write_secret_json(infra, "vapid.json", data)
    return data


def send_push(con, infra: Infra, title: str, body: str, url: str, tag: str | None = None) -> dict:
    from pywebpush import WebPushException, webpush
    keys = vapid_keys(infra)
    if not keys:
        raise NotifyError("مفاتيح VAPID غير موجودة: شغّل python -m rased vapid")
    subs = con.execute("SELECT * FROM push_subs").fetchall()
    if not subs:
        raise NotifyError("لا يوجد جهاز مشترك بالإشعارات بعد")
    from py_vapid import Vapid
    vapid = Vapid.from_pem(keys["private_pem"].encode())
    payload = json.dumps({"title": title, "body": body, "url": url, "tag": tag or url}, ensure_ascii=False)
    ok, gone = 0, 0
    for sub in subs:
        info = {"endpoint": sub["endpoint"], "keys": json.loads(sub["keys"])}
        try:
            webpush(info, payload, vapid_private_key=vapid, vapid_claims={"sub": keys.get("contact", "mailto:admin@localhost")},
                    ttl=6 * 3600, timeout=30)
            ok += 1
        except WebPushException as e:
            code = getattr(e.response, "status_code", None)
            if code in (404, 410):
                con.execute("DELETE FROM push_subs WHERE endpoint=?", (sub["endpoint"],))
                gone += 1
            else:
                log.warning("تعذر إرسال إشعار لجهاز: HTTP %s", code)
    if ok == 0:
        raise NotifyError("لم يصل الإشعار لأي جهاز" + (f" (أُزيل {gone} اشتراك منتهٍ)" if gone else ""))
    return {"sent": ok, "removed": gone}


# ================================================================ ntfy (بديل خفيف اختياري)

def send_ntfy(s: dict, title: str, body: str, url: str) -> None:
    if not s.get("ntfy_topic"):
        raise NotifyError("لم يُحدَّد موضوع ntfy")
    r = httpx.post(s["ntfy_server"].rstrip("/") + "/", json={
        "topic": s["ntfy_topic"], "title": title, "message": body, "click": url, "tags": ["clipboard"],
        "actions": [{"action": "view", "label": "فتح البطاقة", "url": url}]}, timeout=30)
    if r.status_code >= 300:
        raise NotifyError(f"ntfy HTTP {r.status_code}")


# ================================================================ Telegram (اختياري بالكامل)

def send_telegram(infra: Infra, text: str) -> None:
    cfg = read_secret_json(infra, "telegram.json")
    if not cfg:
        raise NotifyError("Telegram غير مُعد (اختياري)")
    r = httpx.post(f"https://api.telegram.org/bot{cfg['token']}/sendMessage",
                   json={"chat_id": cfg["chat_id"], "text": text, "disable_web_page_preview": True}, timeout=30)
    if r.status_code >= 300:
        raise NotifyError(f"Telegram HTTP {r.status_code}")


# ================================================================ الموزّع

class Notifier:
    """يرسل عبر القنوات المفعلة، ويمكن استبداله في الاختبارات."""

    def __init__(self, con, infra: Infra):
        self.con, self.infra = con, infra

    def email(self, s, subject, html, text="") -> str:
        return send_email(self.infra, s, subject, html, text)

    def short_alert(self, s: dict, title: str, body: str, url: str, tag: str) -> list[str]:
        """تنبيه مختصر بعد الجولة. يعيد أسماء القنوات التي نجحت."""
        sent, errors = [], []
        if s["channel_mode"] == "email_push":
            try:
                send_push(self.con, self.infra, title, body, url, tag)
                sent.append("push")
            except Exception as e:  # noqa: BLE001
                errors.append(f"push: {e}")
        if s.get("ntfy_enabled"):
            try:
                send_ntfy(s, title, body, url)
                sent.append("ntfy")
            except Exception as e:  # noqa: BLE001
                errors.append(f"ntfy: {e}")
        if s.get("telegram_enabled"):
            try:
                send_telegram(self.infra, f"{title}\n{body}\n{url}")
                sent.append("telegram")
            except Exception as e:  # noqa: BLE001
                errors.append(f"telegram: {e}")
        if not sent and s.get("alert_email_when_no_push") and s.get("email_to"):
            html = (f'<div dir="rtl" style="font-family:Tahoma,Arial;font-size:15px;line-height:1.7">'
                    f'<b>{_esc(title)}</b><br>{_esc(body).replace(chr(10), "<br>")}<br><br>'
                    f'<a href="{_esc(url)}" style="background:#0f5132;color:#fff;padding:10px 14px;'
                    f'border-radius:8px;text-decoration:none;font-weight:700">فتح البطاقة</a></div>')
            try:
                self.email(s, f"تنبيه راصد اعتماد | {title}", html, f"{body}\n{url}")
                sent.append("email")
            except Exception as e:  # noqa: BLE001
                errors.append(f"email: {e}")
        for e in errors:
            log.warning("قناة تنبيه تعذرت — %s", e)
        return sent

    def push_report_notice(self, s: dict, title: str, body: str, url: str) -> list[str]:
        if s["channel_mode"] != "email_push" and not s.get("ntfy_enabled"):
            return []
        out = []
        if s["channel_mode"] == "email_push":
            try:
                send_push(self.con, self.infra, title, body, url, "daily-report")
                out.append("push")
            except Exception as e:  # noqa: BLE001
                log.warning("إشعار التقرير تعذر: %s", e)
        if s.get("ntfy_enabled"):
            try:
                send_ntfy(s, title, body, url)
                out.append("ntfy")
            except Exception as e:  # noqa: BLE001
                log.warning("ntfy تعذر: %s", e)
        return out


def _esc(s: str) -> str:
    import html
    return html.escape(s or "")
