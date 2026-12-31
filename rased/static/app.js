/* راصد اعتماد — واجهة PWA خفيفة بلا مكتبات */
"use strict";

const $view = document.getElementById("view");
const state = { me: null, settings: null };

const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

function toast(msg, ms = 3200) {
  const t = document.getElementById("toast");
  t.textContent = msg; t.classList.add("show");
  clearTimeout(toast._h); toast._h = setTimeout(() => t.classList.remove("show"), ms);
}

class AuthError extends Error {}

// الوضع الثابت (GitHub Pages): لا خادم؛ ردود الـAPI ملفات JSON يولّدها كل تشغيل على GitHub Actions
const STATIC_MODE = window.RASED_STATIC || null;
if (STATIC_MODE) document.body.classList.add("static-mode");

function staticPath(path) {
  const u = new URL(path, location.origin);
  const p = u.pathname;
  if (p === "/api/tenders") return `/api/tenders-${u.searchParams.get("view") || "all"}.json`;
  const m = p.match(/^\/api\/tenders\/(.+)$/);
  if (m) return `/api/t/${m[1]}.json`;
  if (p === "/api/report" && u.searchParams.get("d")) return "/api/report.json";   // الأيام السابقة غير مصدّرة
  return p + ".json";
}

/* ------------------------------------------------------------ الجوال ↔ GitHub (الوضع الثابت)
   مفتاح GitHub (Fine-grained token) يُحفظ على هذا الجهاز فقط، ومحصور بمستودع الراصد وبصلاحيتين:
   Actions (تشغيل جولة ومتابعتها) وVariables (قائمة «سأتقدم لها» في متغير المستودع RASED_FOLLOWED،
   وهو غير ظاهر للعامة). لا خادم وسيط: الطلبات من الجوال إلى api.github.com مباشرة. */
const GH = {
  key: "rased_gh_token",
  token() { try { return localStorage.getItem(this.key) || ""; } catch (_) { return ""; } },
  setToken(v) { try { v ? localStorage.setItem(this.key, v) : localStorage.removeItem(this.key); } catch (_) { /* لا شيء */ } },
  linked() { return !!(STATIC_MODE && STATIC_MODE.repo && this.token()); },
  async req(method, path, body, allow404 = false) {
    const r = await fetch("https://api.github.com" + path, {
      method, cache: "no-store",
      headers: { "Authorization": "Bearer " + this.token(), "Accept": "application/vnd.github+json",
                 "X-GitHub-Api-Version": "2022-11-28", ...(body ? { "Content-Type": "application/json" } : {}) },
      body: body ? JSON.stringify(body) : undefined,
    });
    if (allow404 && r.status === 404) return null;
    if (r.status === 401) throw new Error("مفتاح GitHub غير صالح أو انتهت صلاحيته — حدّثه من «الإعدادات»");
    if (r.status === 403 || r.status === 404) throw new Error("مفتاح GitHub لا يملك الصلاحية المطلوبة على مستودع الراصد");
    if (!r.ok) throw new Error("GitHub HTTP " + r.status);
    return r.status === 204 || r.status === 201 ? true : r.json();
  },
  // تقييماتك: متغير المستودع RASED_FEEDBACK = {رقم مرجعي: {d: القرار، r: السبب، t: الوقت}}
  // يقرؤه كل تشغيل على GitHub فيتعلم منه الترتيب والترشيح، ويرسل تنبيهات «سأتقدم لها».
  async feedback() {
    const v = await this.req("GET", `/repos/${STATIC_MODE.repo}/actions/variables/RASED_FEEDBACK`, null, true);
    let map = {};
    try { map = v ? JSON.parse(v.value || "{}") : {}; } catch (_) { map = {}; }
    if (!v) {   // ترحيل القائمة القديمة RASED_FOLLOWED (سأتقدم لها فقط)
      const old = await this.req("GET", `/repos/${STATIC_MODE.repo}/actions/variables/RASED_FOLLOWED`, null, true);
      try { JSON.parse(old?.value || "[]").forEach(ref => { map[ref] = { d: "applying", r: null }; }); } catch (_) { /* لا شيء */ }
    }
    this.remember(map);
    return map;
  },
  remember(map) {
    state.feedback = map;
    state.followed = new Set(Object.entries(map).filter(([, v]) => v.d === "applying").map(([k]) => String(k)));
  },
  async followed() { await this.feedback(); return state.followed; },
  async saveFeedback(map) {
    const value = JSON.stringify(map);
    const path = `/repos/${STATIC_MODE.repo}/actions/variables`;
    // PATCH يعيد 204 عند النجاح، و404 إن لم يُنشأ المتغير بعد فننشئه
    const done = await this.req("PATCH", `${path}/RASED_FEEDBACK`, { name: "RASED_FEEDBACK", value }, true);
    if (done === null) await this.req("POST", path, { name: "RASED_FEEDBACK", value });
  },
  async setDecision(ref, decision, reason) {
    const map = await this.feedback();          // آخر نسخة (قد يكون جهازك غيّرها)
    if (decision) map[String(ref)] = { d: decision, r: reason || null, t: new Date().toISOString() };
    else delete map[String(ref)];
    await this.saveFeedback(map);
    this.remember(map);
    return map;
  },
  async dispatch() {
    await this.req("POST", `/repos/${STATIC_MODE.repo}/actions/workflows/rased.yml/dispatches`, { ref: "main" });
  },
  async latestRun() {
    const r = await this.req("GET", `/repos/${STATIC_MODE.repo}/actions/workflows/rased.yml/runs?per_page=1`);
    return r.workflow_runs?.[0] || null;
  },
  async runStep(runId) {
    const r = await this.req("GET", `/repos/${STATIC_MODE.repo}/actions/runs/${runId}/jobs`);
    const steps = r.jobs?.[0]?.steps || [];
    return (steps.find(s => s.status === "in_progress") || {}).name || "";
  },
};

async function api(method, path, body) {
  if (STATIC_MODE) {
    if (method !== "GET") throw new Error("هذه الصفحة للعرض فقط؛ الرصد يعمل تلقائيًا على GitHub");
    const sp = staticPath(path);
    if (!sp) throw new Error("التقارير السابقة غير متاحة في هذه الصفحة");
    const r = await fetch(sp + "?t=" + Date.now(), { cache: "no-store" });
    if (!r.ok) throw new Error(r.status === 404 ? "غير موجودة في آخر تحديث" : "HTTP " + r.status);
    return r.json();
  }
  const opt = { method, headers: { "Accept": "application/json" }, credentials: "same-origin" };
  if (body !== undefined) { opt.headers["Content-Type"] = "application/json"; opt.body = JSON.stringify(body); }
  if (method !== "GET" && state.me) opt.headers["X-CSRF"] = state.me.csrf;
  const r = await fetch(path, opt);
  if (r.status === 401) throw new AuthError("login");
  let j = null; try { j = await r.json(); } catch (_) { /* لا شيء */ }
  if (!r.ok) throw new Error(j?.error || (typeof j?.detail === "string" ? j.detail : "HTTP " + r.status));
  return j;
}

/* رد متأخر لشاشة غادرها المستخدم لا يُرسم: كل تنقل يزيد الرقم، وما بدأ قبله يُهمل عند وصوله */
let navSeq = 0;
class StaleScreen extends Error {}
async function forScreen(promise) {
  const seq = navSeq;
  try { return await promise; }
  finally { if (seq !== navSeq) throw new StaleScreen(); }
}

/* ------------------------------------------------------------ الدخول */
function renderLogin() {
  navSeq++;
  state.me = null;
  setTab(null);
  document.body.classList.add("is-login");
  document.getElementById("tabs").hidden = true;
  document.getElementById("lastok").hidden = true;
  document.getElementById("scanProgress").hidden = true;
  document.getElementById("scanBtn").hidden = true;
  $view.innerHTML = `
  <form class="login card" id="loginForm">
    <h1>تسجيل الدخول</h1>
    <p class="muted">سجل تفضيلاتك وتقييماتك محمي بكلمة مرور خاصة.</p>
    <label for="pw">كلمة المرور</label>
    <input id="pw" type="password" autocomplete="current-password" required>
    <div style="margin-top:14px"><button class="btn" type="submit">دخول</button></div>
    <p class="muted" id="loginErr"></p>
  </form>`;
  document.getElementById("loginForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      await api("POST", "/api/login", { password: document.getElementById("pw").value });
      await loadMe(); route();
    } catch (err) { document.getElementById("loginErr").textContent = err.message; }
  });
}

async function loadMe() {
  state.me = await api("GET", "/api/me");
  const el = document.getElementById("lastok");
  el.textContent = "آخر رصد ناجح: " + state.me.last_success_short;
  el.title = "آخر رصد ناجح: " + state.me.last_success_label;
  el.hidden = false;
  document.body.classList.remove("is-login");
  document.getElementById("tabs").hidden = false;
  document.getElementById("scanBtn").hidden = false;
  scanPoll();
  if (STATIC_MODE) {
    document.body.classList.toggle("gh-linked", GH.linked());
    if (!loadMe._resumed) { loadMe._resumed = true; ghResume(); }
  }
}

/* ------------------------------------------------------------ زر «رصد الآن» */
// يطلب جولة فورية في أي وقت، ثم يتابع حالتها حتى تنتهي ويحدّث الشاشة الحالية.
const scan = { timer: null, watching: false, baseline: null };
const REFRESH_VIEWS = ["/", "/all", "/today", "/makkah", "/candidates", "/applying", "/status", "/markets"];

function scanSet(label, busy, title) {
  const b = document.getElementById("scanBtn");
  document.getElementById("scanLabel").textContent = busy ? "حالة الرصد" : label;
  const progress = document.getElementById("scanProgress");
  progress.hidden = !busy;
  if (progress.textContent !== label) progress.textContent = busy ? label : "";
  b.disabled = busy; b.classList.toggle("busy", busy); b.title = title || "";
}

function minutesSince(iso) {
  const t = Date.parse(iso || "");
  return isNaN(t) ? null : Math.max(0, Math.round((Date.now() - t) / 60000));
}

async function scanPoll() {
  clearTimeout(scan.timer);
  let st;
  try { st = await api("GET", "/api/scan"); }
  catch (e) { if (e instanceof AuthError) return; scan.timer = setTimeout(scanPoll, 8000); return; }
  const hb = minutesSince(st.worker_heartbeat);
  const workerDown = hb === null || hb > 2;
  if (st.running) {
    const m = minutesSince(st.running.started_at);
    const p = st.progress;
    // مثل: «المسح الشامل 3/10» أو «التفاصيل 5/12»
    const step = p ? `${p.phase}${p.done ? " " + p.done + (p.total ? "/" + p.total : "") : ""}` : "";
    scanSet(step ? `جارٍ الرصد: ${step}` : "جارٍ الرصد…", true, `بدأت الجولة منذ ${m ?? 0} دقيقة`);
    scan.watching = true;
  } else if (st.requested) {
    scanSet(workerDown ? "العامل متوقف" : "يبدأ الرصد…", true,
      workerDown ? "العامل لا يعمل؛ شغّل start-rased.ps1 أو أعد تشغيل الجهاز" : "سيبدأ العامل الجولة خلال ثوانٍ");
    scan.watching = true;
  } else {
    scanSet("رصد الآن", false, st.backlog
      ? `مسح منصة اعتماد الآن · تفاصيل ${st.backlog} منافسة تُستكمل في الخلفية`
      : "مسح منصة اعتماد ورصد المنافسات الآن");
    if (scan.watching && st.last && st.last.id !== scan.baseline) {
      scan.watching = false;
      const l = st.last;
      // نتيجة ثابتة أعلى الشاشة حتى يخفيها المستخدم، والقوائم تُرتَّب «الأحدث رصدًا» فيظهر الجديد أولًا
      state.scanResult = l;
      if (l.status === "ok" && l.new_count) ["all", "makkah", "candidates"].forEach(v => {
        const p = listPreferences.get(v) || { query: "" };
        p.sort = "found"; listPreferences.set(v, p);
      });
      try { await loadMe(); } catch (_) { /* لا شيء */ }
      if (REFRESH_VIEWS.includes(location.pathname)) route(true);
      return;
    }
    showLastScan(st.last);
    return;   // لا جولة نشطة: لا حاجة للمتابعة
  }
  scan.timer = setTimeout(scanPoll, 4000);
}

