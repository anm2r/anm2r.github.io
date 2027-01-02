// يعرض صفحة الراصد من KV وD1، ويستقبل تحديثاتها من مسار rased.yml فقط.
// لا مفتاح مخزّنًا: GitHub يوقّع هوية مؤقتة لكل تشغيل (OIDC)، ونتحقق من توقيعها ومن المستودع والمسار والفرع.
const ISSUER = "https://token.actions.githubusercontent.com";
const TYPES = { html: "text/html", js: "text/javascript", css: "text/css", json: "application/json", svg: "image/svg+xml",
  png: "image/png", webmanifest: "application/manifest+json", txt: "text/plain" };
const PATH = /^(?:[\w-]+\/)*[\w-]+(?:\.[\w-]+)+$/;
const KEEP_DAYS = 30;                 // تفاصيل ما أُغلق تبقى مدة حتى تعمل روابط التنبيهات

let keys = { at: 0, url: "", list: [] };

const reply = (status, data) => Response.json(data, { status, headers: { "Cache-Control": "no-store" } });
const bytes = (s) => Uint8Array.from(atob(s.replace(/-/g, "+").replace(/_/g, "/")), (c) => c.charCodeAt(0));
const json = (s) => JSON.parse(new TextDecoder().decode(bytes(s)));

async function signingKey(issuer, kid) {
  const find = () => keys.url === issuer && keys.list.find((k) => k.kid === kid);
  // مفتاح غير معروف: نعيد الجلب، مرة كل دقيقة على الأكثر
  if (!find() && (keys.url !== issuer || Date.now() - keys.at > 60_000)) {
    const r = await fetch(issuer + "/.well-known/jwks");
    if (!r.ok) throw new Error("jwks " + r.status);
    keys = { at: Date.now(), url: issuer, list: (await r.json()).keys };
  }
  return find();
}

async function authorized(request, env) {
  const [head, body, sign, extra] = (request.headers.get("Authorization") || "").replace(/^Bearer /, "").split(".");
  if (!sign || extra !== undefined) return false;
  let header, claims;
  try { header = json(head); claims = json(body); } catch (_) { return false; }
  const issuer = env.ISSUER || ISSUER, now = Date.now() / 1000;
  if (header.alg !== "RS256" || claims.iss !== issuer || claims.aud !== new URL(request.url).origin) return false;
  if (!(claims.exp > now) || !(claims.nbf <= now + 60)) return false;
  if (claims.repository !== env.REPOSITORY || claims.workflow_ref !== env.WORKFLOW || claims.ref !== "refs/heads/main") return false;
  const jwk = await signingKey(issuer, header.kid);
  if (!jwk) return false;
  const key = await crypto.subtle.importKey("jwk", { kty: jwk.kty, n: jwk.n, e: jwk.e },
    { name: "RSASSA-PKCS1-v1_5", hash: "SHA-256" }, false, ["verify"]);
  try {
    return await crypto.subtle.verify("RSASSA-PKCS1-v1_5", key, bytes(sign), new TextEncoder().encode(head + "." + body));
  } catch (_) { return false; }
}

async function ingest(request, env, url) {
  if (!await authorized(request, env)) return reply(401, { error: "unauthorized" });
  const now = new Date().toISOString(), what = url.pathname.slice("/ingest/".length);
  if (what === "manifest" && request.method === "GET") {
    const [files, details] = await env.DB.batch([env.DB.prepare("SELECT path, hash FROM files"), env.DB.prepare("SELECT ref, hash FROM details")]);
    return reply(200, { files: files.results.map((r) => [r.path, r.hash]), details: details.results.map((r) => [r.ref, r.hash]) });
  }
  if (what === "file" && request.method === "PUT") {
    const path = url.searchParams.get("path") || "", hash = url.searchParams.get("hash") || "";
    if (!PATH.test(path) || !/^[0-9a-f]{64}$/.test(hash) || !request.body) return reply(400, { error: "bad file" });
    await env.FILES.put(path, request.body, { metadata: { hash } });
    await env.DB.prepare("INSERT INTO files VALUES(?1,?2,?3) ON CONFLICT(path) DO UPDATE SET hash=?2, updated=?3").bind(path, hash, now).run();
    return reply(200, { ok: true });
  }
  if (what === "details" && request.method === "POST") {       // [[ref, hash, body], …] يفككها D1 نفسه
    const r = await env.DB.prepare(`INSERT INTO details
      SELECT value->>0, value->>1, value->>2, ?2 FROM json_each(?1) WHERE true
      ON CONFLICT(ref) DO UPDATE SET hash=excluded.hash, body=excluded.body, updated=excluded.updated`).bind(await request.text(), now).run();
    return reply(200, { written: r.meta.changes });
  }
  if (what === "finish" && request.method === "POST") {        // [ref, …] المعروض الآن
    const old = new Date(Date.now() - KEEP_DAYS * 86400_000).toISOString();
    const r = await env.DB.prepare("DELETE FROM details WHERE updated < ?2 AND ref NOT IN (SELECT value FROM json_each(?1))").bind(await request.text(), old).run();
    return reply(200, { removed: r.meta.changes });
  }
  return reply(404, { error: "not found" });
}

async function page(request, env, path) {
  const head = { "X-Content-Type-Options": "nosniff", "Referrer-Policy": "strict-origin-when-cross-origin", "X-Frame-Options": "DENY" };
  const detail = path.match(/^api\/t\/([\w-]+)\.json$/);
  if (detail) {
    const row = await env.DB.prepare("SELECT body FROM details WHERE ref=?").bind(detail[1]).first();
    return row ? new Response(row.body, { headers: { ...head, "Content-Type": "application/json; charset=utf-8", "Cache-Control": "no-store" } })
      : reply(404, { error: "not found" });
  }
  // مسارات الواجهة (/awards، /t/123 …) كلها صفحة واحدة
  const name = PATH.test(path) ? path : /^(api|static)(\/|$)/.test(path) ? "" : "index.html";
  const { value, metadata } = name ? await env.FILES.getWithMetadata(name, "stream") : {};
  if (!value) return reply(404, { error: "not found" });
  const etag = `W/"${metadata.hash}"`, type = TYPES[name.split(".").pop()] || "application/octet-stream";
  Object.assign(head, { ETag: etag, "Cache-Control": name.startsWith("api/") ? "no-store" : "no-cache" });
  if (request.headers.get("If-None-Match") === etag) { await value.cancel(); return new Response(null, { status: 304, headers: head }); }
  return new Response(value, { encodeBody: "manual", headers: { ...head, "Content-Encoding": "gzip",
    "Content-Type": type + (/^(text|application\/(json|manifest))/.test(type) ? "; charset=utf-8" : "") } });
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    try {
      if (url.pathname.startsWith("/ingest/")) return await ingest(request, env, url);
      if (request.method !== "GET" && request.method !== "HEAD") return reply(405, { error: "method not allowed" });
      return await page(request, env, url.pathname.replace(/^\/+|\/+$/g, ""));
    } catch (e) {
      console.error(url.pathname, e);
      return reply(500, { error: "internal error" });
    }
  },
};
