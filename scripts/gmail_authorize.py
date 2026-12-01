"""تفويض Gmail لمرة واحدة — بصلاحية الإرسال فقط (gmail.send).

يُشغَّل على جهازك الشخصي (يفتح المتصفح لتسجيل الدخول بحساب Google)، ثم يُنسخ الملف الناتج
gmail_token.json إلى مجلد الأسرار على الخادم (/etc/rased). لا يحتاج الخادم إلى متصفح لهذا.

المتطلبات:
  1) مشروع في Google Cloud Console مع تفعيل Gmail API (مجاني).
  2) شاشة الموافقة OAuth: نوع External، ثم «Publish app» إلى In production
     (في وضع Testing تنتهي صلاحية الرمز بعد 7 أيام فيتوقف البريد).
  3) OAuth Client ID من نوع «Desktop app» وتنزيله باسم client_secret.json.

الاستخدام:
  pip install google-auth-oauthlib
  python scripts/gmail_authorize.py --client client_secret.json --sender you@gmail.com --out gmail_token.json
  scp gmail_token.json ubuntu@SERVER:/tmp/ && ssh ubuntu@SERVER 'sudo install -m 600 -o 10001 /tmp/gmail_token.json /etc/rased/ && rm /tmp/gmail_token.json'
"""
import argparse
import json
import os
import time

SCOPE = "https://www.googleapis.com/auth/gmail.send"


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--client", required=True, help="client_secret.json من Google Cloud (Desktop app)")
    p.add_argument("--sender", required=True, help="عنوان Gmail الذي سيُرسل منه التقرير")
    p.add_argument("--out", default="gmail_token.json")
    a = p.parse_args()

    from google_auth_oauthlib.flow import InstalledAppFlow
    flow = InstalledAppFlow.from_client_secrets_file(a.client, scopes=[SCOPE])
    creds = flow.run_local_server(port=0, prompt="consent", access_type="offline",
                                  authorization_prompt_message="سيُفتح المتصفح لمنح صلاحية الإرسال فقط…")
    if not creds.refresh_token:
        raise SystemExit("لم يُصدر Google رمز تحديث؛ أزل وصول التطبيق من حسابك ثم أعد المحاولة")
    granted = set(creds.scopes or [SCOPE])
    if granted != {SCOPE}:
        raise SystemExit(f"الصلاحيات الممنوحة غير متوقعة: {granted}")
    data = {"client_id": creds.client_id, "client_secret": creds.client_secret, "refresh_token": creds.refresh_token,
            "token_uri": creds.token_uri, "scopes": [SCOPE], "email": a.sender, "created": int(time.time())}
    with open(a.out, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=1)
    try:
        os.chmod(a.out, 0o600)
    except OSError:
        pass
    print(f"تم. الملف: {a.out} — صلاحية الإرسال فقط. انسخه إلى /etc/rased على الخادم ثم احذفه من جهازك.")


if __name__ == "__main__":
    main()