const timeAr = (iso) => { const t = Date.parse(iso || ""); return isNaN(t) ? "" :
  new Date(t).toLocaleTimeString("ar-SA-u-nu-latn", { timeZone: "Asia/Riyadh", hour: "numeric", minute: "2-digit" }); };

// في الشريط العلوي دائمًا: «آخر رصد: 10:30 ص · 8 جديدة»
function showLastScan(l) {
  const el = document.getElementById("lastok");
  if (!l || l.status === "running" || !l.finished_at) return;
  const res = l.status === "failed" ? "تعذر" : `${l.new_count ?? 0} جديدة`;
  el.textContent = `آخر رصد: ${timeAr(l.finished_at)} · ${res}`;
  el.title = `آخر جولة: ${l.fetched ?? 0} منافسة فُحصت، منها ${l.new_count ?? 0} جديدة — اضغط لسجل الرصد`;
}

// شريط نتيجة آخر «رصد الآن» أعلى الشاشات
function scanBanner() {
  const l = state.scanResult;
  if (!l) return "";
  const cls = l.status === "ok" ? "ok" : l.status === "partial" ? "warn" : "bad";
  const body = l.status === "failed"
    ? `تعذر الرصد الساعة ${timeAr(l.finished_at)}: ${esc((l.error || "خطأ غير معروف").slice(0, 140))}`
    : `اكتمل الرصد الساعة ${timeAr(l.finished_at)}: فُحصت <b>${l.fetched ?? 0}</b> منافسة، منها <b>${l.new_count ?? 0}</b> جديدة`
      + (l.status === "partial" ? ` (تغطية جزئية)` : "")
      + (l.new_count ? ` — تظهر أولًا بعلامة «جديدة اليوم».` : " — لا جديد منذ الجولة السابقة.");
  return `<div class="banner ${cls} scan-result" role="status"><span>${body}</span>
    <button type="button" class="text-btn" id="dismissScan" aria-label="إخفاء نتيجة الرصد">إخفاء</button></div>`;
}

document.addEventListener("click", (e) => {
  if (e.target.id !== "dismissScan") return;
  state.scanResult = null;
  e.target.closest(".scan-result")?.remove();
});

// متابعة جولة GitHub حتى تنتهي، ثم تحديث الصفحة ونتيجة الرصد
const RUN_KEY = "rased_gh_run";
async function ghWatch(runId) {
  clearTimeout(ghWatch._t);
  try { localStorage.setItem(RUN_KEY, String(runId)); } catch (_) { /* لا شيء */ }
  let run;
  try { run = await GH.req("GET", `/repos/${STATIC_MODE.repo}/actions/runs/${runId}`); }
  catch (e) { ghWatch._t = setTimeout(() => ghWatch(runId), 10000); return; }
  if (run.status !== "completed") {
    const step = await GH.runStep(runId).catch(() => "");
    const mins = minutesSince(run.run_started_at || run.created_at) ?? 0;
    scanSet(`جارٍ الرصد على GitHub${step ? ": " + step : "…"}`, true, `بدأ منذ ${mins} دقيقة — يستغرق عادة 3 إلى 7 دقائق`);
    ghWatch._t = setTimeout(() => ghWatch(runId), 6000);
    return;
  }
  try { localStorage.removeItem(RUN_KEY); } catch (_) { /* لا شيء */ }
  scanSet("رصد الآن", false);
  if (run.conclusion !== "success") {
    toast("تعذر الرصد على GitHub — راجع «سجل التشغيل» في الإعدادات", 9000);
    return;
  }
  const st = await api("GET", "/api/scan").catch(() => null);
  if (st?.last) {
    state.scanResult = st.last;
    if (st.last.new_count) ["all", "makkah", "candidates"].forEach(v => {
      const p = listPreferences.get(v) || { query: "" }; p.sort = "found"; listPreferences.set(v, p);
    });
    showLastScan(st.last);
  }
  if (REFRESH_VIEWS.includes(location.pathname.replace(/\/+$/, "") || "/")) route(true);
}

// عند فتح التطبيق: استئناف متابعة جولة جارية (يدوية أو مجدولة)
async function ghResume() {
  if (!GH.linked()) return;
  try { state.followed = await GH.followed(); } catch (_) { /* لا شيء */ }
  let id = null;
  try { id = localStorage.getItem(RUN_KEY); } catch (_) { /* لا شيء */ }
  if (!id) {
    const r = await GH.latestRun().catch(() => null);
    if (r && r.status !== "completed") id = r.id;
  }
  if (id) ghWatch(id);
}

async function startScan() {
  if (STATIC_MODE) {
    // لا خادم هنا: الجولة تُطلق على GitHub مباشرة من الجوال بمفتاحك، وتُتابَع حتى تنتهي
    if (!GH.linked()) {
      toast("لتشغيل الرصد من الجوال اربطه بـ GitHub مرة واحدة من «الإعدادات».", 7000);
      history.pushState(null, "", "/settings"); route();
      return;
    }
    scanSet("يبدأ الرصد على GitHub…", true);
    try {
      const before = await GH.latestRun();
      await GH.dispatch();
      let run = null;
      for (let i = 0; i < 20 && !run; i++) {       // ظهور التشغيل الجديد يستغرق ثوانٍ
        await new Promise(r => setTimeout(r, 3000));
        const r = await GH.latestRun();
        if (r && (!before || r.id !== before.id)) run = r;
      }
      if (!run) throw new Error("لم يبدأ التشغيل على GitHub بعد — حاول بعد دقيقة");
      ghWatch(run.id);
    } catch (e) {
      scanSet("رصد الآن", false);
      toast("تعذر بدء الرصد: " + e.message, 8000);
    }
    return;
  }
  scanSet("يبدأ الرصد…", true);
  try {
    const st = await api("POST", "/api/run-now");
    scan.baseline = st.last ? st.last.id : null;
    scan.watching = true;
    toast(st.message);
  } catch (e) {
    if (e instanceof AuthError) return renderLogin();
    toast(e.message, 6000);
  }
  scanPoll();
}

document.getElementById("scanBtn").addEventListener("click", startScan);

/* ------------------------------------------------------------ البطاقات */
// قائمة اعتماد تعيد أحيانًا 0 لكراسة قيمتها الفعلية في صفحة المنافسة أعلى، فلا نقول «مجانية» قبل قراءتها
const priceLabel = (p, basicOk) => p > 0 ? Number(p).toLocaleString("en-US", { maximumFractionDigits: 2 }) + " ريال"
  : (basicOk ? (p === 0 ? "مجانية" : "—") : "لم تُقرأ بعد");

// «2026-12-30T10:00:00+03:00» ← «2026-12-30 10:00» (توقيت مكة كما يعرضه اعتماد)
const dt = (iso, withTime = true) => {
  const m = /^(\d{4}-\d{2}-\d{2})T(\d{2}:\d{2})/.exec(iso || "");
  return m ? (withTime ? `${m[1]} ${m[2]}` : m[1]) : "—";
};

// «جديدة اليوم»: رُصدت لأول مرة اليوم بتوقيت مكة (first_seen_at بتوقيت +03:00)
const todayRiyadh = () => new Date().toLocaleDateString("en-CA", { timeZone: "Asia/Riyadh" });
const isNewToday = (t) => (t.first_seen_at || "").slice(0, 10) === todayRiyadh();

const countdownUnits = ["يوم", "ساعة", "دقيقة", "ثانية"];
const secondsPerUnit = [86400, 3600, 60, 1];

function countdownContent(remaining, precise) {
  const seconds = Math.ceil(remaining / 1000);
  if (seconds <= 0) return "انتهى موعد التقديم";
  const units = precise ? secondsPerUnit : secondsPerUnit.slice(0, 3);
  const displayed = precise ? seconds : Math.ceil(seconds / 60) * 60;
  return units.map((unit, i) => {
    const value = Math.floor((i === 0 ? displayed : displayed % secondsPerUnit[i - 1]) / unit);
    return `<span class="countdown-unit"><b>${i ? String(value).padStart(2, "0") : value}</b><small>${countdownUnits[i]}</small></span>`;
  }).join("");
}

function countdown(deadline, precise = false) {
  const end = Date.parse(deadline);
  if (!Number.isFinite(end)) return "";
  const remaining = end - Date.now();
  return `<div class="countdown ${precise ? "countdown-precise" : "countdown-compact"}${remaining <= 0 ? " over" : remaining < 72 * 3600000 ? " urgent" : ""}" data-end="${end}">
    <span class="countdown-label">الوقت المتبقي</span><span class="countdown-units" role="timer" aria-live="off">${countdownContent(remaining, precise)}</span>
  </div>`;
}

function durationLabel(t) {
  const raw = String(t.contract_duration || "").trim();
  if (!raw) return t.basic_ok ? "غير مذكورة" : "قيد الجلب";
  const m = /^(\d+)\s*(يوم|شهر|سنة|أسبوع)$/.exec(raw);
  if (!m) return raw;
  const n = Number(m[1]);
  const [one, two, few] = {
    يوم: ["يوم واحد", "يومان", "أيام"], شهر: ["شهر واحد", "شهران", "أشهر"],
    سنة: ["سنة واحدة", "سنتان", "سنوات"], أسبوع: ["أسبوع واحد", "أسبوعان", "أسابيع"]
  }[m[2]];
  return n === 1 ? one : n === 2 ? two : n + " " + (n >= 3 && n <= 10 ? few : m[2]);
}

function summaryCard(t) {
  const title = `/t/${encodeURIComponent(t.ref)}`;
  return `<article class="card summary-card">
    <div class="summary-head">
      <span class="meta">${esc(t.agency || "جهة غير محددة")}</span>
      <span class="score-tag" aria-label="درجة الملاءمة ${esc(t.score)} من 100">${esc(t.score)} <small>ملاءمة</small></span>
    </div>
    <h3><a class="title" href="${title}" data-link>${esc(t.name)}</a></h3>
    <p class="summary-place"><span class="nav-icon place-icon" aria-hidden="true"></span>${esc(t.place || "الموقع غير محدد")}</p>
    <div class="summary-labels">
      ${t.priority?.eligible&&t.priority.score>=90?`<span class="tag">أولوية ${t.priority.score} / 100</span>`:""}
      ${isNewToday(t) ? `<span class="tag new-tag">جديدة اليوم</span>` : ""}
      ${STATIC_MODE && state.feedback?.[String(t.ref)] ? `<span class="tag">${esc({ fits: "تناسبني", not_fit: "لا تناسبني", applying: "سأتقدم لها" }[state.feedback[String(t.ref)].d] || "")}</span>` : ""}
      <span class="pill ${esc(t.class_status)}">${esc(t.class_label)}</span>
      ${t.decision_label ? `<span class="tag">${esc(t.decision_label)}</span>` : ""}
    </div>
    ${visited.set.has(t.ref)?'<small class="muted">سبق الاطلاع</small>':""}
    <div class="summary-facts">
      <div class="booklet-price"><span class="muted">قيمة الكراسة</span><strong>${esc(priceLabel(t.booklet_price, t.basic_ok))}</strong></div>
      <div class="duration" title="مدة التنفيذ أو العقد الواردة في إعلان اعتماد"><span class="muted">مدة التنفيذ</span><strong>${esc(durationLabel(t))}</strong></div>
      <div class="deadline-summary"><span class="muted">آخر موعد للتقديم</span><strong>${esc(t.deadline_display || "غير متاح")}</strong></div>
    </div>
    <div class="card-tools">
      <button data-save="${esc(t.ref)}" aria-pressed="${saved.set.has(t.ref)}">${saved.set.has(t.ref)?"محفوظة ✓":"حفظ"}</button>
      <button data-compare="${esc(t.ref)}" aria-pressed="${comparing.has(t.ref)}">${comparing.has(t.ref)?"محددة ✓":"+ مقارنة"}</button>
      <small>${t.last_enquiry?"الاستفسارات · "+dateOnly(t.last_enquiry):""}</small>
    </div>
    <div class="summary-foot">
      ${countdown(t.deadline)}
      <a class="details-link" href="${title}" data-link aria-label="تفاصيل: ${esc(t.name)}">التفاصيل <span aria-hidden="true">←</span></a>
    </div>
  </article>`;
}

