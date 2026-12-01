/* عامل الخدمة: يستقبل Web Push ويفتح بطاقة المنافسة عند الضغط على الإشعار. */
const SHELL = "rased-shell-v4";
const ASSETS = ["/static/icon.svg", "/static/icon-192.png"];

self.addEventListener("install", (e) => {
  e.waitUntil(caches.open(SHELL).then((c) => c.addAll(ASSETS)).then(() => self.skipWaiting()));
});

self.addEventListener("activate", (e) => {
  e.waitUntil(caches.keys().then((ks) => Promise.all(ks.filter((k) => k !== SHELL).map((k) => caches.delete(k))))
    .then(() => self.clients.claim()));
});

// الملفات الثابتة: من الخادم أولًا (فتظهر التحديثات فورًا)، والذاكرة المؤقتة احتياط عند انقطاع الشبكة.
// البيانات دائمًا من الخادم (لا تخزين لبيانات خاصة).
self.addEventListener("fetch", (e) => {
  const url = new URL(e.request.url);
  if (e.request.method === "GET" && url.origin === location.origin && url.pathname.startsWith("/static/")) {
    e.respondWith(fetch(e.request).then((r) => {
      if (r.ok) { const copy = r.clone(); caches.open(SHELL).then((c) => c.put(e.request, copy)); }
      return r;
    }).catch(() => caches.match(e.request)));
  }
});

self.addEventListener("push", (e) => {
  let d = {};
  try { d = e.data ? e.data.json() : {}; } catch (_) { d = { title: "راصد اعتماد", body: e.data && e.data.text() }; }
  e.waitUntil(self.registration.showNotification(d.title || "راصد اعتماد", {
    body: d.body || "", tag: d.tag || undefined, dir: "rtl", lang: "ar",
    icon: "/static/icon-192.png", badge: "/static/icon-192.png", data: { url: d.url || "/today" },
  }));
});

self.addEventListener("notificationclick", (e) => {
  e.notification.close();
  const target = new URL((e.notification.data && e.notification.data.url) || "/today", self.location.origin);
  e.waitUntil((async () => {
    const all = await self.clients.matchAll({ type: "window", includeUncontrolled: true });
    for (const c of all) {
      if (new URL(c.url).origin === target.origin) {
        await c.focus();
        c.postMessage({ type: "navigate", url: target.pathname });
        return;
      }
    }
    await self.clients.openWindow(target.href);
  })());
});
