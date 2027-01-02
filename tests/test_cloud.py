"""رفع الصفحة إلى Cloudflare: ما تغيّر فقط، ولا يقبل العامل إلا هوية مسار الراصد.

الاختبار الكامل يشغّل العامل نفسه محليًا ويحتاج wrangler:  RASED_WRANGLER=1 pytest tests/test_cloud.py
"""
import base64
import json
import os
import shutil
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import httpx
import pytest

from rased import cloud

CLOUD = Path(__file__).resolve().parents[1] / "cloud"
REPO = "anm2r/anm2r.github.io"


def make_site(root: Path, tender="أول") -> Path:
    for name, text in {"index.html": "<h1>راصد</h1>", "404.html": "x", ".nojekyll": "", "awards/index.html": "نسخة", "t/1/index.html": "نسخة",
                       "static/app.js": "let a=1", "static/index.html": "قالب", "api/awards.json": '{"items":[]}', "api/awards-2025.json": "{}",
                       "api/t/1.json": json.dumps({"name": tender}, ensure_ascii=False), "api/t/2.json": '{"name":"ثانٍ"}'}.items():
        p = root / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, "utf-8")
    return root


def test_only_real_content_is_collected(tmp_path):
    files, details = cloud.collect(make_site(tmp_path))
    assert set(files) == {"index.html", "static/app.js", "api/awards.json", "api/awards-2025.json"}
    assert set(details) == {"1", "2"}


def test_incomplete_site_is_never_uploaded(tmp_path):
    (tmp_path / "index.html").write_text("x")
    with pytest.raises(SystemExit):
        cloud.publish(tmp_path, "http://127.0.0.1:1", lambda a: pytest.fail("no request expected"))


def test_batches_respect_the_limit_and_keep_every_row():
    rows = [[str(i), "h", "x" * 150_000] for i in range(7)]
    parts = list(cloud.batches(rows))
    assert [len(p) for p in parts] == [2, 2, 2, 1] and sum(parts, []) == rows


b64 = lambda b: base64.urlsafe_b64encode(b).rstrip(b"=").decode()      # noqa: E731


@pytest.fixture(scope="module")
def worker(tmp_path_factory):
    if not os.getenv("RASED_WRANGLER"):
        pytest.skip("RASED_WRANGLER غير مضبوط")
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import padding, rsa
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    n = key.public_key().public_numbers()
    size = lambda v: v.to_bytes((v.bit_length() + 7) // 8, "big")      # noqa: E731
    jwks = json.dumps({"keys": [{"kid": "k", "kty": "RSA", "n": b64(size(n.n)), "e": b64(size(n.e))}]}).encode()

    class Keys(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(jwks)

        def log_message(self, *a):
            pass
    server = HTTPServer(("127.0.0.1", 0), Keys)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    issuer, url = f"http://127.0.0.1:{server.server_port}", "http://127.0.0.1:8799"

    def token(audience=url, signer=key, **change):
        now = int(time.time())
        claims = {"iss": issuer, "aud": audience, "exp": now + 300, "nbf": now, "repository": REPO, "ref": "refs/heads/main",
                  "workflow_ref": f"{REPO}/.github/workflows/rased.yml@refs/heads/main", **change}
        text = b64(json.dumps({"alg": "RS256", "kid": "k"}).encode()) + "." + b64(json.dumps(claims).encode())
        return text + "." + b64(signer.sign(text.encode(), padding.PKCS1v15(), hashes.SHA256()))
    token.other = rsa.generate_private_key(public_exponent=65537, key_size=2048)

    store = str(tmp_path_factory.mktemp("state"))
    npx = [shutil.which("npx"), "--yes", "wrangler@4"]
    subprocess.run([*npx, "d1", "execute", "rased", "--local", "--persist-to", store, "--file", "schema.sql", "--yes"],
                   cwd=CLOUD, check=True, capture_output=True)
    dev = subprocess.Popen([*npx, "dev", "--port", "8799", "--ip", "127.0.0.1", "--persist-to", store, "--var", f"ISSUER:{issuer}"],
                           cwd=CLOUD, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(60):
            try:
                httpx.get(url + "/api/none.json", timeout=2)
                break
            except httpx.TransportError:
                time.sleep(1)
        yield url, token
    finally:
        if os.name == "nt":
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(dev.pid)], capture_output=True)
        else:
            dev.terminate()
        server.shutdown()


def test_worker_serves_what_was_published(worker, tmp_path):
    url, token = worker
    site = make_site(tmp_path)
    assert cloud.publish(site, url, token) == {"files": 4, "details": 2, "of": [4, 2]}
    assert cloud.publish(site, url, token)["files"] == 0                # لا كتابة بلا تغيير
    make_site(tmp_path, "معدّل")
    assert cloud.publish(site, url, token) == {"files": 0, "details": 1, "of": [4, 2]}
    get = lambda p, **kw: httpx.get(url + p, **kw)                      # noqa: E731
    assert get("/api/t/1.json").json() == {"name": "معدّل"}
    for path in ("/", "/awards/", "/t/1", "/t/1/"):
        assert get(path).text == "<h1>راصد</h1>" and get(path).headers["content-type"].startswith("text/html")
    js = get("/static/app.js")
    assert js.text == "let a=1" and get("/static/app.js", headers={"If-None-Match": js.headers["etag"]}).status_code == 304
    assert get("/static/app.js", headers={"Accept-Encoding": "identity"}).text == "let a=1"
    assert get("/api/t/9.json").status_code == get("/api/none.json").status_code == get("/static/none.js").status_code == 404
    assert httpx.post(url + "/", content=b"x").status_code == 405


def test_worker_rejects_every_other_identity(worker):
    url, token = worker
    bad = [None, "x.y.z", token(audience="https://other.test"), token(signer=token.other), token(exp=int(time.time()) - 5),
           token(repository="someone/else"), token(ref="refs/heads/x"), token(iss="https://evil.test"),
           token(workflow_ref=f"{REPO}/.github/workflows/other.yml@refs/heads/main")]
    for t in bad:
        for method, path in (("GET", "manifest"), ("PUT", "file?path=index.html&hash=" + "0" * 64), ("POST", "details"), ("POST", "finish")):
            r = httpx.request(method, f"{url}/ingest/{path}", headers={"Authorization": f"Bearer {t}"} if t else {}, content=b"[]")
            assert r.status_code == 401, (t, path)
    good = {"Authorization": "Bearer " + token()}
    assert httpx.put(url + "/ingest/file?path=../x.js&hash=" + "0" * 64, headers=good, content=b"x").status_code == 400