function detailCard(t) {
  const dec = `<span data-card-decision ${t.decision_label ? "" : "hidden"}> · <span class="tag">${esc(t.decision_label || "")}</span></span>`;
  const dur = durationLabel(t);
  return `
  <article class="card tender-detail">
    <div class="meta">${t.ttype ? `<span class="ttype">${esc(t.ttype)}</span> ` : ""}${esc(t.agency || "جهة غير محددة")}
      · ملاءمة ${esc(t.score)}${dec}</div>
    <h1 class="title">${esc(t.name)}</h1>
    <div class="facts tender-key-facts">
      <div class="execution-duration"><span>مدة التنفيذ</span><b>${esc(dur)}</b></div>
      <div><span>قيمة الكراسة</span><b>${esc(priceLabel(t.booklet_price, t.basic_ok))}</b></div>
    </div>
    <div class="activity"><span>النشاط</span> ${esc(actOf(t))}${t.activity ? ` <small>— ${esc(t.activity)}</small>` : ""}</div>
    <div class="pill ${esc(t.class_status)}">${esc(t.class_label)}</div>
    <div class="pill deadline">آخر موعد لتقديم العروض: ${esc(t.deadline_display || "موعد التقديم غير متاح")}
</div>
    ${countdown(t.deadline, true)}
    <div class="facts">
      <div><span>آخر استفسار</span><b>${dateOnly(t.last_enquiry)}</b></div>
      <div><span>نوع المنافسة</span><b>${esc(t.ttype||"—")}</b></div>
      <div><span>تاريخ النشر</span><b class="ltr">${esc(dt(t.published_at, false))}</b></div>
      <div><span>تاريخ ووقت فتح العروض</span><b class="ltr">${esc(dt(t.opening))}</b></div>
    </div>
    ${t.priority?`<details class="health"><summary>${t.priority.review?"تحتاج تحققًا":t.priority.eligible?"الأولوية المقترحة "+t.priority.score+" / 100":"خارج قائمة الأولوية"} · تغطية المعايير ${t.priority.coverage}%</summary><p>تحتسب الأولوية من المعايير المتاحة فقط. لا تفترض خبرة أو قدرة مالية أو مدة مناسبة دون بيانات. راجع شروط الإعلان قبل التقديم.</p></details>`:""}
    <div class="kv">المكان: <b>${esc(t.place)}</b><br>
      الرقم المرجعي: <b class="ltr">${esc(t.ref)}</b></div>
    <div class="actions">
      <a class="btn" href="#rate" id="rateLink">تقييم الفرصة</a>
      <a class="btn outline" href="${esc(t.etimad_url)}" target="_blank" rel="noopener">فتح إعلان اعتماد</a>
    </div>
  </article>`;
}

const list = (items, empty) => items.length
  ? `<div class="cards-grid">${items.map(summaryCard).join("")}</div>`
  : `<div class="empty card">${esc(empty)}</div>`;

/* ------------------------------------------------------------ الفرز: النشاط الرئيسي ومكان المنافسة */
const ALL = "__all__";
const prefLoad = (k) => { try { return localStorage.getItem(k) || ALL; } catch (_) { return ALL; } };
const prefSave = (k, v) => { try { localStorage.setItem(k, v); } catch (_) { /* لا شيء */ } };
state.act = prefLoad("rased_main_act");
state.place = prefLoad("rased_place");

const actOf = (t) => t.main_activity || "نشاط غير محدد";
// الأنشطة الرئيسية التي تظهر أولًا في القائمة
const ACT_FIRST = ["المقاولات", "التشغيل والصيانة والنظافة للمنشآت"];
const clean = (s) => String(s || "").replace(/\s+/g, " ").trim();
const regionsOf = (t) => (t.regions || []).map(clean).filter(Boolean);
const citiesOf = (t) => (t.cities || []).map(clean).filter(Boolean);

function placeMatch(t, v) {
  if (v === ALL) return true;
  const [kind, name] = [v.slice(0, 2), v.slice(2)];
  return kind === "r:" ? regionsOf(t).includes(name) : citiesOf(t).includes(name);
}
const actMatch = (t, v) => v === ALL || actOf(t) === v;
const byCat = (items) => items.filter(t => actMatch(t, state.act) && placeMatch(t, state.place));

function actSelect(items) {
  // العدّ ضمن المكان المختار، حتى تعكس الأرقام ما سيظهر فعلًا
  const pool = items.filter(t => placeMatch(t, state.place));
  const counts = new Map();
  pool.forEach(t => counts.set(actOf(t), (counts.get(actOf(t)) || 0) + 1));
  if (state.act !== ALL && !counts.has(state.act)) counts.set(state.act, 0);
  const rank = (a) => { const i = ACT_FIRST.indexOf(a); return i < 0 ? 99 : i; };
  const acts = [...counts.entries()].sort((a, b) => rank(a[0]) - rank(b[0]) || b[1] - a[1] || a[0].localeCompare(b[0], "ar"));
  const opt = (k, label, n) => `<option value="${esc(k)}" ${state.act === k ? "selected" : ""}>${esc(label)} (${n})</option>`;
  return `<div class="actfilter"><label for="actSel">النشاط الرئيسي</label>
    <select id="actSel">${opt(ALL, "كل الأنشطة", pool.length)}${acts.map(([a, n]) => opt(a, a, n)).join("")}</select></div>`;
}

function placeSelect(items) {
  const pool = items.filter(t => actMatch(t, state.act));
  const regionCount = new Map(), cityCount = new Map(), cityRegion = new Map();
  pool.forEach(t => {
    const rs = regionsOf(t), cs = citiesOf(t);
    rs.forEach(r => regionCount.set(r, (regionCount.get(r) || 0) + 1));
    cs.forEach(c => {
      cityCount.set(c, (cityCount.get(c) || 0) + 1);
      if (rs.length === 1 && !cityRegion.has(c)) cityRegion.set(c, rs[0]);   // المدينة تُنسب لمنطقتها
    });
  });
  const sel = (v) => state.place === v ? "selected" : "";
  const home = (r) => /مكة/.test(r) ? 0 : 1;
  const regions = [...regionCount.entries()].sort((a, b) => home(a[0]) - home(b[0]) || b[1] - a[1]);
  const groups = regions.map(([r, n]) => {
    const cities = [...cityCount.entries()].filter(([c]) => cityRegion.get(c) === r).sort((a, b) => b[1] - a[1]);
    return `<optgroup label="${esc(r)}"><option value="${esc("r:" + r)}" ${sel("r:" + r)}>كل ${esc(r)} (${n})</option>` +
      cities.map(([c, k]) => `<option value="${esc("c:" + c)}" ${sel("c:" + c)}>${esc(c)} (${k})</option>`).join("") + `</optgroup>`;
  }).join("");
  const orphan = [...cityCount.entries()].filter(([c]) => !regionCount.has(cityRegion.get(c) || ""));
  const orphanGroup = orphan.length ? `<optgroup label="مدن أخرى">${orphan.sort((a, b) => b[1] - a[1])
    .map(([c, k]) => `<option value="${esc("c:" + c)}" ${sel("c:" + c)}>${esc(c)} (${k})</option>`).join("")}</optgroup>` : "";
  const missing = state.place !== ALL && !pool.some(t => placeMatch(t, state.place))
    ? `<option value="${esc(state.place)}" selected>${esc(state.place.slice(2))} (0)</option>` : "";
  return `<div class="actfilter"><label for="placeSel">مكان المنافسة</label>
    <select id="placeSel"><option value="${ALL}" ${sel(ALL)}>كل الأماكن (${pool.length})</option>${missing}${groups}${orphanGroup}</select></div>`;
}

const filtersActive = () => state.act !== ALL || state.place !== ALL;
const catBar = (items) => `${actSelect(items)}${placeSelect(items)}`;
function resetFilters() {
  state.act = state.place = ALL;
  prefSave("rased_main_act", ALL);
  prefSave("rased_place", ALL);
}
function setFilter(input) {
  if (input.id === "actSel") { state.act = input.value; prefSave("rased_main_act", state.act); }
  else if (input.id === "placeSel") { state.place = input.value; prefSave("rased_place", state.place); }
  else return false;
  return true;
}

document.addEventListener("change", (e) => {
  if (e.target.closest(".report-filters") && setFilter(e.target)) route(true);
});

/* ------------------------------------------------------------ عداد الوقت المتبقي */
let lastCountdownMinute = -1;
function tickCountdowns() {
  const now = Date.now();
  const minute = Math.floor(now / 60000);
  const selector = minute === lastCountdownMinute ? ".countdown-precise" : ".countdown";
  lastCountdownMinute = minute;
  document.querySelectorAll(`${selector}:not(.over)`).forEach(el => {
    const remaining = Number(el.dataset.end) - now;
    const precise = el.classList.contains("countdown-precise");
    el.classList.toggle("over", remaining <= 0);
    el.classList.toggle("urgent", remaining > 0 && remaining < 72 * 3600000);
    el.querySelector(".countdown-units").innerHTML = countdownContent(remaining, precise);
  });
}
setInterval(tickCountdowns, 1000);

/* ------------------------------------------------------------ الشاشات */
async function viewToday(dayParam) {
  setTab(dayParam ? null : "today");
  const r = await forScreen(api("GET", "/api/report" + (dayParam ? "?d=" + encodeURIComponent(dayParam) : "")));
  if (dayParam && r.date !== dayParam) throw new Error("هذا التقرير غير متاح في النسخة الحالية");
  const cls = { full: "ok", partial: "warn", failed: "bad", in_progress: "info" }[r.coverage] || "info";
  const statusLine = r.coverage === "in_progress"
    ? `التقرير بعد الجولة الختامية عند ${r.schedule.at(-1)} بتوقيت مكة`
    : r.coverage_line.replace(/^[^—]+—\s*/, "");
  const statusTitle = { full: "تغطية كاملة", partial: "تغطية جزئية", failed: "تعذّر الرصد", in_progress: "التقرير قيد الإعداد" }[r.coverage];
  const fullMode = !!dayParam;
  const noneMsg = r.coverage === "full" ? "لا توجد منافسات جديدة."
    : "لم تُرصد منافسات حتى آخر فحص ناجح.";
  const section = (title, items, empty) => {
    const filtered = byCat(items);
    const message = items.length && filtersActive() ? "لا توجد منافسات تطابق الفلاتر الحالية." : empty;
    return `<h2>${title} (${filtered.length})</h2>${list(filtered, message)}`;
  };
  $view.innerHTML = `
    <header class="page-heading"><div><h1>${fullMode ? "القائمة الكاملة" : "تقرير اليوم"}</h1>
      <p>${esc(r.date_label)}</p></div>
      ${fullMode ? '<a class="details-link" href="/today" data-link>تقرير اليوم</a>' : ""}
    </header>
    ${scanBanner()}
    <section class="report-health banner ${cls}" aria-label="حالة الرصد">
      <div><strong>${esc(statusTitle)}</strong><p>${esc(statusLine)}</p></div>
      <a href="/status" data-link>سجل الرصد <span aria-hidden="true">←</span></a>
    </section>
    <p class="banner info">يشمل الملخص المنافسات الجديدة منذ آخر تقرير مُرسل، بما فيها ما رُصد بعد إرساله.
      <a href="/all" data-link>كل المنافسات المفتوحة المحفوظة ←</a></p>
    <div class="stats" aria-label="نتائج الرصد">
      <div class="stat"><span>فرص جديدة</span><b>${r.counts.new}</b></div>
      <div class="stat"><span>مرشحة</span><b>${r.counts.candidates}</b></div>
      <div class="stat"><span>منطقة مكة</span><b>${r.counts.makkah}</b></div>
    </div>
    ${r.changes.length ? `<h2>تغييرات في منافسات تتابعها</h2>` + r.changes.map(c => `
      <div class="banner warn"><a href="/t/${encodeURIComponent(c.ref)}" data-link>${esc(c.name)}</a><br>
      ${c.field === "deadline" ? "موعد الإغلاق" : "شرط التصنيف"}: ${esc(c.old || "—")} ← ${esc(c.new || "—")}</div>`).join("") : ""}
    ${r.all.length || filtersActive() ? `<div class="report-filters filter-panel">
      <div class="filters">${catBar(r.all)}</div>
      ${filtersActive() ? '<button class="text-btn" id="resetReportFilters" type="button">مسح الفلاتر</button>' : ""}
    </div>` : ""}
    ${!r.all.length ? list([], noneMsg) : fullMode ? section("جميع المنافسات", r.all, noneMsg) : `
    ${section("منافسات قد تناسبك", r.candidates, "لا توجد منافسات مرشحة في هذا التقرير.")}
    ${section("فرص منطقة مكة", r.makkah, "لا توجد فرص في منطقة مكة في هذا التقرير.")}
    ${r.other_regions.length ? `<h2>بقية المناطق</h2><div class="card">${r.other_regions.map(([n, c]) => `${esc(n)}: <b>${c}</b>`).join(" · ")}</div>` : ""}
    ${r.counts.new ? `<a class="details-link" href="/day/${r.date}" data-link>القائمة الكاملة (${r.counts.new}) ←</a>` : ""}`}
  `;
  document.getElementById("resetReportFilters")?.addEventListener("click", () => { resetFilters(); route(true); });
}

