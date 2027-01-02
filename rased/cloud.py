"""رفع الصفحة المولّدة إلى Cloudflare بعد كل جولة: ما تغيّر فقط، وبلا مفتاح مخزّن.

GitHub يوقّع هوية مؤقتة لهذا التشغيل (OIDC)، والعامل في cloud/ يتحقق منها. المحتوى هو site/ نفسه
المنشور في GitHub Pages، أي بعد تفريغ القرارات وما يكشفها.
    python -m rased.cloud site https://rased.<حسابك>.workers.dev
"""
from __future__ import annotations

import gzip
import hashlib
import json
import os
import sys
import time
from pathlib import Path

import httpx

BATCH = 400_000                 # حد المتغير الواحد في D1 ‏2 م.ب


def identity(audience: str) -> str:
    r = httpx.get(os.environ["ACTIONS_ID_TOKEN_REQUEST_URL"], params={"audience": audience}, timeout=30,
                  headers={"Authorization": "Bearer " + os.environ["ACTIONS_ID_TOKEN_REQUEST_TOKEN"]})
    if r.status_code != 200:                               # بلا raise_for_status: رسالته تطبع الرابط في السجل العام
        raise RuntimeError(f"GitHub OIDC: HTTP {r.status_code}")
    return r.json()["value"]


def collect(site: Path) -> tuple[dict[str, bytes], dict[str, str]]:
    """ملفات الواجهة والقوائم، وتفاصيل المنافسات. صفحات المسارات نسخ من index.html فلا تُرفع."""
    files, details = {}, {}
    for p in sorted(site.rglob("*")):
        name = p.relative_to(site).as_posix()
        if not p.is_file() or name == "404.html" or p.name.startswith(".") or (p.name == "index.html" and name != "index.html"):
            continue
        if name.startswith("api/t/"):
            details[p.stem] = p.read_text("utf-8")
        else:
            files[name] = p.read_bytes()
    return files, details


def batches(rows: list[list[str]]):
    part, size = [], 0
    for row in rows:
        n = len(row[2].encode())
        if part and size + n > BATCH:
            yield part
            part, size = [], 0
        part.append(row)
        size += n
    if part:
        yield part


def publish(site: Path, url: str, token=identity) -> dict:
    url = url.rstrip("/")
    files, details = collect(site)
    if "index.html" not in files or not details:
        raise SystemExit("الصفحة غير مكتملة — لم يُرفع شيء")
    digest = lambda b: hashlib.sha256(b).hexdigest()     # noqa: E731
    with httpx.Client(base_url=url, timeout=60) as http:
        def call(method: str, path: str, **kw):
            for wait in (2, 8, None):
                try:                                       # الهوية تنتهي بعد دقائق: واحدة جديدة لكل محاولة فاشلة
                    r = http.request(method, path, headers={"Authorization": "Bearer " + call.token}, **kw)
                    if r.status_code < 400:
                        return r.json()
                    error = f"HTTP {r.status_code}"
                except httpx.TransportError as exc:
                    error = type(exc).__name__
                if wait is None:
                    raise RuntimeError(f"{method} {path.split('?')[0]}: {error}")
                time.sleep(wait)
                call.token = token(url)
        call.token = token(url)
        have = call("GET", "/ingest/manifest")
        old_files, old_details = dict(have["files"]), dict(have["details"])
        rows = [[ref, h, body] for ref, body in details.items() if old_details.get(ref) != (h := digest(body.encode()))]
        for part in batches(rows):
            call("POST", "/ingest/details", content=json.dumps(part, ensure_ascii=False).encode())
        # الملف الأساسي للترسيات بعد سنواته، والصفحة أخيرًا: لا يشير شيء إلى ما لم يُرفع
        changed = [(n, h, b) for n, b in files.items() if old_files.get(n) != (h := digest(b))]
        for name, h, body in sorted(changed, key=lambda x: (x[0] == "index.html", x[0] == "api/awards.json", x[0])):
            call("PUT", "/ingest/file", params={"path": name, "hash": h}, content=gzip.compress(body, mtime=0))
        call("POST", "/ingest/finish", content=json.dumps(list(details)).encode())
    return {"files": len(changed), "details": len(rows), "of": [len(files), len(details)]}


if __name__ == "__main__":
    print("Cloudflare:", publish(Path(sys.argv[1]), sys.argv[2]))