const searchKey = (value) => clean(value).toLowerCase().normalize("NFKC")
  .replace(/[\u064B-\u065F\u0670ـ]/g, "").replace(/[أإآٱ]/g, "ا")
  .replace(/[٠-٩]/g, d => "٠١٢٣٤٥٦٧٨٩".indexOf(d))
  .replace(/[۰-۹]/g, d => "۰۱۲۳۴۵۶۷۸۹".indexOf(d));

const listPreferences = new Map();
const sortTenders = {
  priority:(a,b)=>Number(!!b.priority?.eligible)-Number(!!a.priority?.eligible)||(b.priority?.score||0)-(a.priority?.score||0)||b.score-a.score,
  // الأحدث رصدًا: ما اكتشفه الراصد في آخر جولة أولًا (حتى لو نُشر في اعتماد قبل أيام)
  found: (a, b) => (b.first_seen_at || "").localeCompare(a.first_seen_at || "")
    || (b.published_at || "").localeCompare(a.published_at || ""),
  score: (a, b) => b.score - a.score,
  deadline: (a, b) => (a.deadline ? Date.parse(a.deadline) : Infinity) - (b.deadline ? Date.parse(b.deadline) : Infinity),
  recent: (a, b) => (b.published_at || b.first_seen_at || "").localeCompare(a.published_at || a.first_seen_at || ""),
};

async function viewMarkets() {
  setTab("markets");
  const data = await forScreen(api("GET","/api/markets"));
  const today=todayRiyadh();
  const sources=data.sources;
  const items=data.items.filter(t=>!t.end||t.end>=today);
  const stale=s=>!s.checked||Date.now()-Date.parse(s.checked)>48*3600000;
  const status=s=>stale(s)?"قراءة قديمة":s.error?"تأخر التحديث":s.via_local?"فحص محلي":"آخر قراءة";
  const names=["فرصة","مناقصة",...sources.map(s=>s.name).filter(n=>!["فرصة","مناقصة"].includes(n))];
  const options=names.map(name=>[name,items.filter(t=>t.sources.some(s=>s.name===name)).length]);
  let current=state.marketSource||"";
  $view.innerHTML=`<header class="page-heading list-heading"><h1>فرص المنصات</h1><a class="btn" href="/all" data-link>منافسات اعتماد ←</a></header>
  <section class="filter-panel"><label>ابحث في المنصات السبع<input type="search" id="marketQ" placeholder="المشروع، المدينة، النشاط أو المرجع"></label>
  <div class="quick sources">${[["",items.length],...options].map(([n,c])=>`<button data-source="${esc(n)}">${esc(n||"الكل")} <b>${c}</b></button>`).join("")}</div>
  <details class="health"><summary>حالة المصادر · ${sources.filter(s=>!stale(s)&&!s.error).length} من ${sources.length} بقراءة حديثة</summary>
  ${sources.map(s=>`<p>${esc(s.name)} · ${status(s)} <b dir="ltr">${dt(s.checked)}</b>${s.cloudChecked?` · السحابة <b dir="ltr">${dt(s.cloudChecked)}</b>`:""}</p>`).join("")}</details></section>
  <p class="muted" id="marketCount"></p><div id="offers" class="cards-grid"></div>`;
  const q=document.getElementById("marketQ");
  q.value=state.marketQuery||"";
  function draw(){
    state.marketSource=current;state.marketQuery=q.value;
    document.querySelectorAll("[data-source]").forEach(b=>b.setAttribute("aria-pressed",String(b.dataset.source===current)));
    const terms=searchKey(q.value).split(/\s+/);
    const result=items.filter(t=>(!current||t.sources.some(s=>s.name===current))&&terms.every(w=>searchKey([t.title,t.city,...t.sources.flatMap(s=>[s.ref,s.name,s.category])].join(" ")).includes(w)));
    document.getElementById("marketCount").textContent=result.length+" فرصة · المواعيد بتوقيت مكة";
    document.getElementById("offers").innerHTML=result.map(t=>`<article class="card summary-card" data-market-id="${esc(t.id)}">
    <div class="summary-head"><b class="score-tag">${t.sources.map(s=>esc(s.name)).join(" · ")}</b><span class="meta">${esc(t.city||"الموقع غير مذكور")}</span></div>
    <h3>${esc(t.title)}</h3><span class="muted">${esc(t.sources[0].category||"")}</span>
    <div class="offer-end">${esc(t.kind)} <b dir="ltr">${esc(t.end||"")}</b></div>
    ${t.sources.map(s=>`<a class="btn outline" href="${esc(s.url)}" target="_blank" rel="noopener noreferrer">فتح في ${esc(s.name)}${s.name==="سقف"?" · #"+esc(s.ref):""} ←</a>`).join("")}</article>`).join("")||'<div class="empty card">لا توجد نتائج مطابقة.</div>';
  }
  document.querySelectorAll("[data-source]").forEach(b=>b.onclick=()=>{current=b.dataset.source;draw()});
  q.oninput=draw;
  draw();
}


function storedSet(key) {
  let set;
  try { set = new Set(JSON.parse(localStorage.getItem(key)||"[]")); } catch { set = new Set(); }
  return {set, toggle(ref,force) {
    if(force||!set.has(ref))set.add(ref);else set.delete(ref);
    try { localStorage.setItem(key,JSON.stringify([...set])); } catch {}
  }};
}
const saved=storedSet("rased_saved_v1"), visited=storedSet("rased_read_v1"), comparing=new Set();
const dateOnly = val => val ? new Date(val).toLocaleDateString("ar-EG-u-nu-latn",{timeZone:"Asia/Riyadh",day:"numeric",month:"short",year:"numeric"}) : "غير معلن";
function durationDays(t){
 const m=/^(\d+)\s*(يوم|شهر|سنة|أسبوع)$/.exec(t.contract_duration||"");
 return m ? Number(m[1])*({يوم:1,شهر:30,سنة:365,أسبوع:7}[m[2]]) : null;
}
function board(items){
 const now=Date.now(), today=todayRiyadh();
 const counters=[["all","المفتوحة",items.length],["new","جديدة اليوم",items.filter(t=>t.first_seen_at?.startsWith(today)).length],
 ["week","تغلق بأسبوع",items.filter(t=>Date.parse(t.deadline)>now&&Date.parse(t.deadline)-now<=604800000).length],
 ["top","أولوية عالية",items.filter(t=>t.priority?.eligible&&t.priority.score>=90).length]];
 return `<div class="overview">${counters.map(([k,l,n])=>`<button data-scope="${k}"><strong>${n}</strong>${l}</button>`).join("")}</div>`;
}
function extras(items){
 const choices=(id,label,values)=>`<label>${label}<select data-opt="${id}"><option value="">الكل</option>${values.map(([v,l])=>`<option value="${esc(v)}">${esc(l)}</option>`).join("")}</select></label>`;
 const vals=k=>[...new Set(items.map(t=>t[k]).filter(Boolean))].sort((a,b)=>a.localeCompare(b,"ar")).map(x=>[x,x]);
 return `<div class="extra-fields">
 ${choices("price","قيمة الكراسة",[["free","مجانية"],["low","حتى 500 ريال"],["medium","501–1500 ريال"],["high","أكثر من 1500 ريال"],["unknown","غير مذكورة"]])}
 ${choices("length","مدة التنفيذ التقريبية",[["short","حتى 90 يومًا"],["year","91 يومًا إلى سنة"],["long","أكثر من سنة"],["unknown","غير متاحة"]])}
 ${choices("ttype","نوع المنافسة",vals("ttype"))}${choices("agency","الجهة",vals("agency"))}
 </div>`;
}
function matchExtra(t,opts){
 const n=durationDays(t),p=t.booklet_price;
 return (!opts.ttype||opts.ttype===t.ttype)&&(!opts.agency||opts.agency===t.agency)
 &&(!opts.price||({free:p===0&&!!t.basic_ok,low:p>0&&p<=500,medium:p>500&&p<=1500,high:p>1500,unknown:p==null||(!t.basic_ok&&p===0)})[opts.price])
 &&(!opts.length||({short:n!=null&&n<=90,year:n>90&&n<=365,long:n>365,unknown:n==null})[opts.length]);
}
function panelModal(title,content){
 const dlg=document.createElement("dialog");
 dlg.className="inspector";
 dlg.innerHTML=`<div class="page-heading"><h2>${esc(title)}</h2><button class="text-btn" data-dismiss>إغلاق ×</button></div>${content}`;
 document.body.append(dlg);dlg.querySelector("[data-dismiss]").onclick=()=>dlg.close();
 dlg.addEventListener("close",()=>dlg.remove());
 dlg.addEventListener("click",e=>{if(e.target.closest("a[data-link]"))dlg.close()});
 dlg.showModal();return dlg;
}
function compare(items){
 const rows=items.filter(t=>comparing.has(t.ref));
 if(rows.length<2)return toast("اختر منافستين أو ثلاثًا من البطاقات للمقارنة");
 const cols=[["المنافسة",t=>t.name],["الجهة",t=>t.agency],["المكان",t=>t.place],["الملاءمة",t=>t.score+" / 100"],["مدة التنفيذ",durationLabel],["الكراسة",t=>priceLabel(t.booklet_price,t.basic_ok)],["الاستفسارات",t=>dateOnly(t.last_enquiry)],["التقديم",t=>t.deadline_display],["التصنيف",t=>t.class_label]];
 panelModal("مقارنة المنافسات",`<div style="overflow:auto"><table>${cols.map(([name,f])=>`<tr><th>${name}</th>${rows.map(t=>`<td>${esc(f(t))}</td>`).join("")}</tr>`).join("")}</table></div>`);
}
function calendar(items){
 const dlg=panelModal("تقويم المنافسات",'<div id="cal"></div>'),cal=dlg.querySelector("#cal");
 let month=todayRiyadh().slice(0,7),type="deadline";
 function draw(){
 const [y,m]=month.split("-").map(Number),first=new Date(Date.UTC(y,m-1,1)),total=new Date(Date.UTC(y,m,0)).getUTCDate();
 const events=items.filter(t=>t[type]?.startsWith(month));
 cal.innerHTML=`<div class="quick"><button data-m="-1">السابق</button><b>${first.toLocaleDateString("ar-EG-u-nu-latn",{month:"long",year:"numeric",timeZone:"UTC"})}</b><button data-m="1">التالي</button><select aria-label="الموعد"><option value="deadline">تقديم العروض</option><option value="last_enquiry">الاستفسارات</option></select></div><div class="month">${["ح","ن","ث","ر","خ","ج","س"].map(x=>`<b>${x}</b>`).join("")}${"<i></i>".repeat(first.getUTCDay())}${Array.from({length:total},(_,i)=>{
 const date=month+"-"+String(i+1).padStart(2,"0"),n=events.filter(t=>t[type].startsWith(date)).length;
 return `<button data-day="${date}" ${n?"":"disabled"}>${i+1}<small>${n||" "}</small></button>`}).join("")}</div><div id="dayList">اختر يومًا لعرض المنافسات المطابقة.</div>`;
 const select=cal.querySelector("select"); select.value=type;select.onchange=()=>{type=select.value;draw()};
 cal.querySelectorAll("[data-m]").forEach(b=>b.onclick=()=>{month=new Date(Date.UTC(y,m-1+Number(b.dataset.m),1)).toISOString().slice(0,7);draw()});
 cal.querySelectorAll("[data-day]").forEach(b=>b.onclick=()=>{cal.querySelectorAll("[data-day]").forEach(x=>x.setAttribute("aria-pressed",String(x===b)));cal.querySelector("#dayList").innerHTML=events.filter(t=>t[type].startsWith(b.dataset.day)).map(t=>`<p><a data-link href="/t/${esc(t.ref)}">${esc(t.name)}</a></p>`).join("")});
 }
 draw();
}


async function viewList(view, title, empty) {
  setTab(view);
  let r;
  if (STATIC_MODE && view === "applying") {
    // في الجوال: القائمة من متغير المستودع، والبطاقات من «كل المنافسات»
    if (!GH.linked()) { $view.innerHTML = linkPrompt("لعرض قائمة «سأتقدم لها» وتعديلها من الجوال"); return; }
    const [set, all] = await forScreen(Promise.all([GH.followed(), api("GET", "/api/tenders?view=all")]));
    state.followed = set;
    const items = all.items.filter(t => set.has(String(t.ref)));
    r = { view, count: items.length, items };
  } else {
    r = await forScreen(api("GET", "/api/tenders?view=" + view));
  }
  const prefs = listPreferences.get(view) || { query: "", sort: view === "candidates" ? "score" : view === "applying" ? "deadline" : "recent" };
  listPreferences.set(view, prefs);
  prefs.opts ||= {};
  const allItems = new Map(r.items.map(t=>[t.ref,t]));
  for(const ref of comparing)if(!allItems.has(ref))comparing.delete(ref);
  let displayed = [];
  $view.innerHTML = `<header class="page-heading list-heading"><h1>${esc(title)}</h1></header>${scanBanner()}
    ${view==="all"?board(r.items):""}
    <section class="filter-panel" aria-label="البحث والفرز">
      <div class="list-controls">
        <label class="search-field" for="tenderSearch">بحث في المنافسات
          <input id="tenderSearch" type="search" placeholder="الاسم أو الجهة أو الرقم المرجعي" value="${esc(prefs.query)}">
        </label>
        <div class="filter-tools" id="filterTools">
          <div class="filters" id="listFilters"></div>
          <label for="sortTenders">الترتيب
            <select id="sortTenders">
              <option value="priority">الأولوية المقترحة</option><option value="recent">الأحدث نشرًا</option><option value="found">الأحدث رصدًا</option><option value="deadline">الأقرب إغلاقًا</option><option value="score">الأعلى ملاءمة</option>
            </select>
          </label>
          ${extras(r.items)}
        </div>
      </div>
      <div class="quick" role="group" aria-label="تصفية سريعة">
        ${view==="all"?"":`<button type="button" data-scope="all">الكل</button>
        <button type="button" data-scope="new">جديدة اليوم</button>
        <button type="button" data-scope="week">تغلق خلال أسبوع</button>`}
        <button data-scope="saved">المحفوظة</button>
        <button data-scope="unread">لم أفتحها</button>
        <button id="dates">التقويم</button>
        <button id="compact">مختصر</button>
        <button id="compare">مقارنة</button>
      </div>
      <div class="filter-summary">
        <p id="resultCount" role="status"></p>
        <button class="text-btn filter-toggle" id="toggleFilters" aria-controls="filterTools" aria-expanded="false" type="button">الفرز والفلاتر</button>
        <button class="text-btn" id="resetListFilters" type="button">مسح البحث والفلاتر</button>
      </div>
    </section>
    <section id="tenderResults" aria-label="نتائج البحث"></section>`;
  const input = document.getElementById("tenderSearch");
  const sort = document.getElementById("sortTenders");
  const filters = document.getElementById("listFilters");
  const reset = document.getElementById("resetListFilters");
  const tools = document.getElementById("filterTools");
  const toggle = document.getElementById("toggleFilters");
  const count = document.getElementById("resultCount");
  const results = document.getElementById("tenderResults");
  sort.value = prefs.sort;
  const compareBtn=document.getElementById("compare");
  const compact=document.getElementById("compact");
  function density(){results.classList.toggle("dense",!!prefs.dense);compact.textContent=prefs.dense?"مفصّل":"مختصر"}
  compact.onclick=()=>{prefs.dense=!prefs.dense;density()};
  density();
  document.getElementById("dates").onclick=()=>calendar(displayed);
  compareBtn.onclick=()=>compare(r.items);
  const extraInputs=[...tools.querySelectorAll("[data-opt]")];
  extraInputs.forEach(el=>{el.value=prefs.opts[el.dataset.opt]||"";el.onchange=()=>{prefs.opts[el.dataset.opt]=el.value;renderResults()}});
  results.onclick=e=>{
    const btn=e.target.closest("[data-save],[data-compare]");
    if(!btn)return;
    if(btn.dataset.save){
      saved.toggle(btn.dataset.save);
      if(prefs.scope==="saved"){renderResults();return}
      btn.textContent=saved.set.has(btn.dataset.save)?"محفوظة ✓":"حفظ";
      btn.setAttribute("aria-pressed",String(saved.set.has(btn.dataset.save)));
    }else{
      const ref=btn.dataset.compare;
      if(comparing.has(ref)) comparing.delete(ref);
      else if(comparing.size>=3)return toast("الحد الأقصى للمقارنة ثلاث منافسات");
      else comparing.add(ref);
      btn.setAttribute("aria-pressed",String(comparing.has(ref)));
      btn.textContent=comparing.has(ref)?"محددة ✓":"+ مقارنة";
      updateCompare();
    }
  };
  function updateCompare(){
    const n=[...comparing].filter(k=>allItems.has(k)).length;
    compareBtn.textContent=n?"مقارنة ("+n+")":"مقارنة";
  }
  function toggleTools(open) {
    tools.classList.toggle("expanded", open);
    toggle.setAttribute("aria-expanded", String(open));
  }
  toggleTools(!!prefs.expanded || filtersActive());
  toggle.addEventListener("click", () => {
    prefs.expanded = toggle.getAttribute("aria-expanded") !== "true";
    toggleTools(prefs.expanded);
  });
  const scopes = [...$view.querySelectorAll("[data-scope]")];
  prefs.scope ||= "all";
  for (const button of scopes) button.onclick = () => {
    prefs.scope = button.dataset.scope;
    renderResults();
  };
  function renderResults() {
    for (const b of scopes) b.setAttribute("aria-pressed", String(b.dataset.scope === prefs.scope));
    const now = Date.now();
    const today = todayRiyadh();
    const inScope = t => {
      if(prefs.scope==="saved")return saved.set.has(t.ref);
      if(prefs.scope==="unread")return !visited.set.has(t.ref);
      if(prefs.scope==="top")return t.priority?.eligible&&t.priority.score>=90;
      if (prefs.scope === "new") return t.first_seen_at?.slice(0,10) === today;
      const remaining = Date.parse(t.deadline) - now;
      return prefs.scope !== "week" || (remaining > 0 && remaining <= 7 * 86400000);
    };
    const query = searchKey(prefs.query);
    const filtered = byCat(r.items).filter(t=>matchExtra(t,prefs.opts)).filter(inScope).filter(t => !query || [t.name, t.agency, t.ref].some(value => searchKey(value).includes(query)));
    filtered.sort(sortTenders[prefs.scope==="top" ? "priority" : prefs.sort]);
    displayed=filtered;updateCompare();
    const extraCount=Object.values(prefs.opts).filter(Boolean).length;
    const narrowed = !!extraCount || prefs.scope !== "all" || !!query || filtersActive();
    count.textContent = `${filtered.length} منافسة${narrowed ? " تطابق الاختيارات" : ""}${r.count > r.items.length ? ` · البحث ضمن ${r.items.length} من ${r.count}` : ""}`;
    reset.hidden = !narrowed;
    const activeFilters = extraCount + Number(state.act !== ALL) + Number(state.place !== ALL);
    toggle.textContent = activeFilters ? `الفرز والفلاتر (${activeFilters})` : "الفرز والفلاتر";
    results.innerHTML = list(filtered.slice(0,30), narrowed && r.items.length ? "لا توجد منافسات تطابق البحث والفلاتر." : empty);
    let shown=30;
    const more=document.createElement("button");
    more.className="btn outline load-more";
    function next(){
      more.remove();
      if(shown>=filtered.length)return;
      more.textContent="عرض المزيد · تبقى "+(filtered.length-shown);
      results.append(more);
    }
    more.onclick=()=>{results.querySelector(".cards-grid").insertAdjacentHTML("beforeend",filtered.slice(shown,shown+30).map(summaryCard).join(""));shown+=30;next()};
    next();
  }
  function renderFilters() { filters.innerHTML = catBar(r.items); }
  input.addEventListener("input", () => { prefs.query = input.value; renderResults(); });
  sort.addEventListener("change", () => { prefs.sort = sort.value; renderResults(); });
  filters.addEventListener("change", (e) => {
    if (!setFilter(e.target)) return;
    renderFilters();
    document.getElementById(e.target.id).focus();
    renderResults();
  });
  reset.addEventListener("click", () => {
    resetFilters();
    prefs.scope = "all";
    prefs.opts={};extraInputs.forEach(el=>el.value="");
    prefs.query = input.value = "";
    renderFilters();
    renderResults();
    input.focus();
  });
  renderFilters();
  renderResults();
}

// دعوة لربط الجوال بـ GitHub
function linkPrompt(why) {
  return `<div class="card link-prompt"><h2>ربط الجوال بـ GitHub</h2>
    <p>${esc(why)} يلزم ربط هذا الجوال مرة واحدة بمفتاح GitHub.</p>
    <a class="btn" href="/settings" data-link>الربط من «الإعدادات»</a></div>`;
}

// تقييم الفرصة من الجوال: القرار + السبب، يُحفظ في GitHub ويتعلم منه الراصد في الجولة التالية
const REASONS_POS = ["activity_fit", "location_fit", "agency_fit", "scope_fit", "experience", "other"];
const REASONS_NEG = ["activity_unfit", "location_unfit", "agency_unfit", "classification_missing", "scope_unfit", "size_unfit", "time_unfit", "other"];

function phoneRateBox(t) {
  if (!GH.linked()) return linkPrompt("لتقييم الفرص من الجوال (ويتعلم الراصد منها) ولتحديد «سأتقدم لها»");
  const fb = state.feedback?.[String(t.ref)];
  const decisions = t.decisions_catalog || { fits: "تناسبني", not_fit: "لا تناسبني", applying: "سأتقدم لها" };
  return `<div class="card follow-box" id="phoneRate">
    <h2>قرارك</h2>
    <div class="decisions" role="group" aria-label="القرار">
      ${Object.entries(decisions).map(([k, v]) => `<button type="button" data-d="${k}" aria-pressed="${fb?.d === k}">${esc(v)}</button>`).join("")}
    </div>
    <label for="phoneReason">السبب — هو ما يتعلمه الراصد (مستحسن)</label>
    <select id="phoneReason"></select>
    <div class="row" style="margin-top:12px">
      <button class="btn" type="button" id="phoneSave" disabled>تأكيد القرار</button>
      <button class="btn danger" type="button" id="phoneClear" style="flex:.6" ${fb ? "" : "hidden"}>إلغاء القرار</button>
    </div>
    <p class="muted" id="phoneSaved">${fb ? `محفوظ: ${esc(decisions[fb.d] || fb.d)}${fb.r && t.reasons_catalog?.[fb.r] ? " — " + esc(t.reasons_catalog[fb.r]) : ""}` : "لم يُسجَّل قرار بعد."}
      يُطبَّق على الترتيب والترشيح من الجولة القادمة. «سأتقدم لها» تُرسل لك تنبيهات التغيير والتذكير قبل الإغلاق.</p>
  </div>`;
}

async function wirePhoneRate(t) {
  const box = document.getElementById("phoneRate");
  if (!box) return;
  if (!state.feedback) {                                  // قراءة التقييمات إن لم تُقرأ بعد
    try { await GH.feedback(); } catch (e) { toast("تعذر قراءة تقييماتك: " + e.message, 7000); }
    if (!box.isConnected) return;                         // غادر المستخدم البطاقة
    box.outerHTML = phoneRateBox(t);
    if (!state.feedback) return;
    return wirePhoneRate(t);
  }
  const fb = state.feedback[String(t.ref)];
  const reasons = t.reasons_catalog || {};
  let chosen = fb?.d || null;
  const sel = document.getElementById("phoneReason");
  const save = document.getElementById("phoneSave");
  const fill = () => {
    const keys = chosen === "not_fit" ? REASONS_NEG : REASONS_POS;
    sel.innerHTML = `<option value="">— بدون سبب —</option>` + keys.filter(k => reasons[k])
      .map(k => `<option value="${k}" ${fb?.r === k && fb?.d === chosen ? "selected" : ""}>${esc(reasons[k])}</option>`).join("");
  };
  const dirty = () => { save.disabled = !chosen || (fb?.d === chosen && (fb?.r || "") === sel.value); };
  fill(); dirty();
  box.querySelectorAll(".decisions button").forEach(b => b.addEventListener("click", () => {
    chosen = b.dataset.d;
    box.querySelectorAll(".decisions button").forEach(x => x.setAttribute("aria-pressed", String(x === b)));
    fill(); dirty();
  }));
  sel.addEventListener("change", dirty);
  const run = async (decision, reason, msg) => {
    box.querySelectorAll("button, select").forEach(el => { el.disabled = true; });
    try {
      await GH.setDecision(t.ref, decision, reason);
      if (box.isConnected) { box.outerHTML = phoneRateBox(t); wirePhoneRate(t); }
      toast(msg, 6000);
    } catch (e) {
      box.querySelectorAll("button, select").forEach(el => { el.disabled = false; });
      toast("تعذر الحفظ: " + e.message, 8000);
    }
  };
  save.addEventListener("click", () => run(chosen, sel.value || null,
    chosen === "applying" ? "حُفظ: «سأتقدم لها» — تصلك التنبيهات والتذكير من الجولة القادمة"
                          : "حُفظ قرارك — يتعلم منه الراصد في الجولة القادمة"));
  document.getElementById("phoneClear").addEventListener("click", () => {
    if (confirm("إلغاء القرار المحفوظ لهذه المنافسة؟")) run(null, null, "أُلغي القرار");
  });
}

async function viewTender(ref) {
  setTab(null);
  const t = await forScreen(api("GET", "/api/tenders/" + encodeURIComponent(ref)));
  visited.toggle(t.ref,true);
  if (STATIC_MODE) {
    $view.innerHTML = `${detailCard(t)}${phoneRateBox(t)}
      <div class="card tender-reasons"><h2>لماذا هذه الدرجة؟</h2><div class="kv">${(t.fit_reasons || []).map(esc).join("<br>") || "—"}</div></div>`;
    const rl = document.getElementById("rateLink");          // «تقييم الفرصة» ينزل إلى بطاقة القرار
    rl?.addEventListener("click", (e) => { e.preventDefault(); document.getElementById("phoneRate")?.scrollIntoView({ block: "start" }); });
    wirePhoneRate(t);
    return;
  }
  let fb = t.feedback;
  const reasons = t.reasons_catalog;
  const pos = ["activity_fit", "location_fit", "agency_fit", "scope_fit", "experience", "other"];
  const neg = ["activity_unfit", "location_unfit", "agency_unfit", "classification_missing", "scope_unfit", "size_unfit", "time_unfit", "other"];
  const opts = (keys, sel) => `<option value="">— بدون سبب —</option>` + keys.map(k => `<option value="${k}" ${sel === k ? "selected" : ""}>${esc(reasons[k])}</option>`).join("");
  $view.innerHTML = `
    ${detailCard(t)}
    <div class="card tender-reasons">
      <h2>أسباب الملاءمة</h2>
      <div class="kv">${t.fit_reasons.map(esc).join("<br>") || "—"}</div>
      ${t.changes.length ? `<h2>سجل التغييرات</h2>` + t.changes.map(c => `<div class="kv">${c.field === "deadline" ? "موعد الإغلاق" : "التصنيف"}: ${esc(c.old)} ← ${esc(c.new)} <span class="muted">(رُصد ${esc(c.detected_label)})</span></div>`).join("") : ""}
    </div>
    <div class="card" id="rate" tabindex="-1" style="scroll-margin-top: 90px">
      <h2 style="margin-top:4px">قرارك</h2>
      <div class="decisions" role="group" aria-label="القرار">
        ${Object.entries(t.decisions_catalog).map(([k, v]) => `<button type="button" data-d="${k}" aria-pressed="${fb?.decision === k}">${esc(v)}</button>`).join("")}
      </div>
      <label for="reason">السبب (اختياري)</label>
      <select id="reason"></select>
      <label for="note">ملاحظة (اختياري)</label>
      <textarea id="note" maxlength="500">${esc(fb ? fb.note || "" : "")}</textarea>
      <div class="row" style="margin-top:12px">
        <button class="btn" id="confirm" disabled>تأكيد القرار</button>
        <button class="btn danger" id="clear" style="flex:.6" ${fb ? "" : "hidden"}>إلغاء القرار</button>
      </div>
      <div class="saved" id="saved">${fb ? `محفوظ: ${esc(t.decisions_catalog[fb.decision])} — ${esc(fb.updated_label)}` : "لم يُسجَّل قرار بعد. فتح البطاقة لا يسجل تقييمًا."}</div>
    </div>`;
  const cardDecision = $view.querySelector("[data-card-decision]");
  const rate = document.getElementById("rate");
  document.getElementById("rateLink").addEventListener("click", (e) => {
    e.preventDefault();
    rate.focus({ preventScroll: true });
    rate.scrollIntoView({ block: "start" });
  });
  let chosen = fb ? fb.decision : null;
  const sel = document.getElementById("reason");
  const fill = () => { sel.innerHTML = opts(chosen === "not_fit" ? neg : pos, fb && fb.decision === chosen ? fb.reason : ""); };
  fill();
  const btn = document.getElementById("confirm");
  const dirty = () => setSaving(false);
  document.querySelectorAll(".decisions button").forEach(b => b.addEventListener("click", () => {
    chosen = b.dataset.d;
    document.querySelectorAll(".decisions button").forEach(x => x.setAttribute("aria-pressed", String(x === b)));
    fill(); dirty();
  }));
  sel.addEventListener("change", dirty);
  const note = document.getElementById("note");
  note.addEventListener("input", dirty);
  const clr = document.getElementById("clear");
  const controls = [...rate.querySelectorAll("button, select, textarea")];
  function setSaving(saving) {
    controls.forEach(el => { el.disabled = saving; });
    if (!saving) btn.disabled = !chosen || (fb?.decision === chosen
      && (fb.reason || "") === sel.value && (fb.note || "") === note.value.trim());
  }
  btn.addEventListener("click", async () => {
    setSaving(true);
    try {
      const r = await api("POST", `/api/tenders/${encodeURIComponent(ref)}/feedback`,
        { decision: chosen, reason: sel.value || null, note: note.value.trim() || null });
      fb = { decision: r.decision, reason: sel.value || null, note: note.value.trim() || null };
      cardDecision.querySelector(".tag").textContent = t.decisions_catalog[r.decision];
      cardDecision.hidden = false;
      clr.hidden = false;
      rate.querySelector("#saved").textContent = `تم الحفظ على الخادم: ${t.decisions_catalog[r.decision]} — ${r.saved_label}`;
      toast("تم حفظ قرارك وسيُستعمل في الجولات التالية");
    } catch (e) {
      if (e instanceof AuthError) return renderLogin();
      toast("تعذر الحفظ: " + e.message);
    } finally {
      setSaving(false);
    }
  });
  clr.addEventListener("click", async () => {
    if (!confirm("إلغاء القرار المحفوظ لهذه المنافسة؟")) return;
    setSaving(true);
    try {
      await api("DELETE", `/api/tenders/${encodeURIComponent(ref)}/feedback`);
      fb = null;
      chosen = null;
      note.value = "";
      fill();
      rate.querySelectorAll(".decisions button").forEach(b => b.setAttribute("aria-pressed", "false"));
      cardDecision.hidden = true;
      clr.hidden = true;
      rate.querySelector("#saved").textContent = "لم يُسجَّل قرار بعد.";
      toast("أُلغي القرار");
    } catch (e) {
      if (e instanceof AuthError) return renderLogin();
      toast("تعذر إلغاء القرار: " + e.message);
    } finally {
      setSaving(false);
    }
  });
}

/* ------------------------------------------------------------ الإعدادات */
function deviceHelp() {
  const ua = navigator.userAgent;
  const ios = /iPhone|iPad|iPod/.test(ua) || (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
  const standalone = window.matchMedia("(display-mode: standalone)").matches || navigator.standalone === true;
  if (ios && !standalone) return `<div class="banner warn">على iPhone/iPad لا تعمل الإشعارات من Safari مباشرة:</div>
    <ol class="steps"><li>افتح هذا الرابط في <b>Safari</b>.</li><li>زر المشاركة ⬆︎ ثم <b>«إضافة إلى الشاشة الرئيسية»</b>.</li>
    <li>افتح «راصد اعتماد» من أيقونته على الشاشة الرئيسية وسجّل الدخول.</li><li>عد إلى الإعدادات واضغط «تفعيل إشعارات الجوال» ثم «سماح».</li></ol>
    <p class="muted">يتطلب iOS 16.4 أو أحدث.</p>`;
  if (ios) return `<p class="muted">التطبيق مثبت على الشاشة الرئيسية — يمكنك التفعيل الآن (iOS 16.4+).</p>`;
  if (/Android/.test(ua)) return `<ol class="steps"><li>في Chrome: القائمة ⋮ ثم <b>«تثبيت التطبيق»</b> أو «إضافة إلى الشاشة الرئيسية».</li>
    <li>اضغط «تفعيل إشعارات الجوال» ثم «سماح».</li><li>إن لم تصل: الإعدادات ← التطبيقات ← Chrome ← الإشعارات، وأوقف «توفير البطارية» لـ Chrome.</li></ol>`;
  return `<p class="muted">على الحاسوب: اضغط «تفعيل إشعارات الجوال» ثم «سماح» في المتصفح.</p>`;
}

function b64ToBytes(b64) {
  const pad = "=".repeat((4 - (b64.length % 4)) % 4);
  const raw = atob((b64 + pad).replace(/-/g, "+").replace(/_/g, "/"));
  return Uint8Array.from([...raw].map(c => c.charCodeAt(0)));
}

async function enablePush() {
  if (!("serviceWorker" in navigator) || !("PushManager" in window)) throw new Error("هذا المتصفح لا يدعم Web Push (على iOS ثبّت التطبيق أولًا)");
  if (!state.me.vapid_public) throw new Error("مفاتيح VAPID غير مولدة على الخادم");
  const perm = await Notification.requestPermission();
  if (perm !== "granted") throw new Error("لم يُمنح إذن الإشعارات");
  const reg = await navigator.serviceWorker.ready;
  let sub = await reg.pushManager.getSubscription();
  if (!sub) sub = await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: b64ToBytes(state.me.vapid_public) });
  const j = sub.toJSON();
  await api("POST", "/api/push/subscribe", { endpoint: j.endpoint, keys: j.keys, ua: navigator.userAgent });
}

const DAYS = ["الاثنين", "الثلاثاء", "الأربعاء", "الخميس", "الجمعة", "السبت", "الأحد"];

// الإعدادات في الوضع الثابت: لا تُعدَّل من الصفحة (المستودع عام)، بل من أسرار GitHub
async function viewStaticInfo() {
  setTab("settings");
  const gen = STATIC_MODE.generated_at;
  $view.innerHTML = `<header class="page-heading"><h1>عن هذه الصفحة</h1></header>
    <div class="card"><p>يعمل الراصد تلقائيًا على خوادم GitHub في 10:00 و12:00 و14:00 و16:00 و18:00 بتوقيت مكة،
      وتُحدَّث هذه الصفحة بعد كل جولة. لا يلزم أن يكون جهازك مفتوحًا.</p>
      <p>آخر تحديث للصفحة: <b>${esc(gen ? new Date(gen).toLocaleString("ar-SA-u-nu-latn", { timeZone: "Asia/Riyadh" }) : "—")}</b></p>
      <p>ملخص اليوم والتنبيهات والتذكيرات عبر <b>ntfy</b> على جوالك فقط. البريد متوقف.</p>
      <p class="muted">بعد ربط الجوال أدناه: «رصد الآن» و«سأتقدم لها» من التطبيق مباشرة. التقييم التفصيلي وتعديل الإعدادات من الراصد على جهازك.</p>
      ${STATIC_MODE.actions_url ? `<a class="btn ghost" href="${esc(STATIC_MODE.actions_url)}" target="_blank" rel="noopener">سجل التشغيل على GitHub</a>` : ""}
    </div>
    <div class="card gh-link">
      <h2>ربط هذا الجوال بـ GitHub</h2>
      <p class="banner ${GH.linked() ? "ok" : "info"}" id="ghState">${GH.linked()
        ? "مرتبط: «رصد الآن» و«سأتقدم لها» يعملان من هذا الجوال."
        : "غير مرتبط: اربطه ليعمل «رصد الآن» من التطبيق مباشرة، ولتحدد «سأتقدم لها» من الجوال."}</p>
      <ol>
        <li>افتح <a href="https://github.com/settings/personal-access-tokens/new" target="_blank" rel="noopener">صفحة إنشاء مفتاح في GitHub</a> (سجّل الدخول إن طُلب).</li>
        <li><b>Token name:</b> rased-phone — <b>Expiration:</b> أطول مدة متاحة.</li>
        <li><b>Repository access:</b> Only select repositories ← <b>${esc(STATIC_MODE.repo || "")}</b></li>
        <li><b>Permissions ← Repository permissions:</b> ‏<b>Actions</b> = Read and write، و<b>Variables</b> = Read and write. لا شيء غيرهما.</li>
        <li>اضغط <b>Generate token</b> وانسخ المفتاح (يبدأ بـ github_pat_) والصقه هنا.</li>
      </ol>
      <label for="ghToken">مفتاح GitHub</label>
      <input id="ghToken" type="password" autocomplete="off" spellcheck="false" placeholder="github_pat_…" value="">
      <div class="row" style="margin-top:12px">
        <button class="btn" type="button" id="ghSave">حفظ واختبار</button>
        ${GH.token() ? `<button class="btn danger" type="button" id="ghRemove" style="flex:.6">إزالة الربط</button>` : ""}
      </div>
      <p class="muted">يُحفظ المفتاح على هذا الجوال فقط ولا يُرسل إلا إلى GitHub. صلاحيته محصورة بمستودع الراصد: تشغيل الجولات وقائمة «سأتقدم لها».</p>
    </div>`;
  const status = document.getElementById("ghState");
  document.getElementById("ghSave").addEventListener("click", async (e) => {
    const v = document.getElementById("ghToken").value.trim();
    if (!v) return toast("الصق المفتاح أولًا");
    const old = GH.token();
    GH.setToken(v);
    e.target.disabled = true;
    try {
      state.followed = await GH.followed();          // يختبر صلاحية Variables
      await GH.latestRun();                           // ويختبر صلاحية Actions
      document.body.classList.add("gh-linked");
      status.className = "banner ok";
      status.textContent = `مرتبط ✔ — في قائمة «سأتقدم لها» ${state.followed.size} منافسة.`;
      document.getElementById("ghToken").value = "";
      toast("تم ربط الجوال بـ GitHub", 5000);
    } catch (err) {
      GH.setToken(old);
      status.className = "banner bad";
      status.textContent = "تعذر الربط: " + err.message;
    } finally { e.target.disabled = false; }
  });
  document.getElementById("ghRemove")?.addEventListener("click", () => {
    if (!confirm("إزالة ربط هذا الجوال بـ GitHub؟")) return;
    GH.setToken(""); state.followed = null;
    document.body.classList.remove("gh-linked");
    route();
  });
}

async function viewSettings() {
  setTab("settings");
  const r = await forScreen(api("GET", "/api/settings"));
  const s = r.settings;
  const lines = (a) => esc((a || []).join("\n"));
  $view.innerHTML = `
  <header class="page-heading"><h1>الإعدادات</h1></header>
  <div class="settings-links" aria-label="أقسام الإعدادات">
    <a href="#emailSettings">البريد</a><a href="#channelSettings">الإشعارات</a>
    <a href="#scheduleSettings">الجدولة</a><a href="#fitSettings">الملاءمة</a>
  </div>
  <form id="sf" class="settings-form">
  <fieldset id="emailSettings"><legend>البريد الإلكتروني (القناة الأساسية)</legend>
    <label for="email_to">عنوان المستلم</label>
    <input id="email_to" type="email" value="${esc(s.email_to)}" placeholder="name@example.com" class="ltr">
    <label for="email_transport">وسيلة الإرسال</label>
    <select id="email_transport">
      <option value="gmail_api" ${s.email_transport === "gmail_api" ? "selected" : ""}>Gmail ${r.transport_ready.gmail_api ? "✔" : "⏳"}</option>
      <option value="smtp" ${s.email_transport === "smtp" ? "selected" : ""}>SMTP ${r.transport_ready.smtp ? "✔" : "⏳"}</option>
    </select>
    <p class="muted">Gmail بصلاحية الإرسال فقط: ${r.transport_ready.gmail_api ? "مفوّض ✔" : "ينتظر التفويض (انظر دليل التسليم)"} · SMTP: ${r.transport_ready.smtp ? "مُعد ✔" : "غير مُعد"}</p>
    ${r.gmail_sender && r.gmail_sender !== "—" ? `<p class="muted">المرسل: ${esc(r.gmail_sender)}</p>` : ""}
    <div class="channel-actions"><span class="tag" id="emailReady"></span>
      <button class="btn outline" type="button" id="testReport">إرسال تقرير تجريبي</button></div>
  </fieldset>

  <fieldset id="channelSettings"><legend>قنوات الإشعار</legend>
    <label class="check"><input type="radio" name="mode" value="email" ${s.channel_mode === "email" ? "checked" : ""}> البريد فقط</label>
    <label class="check"><input type="radio" name="mode" value="email_push" ${s.channel_mode === "email_push" ? "checked" : ""}> البريد مع إشعارات الجوال (Web Push)</label>
    <div id="pushBox">
      ${deviceHelp()}
      <p><span class="tag ${r.vapid_ready && r.push_devices ? "" : "pending"}">${!r.vapid_ready ? "الإشعارات غير مهيأة" : r.push_devices ? "الأجهزة المشتركة: " + r.push_devices : "لا يوجد جهاز مشترك"}</span></p>
      <div class="row"><button class="btn" type="button" id="enablePush">تفعيل إشعارات الجوال</button>
      <button class="btn outline" type="button" id="testPush">اختبار الإشعارات</button></div>
    </div>
    <label class="check"><input type="checkbox" id="ntfy_enabled" ${s.ntfy_enabled ? "checked" : ""}> بديل خفيف: ntfy (اختياري، دون Web Push)</label>
    <div class="row"><input id="ntfy_topic" type="text" class="ltr" placeholder="اسم موضوع سري مثل rased-8f3k2q" value="${esc(s.ntfy_topic)}">
      <button class="btn ghost" type="button" id="testNtfy" style="flex:.5">اختبار</button></div>
    <p class="muted"><span class="tag" id="ntfyReady"></span></p>
    <p class="muted">ثبّت تطبيق ntfy واشترك بالموضوع نفسه. اختر اسمًا يصعب تخمينه.</p>
    <label class="check"><input type="checkbox" id="telegram_enabled" ${s.telegram_enabled ? "checked" : ""}> Telegram (اختياري بالكامل — يتطلب telegram.json على الخادم)</label>
  </fieldset>

  <fieldset id="scheduleSettings"><legend>مواعيد الفحص (توقيت مكة المكرمة)</legend>
    <div class="times" id="times">${s.schedule_times.map(t => `<input type="text" inputmode="numeric" aria-label="موعد الفحص" value="${esc(t)}" pattern="[0-2][0-9]:[0-5][0-9]">`).join("")}
      <button class="btn ghost" type="button" id="addTime" style="width:auto">＋</button></div>
    <p class="muted">آخر موعد هو الجولة الختامية ويُرسل بعدها التقرير اليومي. امسح خانة لحذف موعدها.</p>
    <div class="times">${DAYS.map((d, i) => `<label class="check" style="margin:2px 8px 2px 0"><input type="checkbox" data-day="${i}" ${s.schedule_days.includes(i) ? "checked" : ""}>${d}</label>`).join("")}</div>
  </fieldset>

  <fieldset id="alertSettings"><legend>قواعد التنبيه بعد الجولات</legend>
    <label class="check"><input type="checkbox" id="alerts_enabled" ${s.alerts_enabled ? "checked" : ""}> تنبيه مختصر عند فرصة جديدة عالية الملاءمة</label>
    <label for="alert_min_score">حد «عالية الملاءمة» (0–100)</label><input id="alert_min_score" type="number" min="0" max="100" value="${s.alert_min_score}">
    <label class="check"><input type="checkbox" id="alert_on_followed_changes" ${s.alert_on_followed_changes ? "checked" : ""}> تنبيه عند تغير شرط التصنيف أو موعد إغلاق منافسة أتابعها</label>
    <label class="check"><input type="checkbox" id="alert_after_final_round" ${s.alert_after_final_round ? "checked" : ""}> التنبيه أيضًا بعد الجولة الختامية (يتبعها التقرير عادة)</label>
    <label class="check"><input type="checkbox" id="alert_email_when_no_push" ${s.alert_email_when_no_push ? "checked" : ""}> في وضع «البريد فقط» أرسل التنبيه المختصر بالبريد</label>
  </fieldset>

  <fieldset id="fitSettings"><legend>الملاءمة وتصنيف المقاولين</legend>
    <label for="my_classifications">مجالات التصنيف التي تحملها (سطر لكل مجال)</label>
    <textarea id="my_classifications" placeholder="قطاع التشييد والبناء">${lines(s.my_classifications)}</textarea>
    <p class="muted">المنافسة التي تشترط تصنيفًا غير مدرج هنا لا تُرشَّح أبدًا، مهما كانت درجتها.</p>
    <label for="candidate_min_score">حد الترشيح (0–100)</label><input id="candidate_min_score" type="number" min="0" max="100" value="${s.candidate_min_score}">
    <label for="preferred_activities">الأنشطة المفضلة</label><textarea id="preferred_activities">${lines(s.preferred_activities)}</textarea>
    <label for="preferred_cities">المدن المفضلة</label><textarea id="preferred_cities">${lines(s.preferred_cities)}</textarea>
    <label for="preferred_keywords">كلمات مفتاحية</label><textarea id="preferred_keywords">${lines(s.preferred_keywords)}</textarea>
    <label for="excluded_keywords">كلمات مستبعدة</label><textarea id="excluded_keywords">${lines(s.excluded_keywords)}</textarea>
  </fieldset>
  <div class="settings-save">
    <span id="settingsState" role="status">الإعدادات محفوظة</span>
    <button class="btn" type="submit" id="saveSettings" disabled>حفظ الإعدادات</button>
  </div>
  </form>
  <div style="margin:14px 0" class="row"><a class="btn ghost" href="/status" data-link>حالة الرصد</a>
    ${state.me && state.me.auth === false ? "" : `<button class="btn ghost" id="logout">تسجيل الخروج</button>`}</div>`;

  $view.querySelectorAll(".settings-links a").forEach(link => link.addEventListener("click", e => {
    e.preventDefault();
    const section = document.getElementById(link.hash.slice(1));
    section.tabIndex = -1;
    section.focus({ preventScroll: true });
    section.scrollIntoView({ block: "start" });
  }));
  const form = document.getElementById("sf");
  const saveButton = document.getElementById("saveSettings");
  const saveState = document.getElementById("settingsState");
  const pushBox = document.getElementById("pushBox");
  const email = document.getElementById("email_to");
  const transport = document.getElementById("email_transport");
  const topic = document.getElementById("ntfy_topic");
  const ntfyEnabled = document.getElementById("ntfy_enabled");
  const fields = () => [...form.querySelectorAll("input, textarea, select")]
    .map(el => el.type === "radio" || el.type === "checkbox" ? el.checked : el.value);
  let savedFields = JSON.stringify(fields());
  let saving = false;
  function syncSettingsState() {
    const dirty = savedFields !== JSON.stringify(fields());
    saveButton.disabled = saving || !dirty;
    saveState.textContent = saving ? "جارٍ الحفظ…" : dirty ? "توجد تغييرات غير محفوظة" : "الإعدادات محفوظة";
    const mailReady = r.transport_ready[transport.value] && email.value.trim() && email.validity.valid;
    const ntfyReady = ntfyEnabled.checked && !!topic.value.trim();
    const emailBadge = document.getElementById("emailReady");
    emailBadge.textContent = mailReady ? "جاهز للاختبار" : "الإرسال غير مهيأ";
    emailBadge.classList.toggle("pending", !mailReady);
    document.getElementById("testReport").disabled = !mailReady;
    const ntfyBadge = document.getElementById("ntfyReady");
    ntfyBadge.textContent = ntfyReady ? "جاهز للاختبار" : "غير مهيأ";
    ntfyBadge.classList.toggle("pending", !ntfyReady);
    document.getElementById("testNtfy").disabled = !ntfyReady;
  }
  form.addEventListener("input", syncSettingsState);
  form.addEventListener("change", syncSettingsState);
  syncSettingsState();
  const syncMode = () => { pushBox.style.display = document.querySelector("input[name=mode]:checked").value === "email_push" ? "" : "none"; };
  document.querySelectorAll("input[name=mode]").forEach(x => x.addEventListener("change", syncMode)); syncMode();
  document.getElementById("addTime").addEventListener("click", (e) => {
    const i = document.createElement("input"); i.type = "text"; i.value = "20:00"; i.inputMode = "numeric";
    i.setAttribute("aria-label", "موعد إضافي");
    e.target.before(i);
    syncSettingsState();
    i.focus();
  });
  const run = (id, fn) => document.getElementById(id)?.addEventListener("click", async (e) => {
    e.target.disabled = true;
    try { await fn(); } catch (err) { if (err instanceof AuthError) return renderLogin(); toast(err.message, 6000); }
    e.target.disabled = false;
    if (form.isConnected) syncSettingsState();
  });
  run("enablePush", async () => { await enablePush(); toast("تم تفعيل الإشعارات على هذا الجهاز"); });
  run("testPush", async () => { await save(true); const j = await api("POST", "/api/push/test"); toast(`أُرسل إلى ${j.sent} جهاز — اضغطه ليفتح البطاقة ${j.ref || ""}`, 6000); });
  run("testNtfy", async () => { await save(true); const j = await api("POST", "/api/ntfy/test"); toast("أُرسل إلى ntfy — يفتح: " + j.opens, 6000); });
  run("testReport", async () => { await save(true); const j = await api("POST", "/api/report/test"); toast("أُرسل التقرير التجريبي إلى " + j.to, 6000); });
  run("logout", async () => { await api("POST", "/api/logout"); state.me = null; renderLogin(); });

  async function save(silent) {
    const L = (id) => document.getElementById(id).value.split("\n").map(x => x.trim()).filter(Boolean);
    const patch = {
      email_to: document.getElementById("email_to").value.trim(),
      email_transport: document.getElementById("email_transport").value,
      channel_mode: document.querySelector("input[name=mode]:checked").value,
      ntfy_enabled: document.getElementById("ntfy_enabled").checked,
      ntfy_topic: document.getElementById("ntfy_topic").value.trim(),
      telegram_enabled: document.getElementById("telegram_enabled").checked,
      schedule_times: [...document.querySelectorAll("#times input")].map(i => i.value.trim()).filter(Boolean),
      schedule_days: [...document.querySelectorAll("[data-day]")].filter(i => i.checked).map(i => +i.dataset.day),
      alerts_enabled: document.getElementById("alerts_enabled").checked,
      alert_min_score: +document.getElementById("alert_min_score").value,
      alert_on_followed_changes: document.getElementById("alert_on_followed_changes").checked,
      alert_after_final_round: document.getElementById("alert_after_final_round").checked,
      alert_email_when_no_push: document.getElementById("alert_email_when_no_push").checked,
      my_classifications: L("my_classifications"), candidate_min_score: +document.getElementById("candidate_min_score").value,
      preferred_activities: L("preferred_activities"), preferred_cities: L("preferred_cities"),
      preferred_keywords: L("preferred_keywords"), excluded_keywords: L("excluded_keywords"),
    };
    if (saving) throw new Error("جارٍ حفظ الإعدادات");
    const snapshot = JSON.stringify(fields());
    if (silent && snapshot !== savedFields) throw new Error("احفظ تغييرات الإعدادات قبل الاختبار");
    if (silent) return;
    saving = true;
    syncSettingsState();
    try {
      await api("PUT", "/api/settings", patch);
      savedFields = snapshot;
      toast("حُفظت الإعدادات وتسري من الدورة التالية");
    } finally {
      saving = false;
      if (form.isConnected) syncSettingsState();
    }
  }
  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    try { await save(false); } catch (err) { if (err instanceof AuthError) return renderLogin(); toast(err.message, 6000); }
  });
}

async function viewStatus() {
  setTab("status");
  const r = await forScreen(api("GET", "/api/status"));
  $view.innerHTML = `
    <header class="page-heading"><h1>حالة الرصد</h1></header>
    <div class="banner ${r.last_success ? "ok" : "warn"}">آخر رصد ناجح: ${esc(r.last_success_label)}</div>
    <p class="muted">نبض العامل: ${esc(r.worker_heartbeat || "—")}</p>
    <button class="btn outline" id="runNow">${r.manual_requested ? "جولة فورية مطلوبة…" : "تنفيذ جولة الآن"}</button>
    <h2>آخر الجولات</h2>
    <div class="card" style="overflow-x:auto"><table><tr><th>الموعد</th><th>الحالة</th><th>جديدة</th><th>ملاحظة</th></tr>
    ${r.runs.map(x => `<tr><td>${esc(x.slot_date)} ${esc(x.slot_time || "يدوية")}${x.attempt > 1 ? " (محاولة " + x.attempt + ")" : ""}</td>
      <td><span class="tag ${x.status === "failed" ? "failed" : ""}">${({ ok: "ناجحة", partial: "جزئية", failed: "متعذرة", running: "جارية" })[x.status] || "غير معروفة"}</span></td>
      <td>${x.new_count ?? ""}</td><td class="muted">${esc((x.error || "").slice(0, 120))}</td></tr>`).join("")}</table></div>
    <h2>آخر التقارير</h2>
    <div class="card" style="overflow-x:auto"><table><tr><th>التاريخ</th><th>التغطية</th><th>جديدة/مرشحة</th><th>الإرسال</th></tr>
    ${r.reports.map(x => `<tr><td>${esc(x.report_date)}${x.kind === "test" ? " (تجريبي)" : ""}</td><td>${{ full: "كاملة", partial: "جزئية", failed: "تعذر الرصد" }[x.coverage] || x.coverage}</td>
      <td>${x.new_count}/${x.cand_count}</td><td class="muted">${x.channels?.includes("ntfy") || x.channels?.includes("push") ? "✔ إشعار الجوال" : x.sent_at ? "✔ " + esc(x.channels) : "✘ " + esc((x.error || "").slice(0, 100))}</td></tr>`).join("")}</table></div>`;
  document.getElementById("runNow").addEventListener("click", (e) => { e.target.disabled = true; startScan(); });
}

/* ------------------------------------------------------------ التوجيه */
const moreMenu=document.getElementById("moreMenu");
const moreButton=document.getElementById("moreTabs");
for(const a of document.querySelectorAll("#tabs .nav-desktop")){
  moreMenu.querySelector("nav").append(a.cloneNode(true));
}
moreButton.onclick=()=>moreMenu.showModal();
moreMenu.onclick=e=>{
  if(e.target.closest("a") || e.target===moreMenu) moreMenu.close();
};
function setTab(name) {
  if(moreMenu.open) moreMenu.close();
  moreButton.classList.toggle("active",Array.from(moreMenu.querySelectorAll("a")).some(a=>a.dataset.tab===name));
  document.querySelectorAll("#tabs a[data-tab], #moreMenu a[data-tab]").forEach(a => {
    const active = a.dataset.tab === name;
    a.classList.toggle("active", active);
    if (active) a.setAttribute("aria-current", "page");
    else a.removeAttribute("aria-current");
  });
}

async function route(keepScroll) {
  // GitHub Pages يضيف «/» في آخر المسارات (مجلدات): ‎/t/123/‎ = ‎/t/123‎
  const p = decodeURIComponent(location.pathname).replace(/\/+$/, "") || "/";
  const y = window.scrollY;
  const seq = ++navSeq;
  try {
    if (!state.me) await forScreen(loadMe());
    $view.dataset.screen = p.split("/")[1] || "today";
    let m;
    if (p === "/login") { history.replaceState(null, "", "/"); return route(); }
    // الصفحة الرئيسية: كل المنافسات المفتوحة المحفوظة (لا تتصفّر مع بداية يوم جديد)
    if (p === "/" || p === "/all") await viewList("all", "المنافسات المفتوحة", "لا توجد منافسات مفتوحة محفوظة بعد — اضغط «رصد الآن».");
    else if (p === "/awards") {
      setTab("awards");
      window.awardBook($view, await forScreen(api("GET","/api/awards")),
        (year) => forScreen(api("GET","/api/awards-" + year)));
    }
    else if (p === "/markets") await viewMarkets();
    else if (p === "/today") await viewToday();
    else if (p === "/makkah") await viewList("makkah", "فرص منطقة مكة المكرمة", "لا توجد فرص مفتوحة في منطقة مكة حاليًا.");
    else if (p === "/candidates") await viewList("candidates", "الفرص المرشحة", "لا توجد فرص مرشحة مفتوحة.");
    else if (p === "/applying") await viewList("applying", "سأتقدم لها", "لم تحدد بعد منافسات تنوي التقدم لها.");
    else if (p === "/settings") await (STATIC_MODE ? viewStaticInfo() : viewSettings());
    else if (p === "/status") await viewStatus();
    else if ((m = p.match(/^\/t\/(.+)$/))) await viewTender(m[1]);
    else if ((m = p.match(/^\/day\/(\d{4}-\d{2}-\d{2})$/))) await viewToday(m[1]);
    else $view.innerHTML = `<div class="empty">الصفحة غير موجودة</div>`;
    tickCountdowns();
    window.scrollTo(0, keepScroll === true ? y : 0);
  } catch (e) {
    if (seq !== navSeq) return;                 // انتقل المستخدم إلى شاشة أخرى
    if (e instanceof AuthError) return renderLogin();
    $view.innerHTML = `<div class="empty">تعذر التحميل: ${esc(e.message)}</div>`;
  }
}

document.addEventListener("click", (e) => {
  const a = e.target.closest("a[data-link]");
  if (!a || e.metaKey || e.ctrlKey) return;
  e.preventDefault();
  if (a.getAttribute("href") !== location.pathname) history.pushState(null, "", a.getAttribute("href"));
  route();
});
window.addEventListener("popstate", route);
if ("serviceWorker" in navigator) {
  navigator.serviceWorker.register("/sw.js", { scope: "/" });
  // فتح بطاقة من إشعار والتطبيق مفتوح مسبقًا
  navigator.serviceWorker.addEventListener("message", (e) => {
    if (e.data && e.data.type === "navigate") { history.pushState(null, "", e.data.url); route(); }
  });
}
route();
