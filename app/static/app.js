/* PulseMatrix front end: plain JS, no build step, no third-party requests. */
"use strict";

const $ = (sel, el = document) => el.querySelector(sel);
const view = $("#view");
function applyTheme() {
  const t = localStorage.getItem("pulse-theme") || "dark";
  const light = t === "light" || (t === "auto" && matchMedia("(prefers-color-scheme: light)").matches);
  document.documentElement.dataset.theme = light ? "light" : "dark";
  document.querySelector('meta[name="theme-color"]').content = light ? "#f4f4f2" : "#050506";
  window.PulseApp?.setTheme(light ? "light" : "dark");  // the Android app colours its system bars to match
}
matchMedia("(prefers-color-scheme: light)").addEventListener("change", () => { applyTheme(); if (location.pathname !== "/settings") route(); });
/* a CSS variable of the current theme (for charts drawn on canvas) */
/* only inside the PulseMatrix Android app: the watch connection lives there */
function watchSection() {
  let st = {};
  try { st = JSON.parse(window.PulseApp.status()); } catch { /* older app */ }
  const when = (t) => t ? new Date(t).toLocaleString("en-GB", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" }) : "never";
  const devs = (st.devices || []).map((d) => `<p>${esc(d.name)} · <span class="muted">${d.connected ? "connected" : "not connected"}${d.battery >= 0 ? ` · battery ${d.battery}%` : ""}</span></p>`).join("")
    || `<p class="muted small">No watch paired yet. Tap <b>Watch &amp; pairing</b> and then the + button.</p>`;
  return `<section class="section" id="watch"><h3>Watch</h3>${devs}
    <p class="muted small">Last sent to PulseMatrix: ${when(st.lastUpload)}${st.lastError ? ` · last try failed: ${esc(st.lastError)}` : ""}</p>
    <p><button class="btn primary" id="wsync">Sync now</button> <button class="btn" id="wopen">Watch &amp; pairing</button></p></section>
    <section class="section" id="storage"><h3>Your data</h3>
    <p>${st.mode === "local" ? "Stored on this phone only." : `Stored on your PulseMatrix server <span class="muted">(${esc(st.server || "")})</span>.`}</p>
    ${st.mode === "local" ? `<p class="muted small">Nothing leaves your phone. Make a backup now and then: if you lose your phone, the backup is the only copy.</p>
    <p><button class="btn primary" id="bexp">Save backup</button> <button class="btn" id="bimp">Restore backup</button></p>` : ""}
    <p><button class="btn" id="wmode">Change where data is kept</button></p>
    <p class="muted small">Switching does not move your data: your history stays where it is.</p></section>`;
}
const cv = (name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim();
const OFFLINE_MSG = "You are offline and this page was not saved yet.";
// which data the page on screen was built from (the app tells when a saved copy of one of them was out of date)
let VIEW_API = new Set();
let FORCE_NET = false;  // while redrawing because the server said there is new data: skip saved copies
const api = async (path, opts) => {
  let r;
  if (!opts) VIEW_API.add(path);
  try { r = await fetch(path, opts || (FORCE_NET ? { headers: { "x-pulse-fresh": "1" } } : undefined)); } catch { setOnline(false); throw new Error(OFFLINE_MSG); }
  if (r.status === 503 && !opts) { setOnline(false); throw new Error(OFFLINE_MSG); }
  if (r.status === 401 && !path.startsWith("/api/auth/")) { if (AUTH_OK) { AUTH_OK = false; setTimeout(route, 0); } throw new Error("Please sign in"); }
  if (!r.ok) throw new Error(`${r.status} ${path}`);
  const saved = r.headers.get("x-pulse-offline");
  if (saved && !opts) setOnline(false, +saved);  // only /api/status says "online again" (see checkStatus)
  return r.json();
};

/* ------------------------------------------------------------ connection: server, watch and sync
   Top bar: [● Venu 3] [sync] [settings]. The dot is green while the watch is connected (Android app only).
   Without a connection to the server the chip says Offline and the pages show the last saved copy.
   New data (watch, uploads, connected services) shows up by itself: /api/status changes and the page redraws. */
const IS_APP = !!window.PulseApp;
const NET = { online: true, savedAt: 0, devices: null, syncing: null, uploading: false, sig: null, syncTimer: 0, backOnlineAt: 0 };
const stamp = (t) => new Date(t).toLocaleString("en-GB", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
const SYNC_ICON = `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M21 12a9 9 0 0 1-15.5 6.2L3 15.7"/><path d="M3 12a9 9 0 0 1 15.5-6.2L21 8.3"/><path d="M21 3v5.3h-5.3"/><path d="M3 21v-5.3h5.3"/></svg>`;

function appDevices() {
  if (!IS_APP) return null;
  try { return window.PulseApp.devices ? JSON.parse(window.PulseApp.devices()) : JSON.parse(window.PulseApp.status()).devices || []; }
  catch { return []; }
}

function topStatus() {
  const gear = $(".topbar .gear");
  if (!gear || $("#tsync")) return;
  gear.insertAdjacentHTML("beforebegin", `<button class="tchip" id="tchip" hidden><i></i><span></span></button>
    <button class="tsync" id="tsync" aria-label="Sync now" title="Sync now">${SYNC_ICON}</button>`);
  $("#tsync").addEventListener("click", syncNow);
  $("#tchip").addEventListener("click", chipInfo);
}

function renderStatus() {
  const chip = $("#tchip"), btn = $("#tsync");
  if (!chip) return;
  let cls = "", label = "";
  const devs = NET.devices || [];
  if (!NET.online) { cls = "off"; label = "Offline"; }
  else if (devs.length) {
    const d = devs.find((x) => x.connected) || devs.find((x) => x.connecting) || devs[0];
    cls = d.connected ? "on" : d.connecting ? "wait" : "idle";
    label = d.name || "Watch";
  }
  chip.hidden = !label;
  chip.className = `tchip ${cls}`;
  chip.querySelector("span").textContent = label;
  chip.title = !NET.online ? "Not connected to your PulseMatrix server" : cls === "on" ? "Watch connected" : cls === "wait" ? "Connecting to your watch…" : "Watch not connected";
  const busy = !!NET.syncing || NET.uploading || devs.some((x) => x.busy);
  btn.classList.toggle("spin", busy);
  btn.title = busy ? "Syncing…" : "Sync now";
  // the bar at the bottom: since when the data you see is
  let b = $(".offline");
  if (NET.online) { b?.remove(); return; }
  if (!b) {
    b = document.createElement("button"); b.className = "offline"; view.before(b);
    b.addEventListener("click", () => { toast("Trying again…"); checkStatus(); });
  }
  b.innerHTML = `<i></i>Not connected${NET.savedAt > 1 ? ` · data from ${esc(stamp(NET.savedAt))}` : ""}`;
}

function setOnline(on, savedAt) {
  if (!on && savedAt > 1) NET.savedAt = Math.max(NET.savedAt, savedAt);
  if (on === NET.online && on) return;
  const wasOff = !NET.online;
  NET.online = on;
  renderStatus();
  if (!on) pollSoon(8000);
  if (on && wasOff) NET.backOnlineAt = Date.now();
}

function chipInfo() {
  if (!NET.online) {
    toast(`Can't reach your PulseMatrix server. You see the data saved ${NET.savedAt > 1 ? stamp(NET.savedAt) : "last time"}. Trying again…`);
    checkStatus(); return;
  }
  let st = {};
  try { st = JSON.parse(window.PulseApp.status()); } catch {}
  const d = (NET.devices || []).find((x) => x.connected) || (NET.devices || [])[0];
  if (!d) return;
  const parts = [d.name, d.connected ? "connected" : d.connecting ? "connecting…" : "not connected"];
  if (d.battery >= 0) parts.push(`battery ${d.battery}%`);
  if (st.lastUpload) parts.push(`last sent ${stamp(st.lastUpload)}`);
  toast(parts.join(" · "));
}

/* Sync button: the watch (in the app), new files on the server and every connected service (Hevy, Strava, …). */
async function syncNow() {
  if (NET.syncing) { toast("Already syncing…"); return; }
  NET.syncing = "start"; renderStatus();
  let watch = null;
  if (IS_APP) { try { watch = window.PulseApp.syncNow() ?? null; } catch {} }
  toast(watch === "syncing" ? "Syncing your watch…" : watch === "connecting" ? "Connecting to your watch…" : "Checking for new data…");
  let server = null;
  try { server = await postJson("/api/sync"); } catch (e) { if (e instanceof TypeError) setOnline(false); }
  if (!NET.online) {
    finishSync(); toast(watch ? "Not connected to your server · your watch data follows once it's back" : "Not connected to your server");
    return;
  }
  if (watch === "syncing" || watch === "connecting") {
    // the app reports back when the watch data has been sent (pulseEvent "upload"); this is the safety net
    clearTimeout(NET.syncTimer);
    NET.syncTimer = setTimeout(() => { if (NET.syncing) { finishSync(); checkStatus(); } }, 180000);
    return;
  }
  const changed = await checkStatus();
  finishSync();
  toast(changed || server?.new ? "New data loaded" : server?.errors?.length ? `Could not reach ${server.errors.join(", ")}` : "Up to date");
}
function finishSync() { NET.syncing = null; clearTimeout(NET.syncTimer); renderStatus(); }

// messages from the Android app (PulseActivity.emit)
window.pulseEvent = async (type, d) => {
  if (type === "device") {
    NET.devices = d;
    if (NET.syncing && d.some((x) => x.busy)) NET.syncing = "watch";
    renderStatus();
  } else if (type === "upload") {
    NET.uploading = d.state === "start";
    renderStatus();
    if (d.state !== "done") return;
    const changed = d.ok ? await checkStatus() : false;
    if (d.ok && !changed && location.pathname === "/") refreshView();  // "Synced just now"
    if (NET.syncing) {
      finishSync();
      toast(!d.ok ? `Sync failed: ${d.error || "unknown error"}` : changed ? "New data loaded" : "Up to date");
    }
  } else if (type === "fresh") {
    // a page shown from the saved copy has newer data on the server: redraw it once that is in
    if (VIEW_API.has(d.key)) { clearTimeout(window.__freshT); window.__freshT = setTimeout(() => refreshView({ fromCopy: true }), 250); }
  } else if (type === "server") {
    if (d.online) checkStatus(); else setOnline(false);
  }
};

/* Asks the server what changed. Redraws the page when there is new data or the connection is back.
   Returns true when there was new data. */
async function checkStatus() {
  let s;
  try {
    const r = await fetch("/api/status", { cache: "no-store", signal: AbortSignal.timeout(8000) });
    if (r.status === 401) return false;
    if (!r.ok) throw new Error(r.status);
    s = await r.json();
  } catch { setOnline(false); return false; }
  const wasOff = !NET.online;
  setOnline(true);
  const sig = `${s.changed}|${s.imported}|${s.synced}`;
  const changed = NET.sig !== null && sig !== NET.sig;
  NET.sig = sig;
  if (changed) checkNew();
  if (changed || wasOff) refreshView();
  return changed;
}

// redraw the current page in place (same scroll position); not while you type, and not on pages where it would get in the way
let refreshPending = false;
async function refreshView(o = {}) {
  const p = location.pathname, a = document.activeElement;
  if (document.hidden || a?.matches?.("input, textarea, select, [contenteditable]")) { refreshPending = true; return; }
  refreshPending = false;
  if (p.startsWith("/settings") || p.startsWith("/import") || p.startsWith("/activity/") || document.body.classList.contains("welcome-mode")) return;
  const y = scrollY;
  FORCE_NET = !o.fromCopy;
  try { await route({ keepScroll: true }); } finally { FORCE_NET = false; }
  scrollTo(0, y);
}

let pollTimer = 0;
function pollSoon(ms) {
  clearTimeout(pollTimer);
  pollTimer = setTimeout(async () => {
    if (!document.hidden) await checkStatus();
    pollSoon(NET.online ? 20000 : 8000);
  }, ms);
}
document.addEventListener("visibilitychange", () => {
  if (document.hidden) return;
  if (IS_APP) { NET.devices = appDevices(); renderStatus(); }
  checkStatus().then(() => { if (refreshPending) refreshView(); });
});
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

/* ------------------------------------------------------------ formatting */
const pad = (n) => String(n).padStart(2, "0");
const hhmm = (sec) => `${Math.floor((sec || 0) / 3600)}:${pad(Math.round(((sec || 0) % 3600) / 60))}`;
function fmtDur(s, tenths = false) {
  if (s == null) return "–";
  const neg = s < 0; s = Math.abs(s);
  if (!tenths) s = Math.round(s);
  let h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), sec = s % 60;
  let ss = tenths ? sec.toFixed(1).padStart(4, "0") : pad(Math.floor(sec));
  return (neg ? "-" : "") + (h ? `${h}:${pad(m)}:${ss}` : `${m}:${ss}`);
}
const paceSec = (speed) => (speed && speed > 0.05 ? 1000 / speed : null);
const fmtPace = (speed) => { const p = paceSec(speed); return p ? fmtDur(Math.round(p)) : "–"; };
const fmtPaceSec = (p) => (p == null ? "–" : fmtDur(Math.round(p)));
const km = (m, d = 2) => (m == null ? "–" : (m / 1000).toFixed(d));
const r0 = (v) => (v == null ? "–" : Math.round(v));
const r1 = (v) => (v == null ? "–" : (+v).toFixed(1));
const isRun = (s) => ["running", "walking", "hiking"].includes(s);

function localDate(sum) {
  // show the time as it was where the activity happened
  const off = sum.tz_offset;
  if (off == null) return { d: new Date(sum.start * 1000), tz: undefined };
  return { d: new Date((sum.start + off) * 1000), tz: "UTC" };
}
function fmtWhen(sum, long = false) {
  const { d, tz } = localDate(sum);
  const opts = long
    ? { weekday: "short", day: "numeric", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit", timeZone: tz }
    : { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit", timeZone: tz };
  return d.toLocaleString("en-GB", opts).replace(",", " ·");
}
const SPORT = { running: "Run", cycling: "Ride", walking: "Walk", hiking: "Hike", swimming: "Swim", training: "Workout", strength_training: "Strength", generic: "Activity" };
function defaultTitle(sum) {
  const { d, tz } = localDate(sum);
  const h = +d.toLocaleString("en-GB", { hour: "numeric", hour12: false, timeZone: tz });
  const part = h < 5 ? "Night" : h < 12 ? "Morning" : h < 17 ? "Afternoon" : h < 22 ? "Evening" : "Night";
  return `${part} ${(sum.sub_sport !== "generic" && SPORT[sum.sub_sport]) || SPORT[sum.sport] || "Activity"}`;
}
const ICONS = {
  running: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="14.5" cy="4" r="2"/><path d="M8 21l3-6 3 2v5M6 12l3-4h5l3 4 3 1M11 8l-2 6"/></svg>',
  cycling: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="5.5" cy="17" r="3.5"/><circle cx="18.5" cy="17" r="3.5"/><path d="M5.5 17l4-8h6l3 8M9.5 9L12 17h-6.5M14 5h2"/></svg>',
  walking: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="13" cy="4" r="2"/><path d="M10 21l2-6 2 2v4M8 13l2-5h3l2 4 2 1M10 8l-1 4"/></svg>',
  generic: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M3 12h4l3-7 4 14 3-7h4"/></svg>',
};
ICONS.training = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M6 7v10M18 7v10M3 10v4M21 10v4M6 12h12"/></svg>';
const sportIcon = (s) => ICONS[s] || ICONS[s === "hiking" ? "walking" : "generic"];
const PRODUCTS = { 4260: "Venu 3", 4261: "Venu 3S", venu3: "Venu 3", venu3s: "Venu 3S" };

function toast(msg) {
  document.querySelectorAll(".toast:not(.new-act)").forEach((t) => t.remove());  // one message at a time
  const t = document.createElement("div");
  t.className = "toast"; t.textContent = msg;
  document.body.append(t); setTimeout(() => t.remove(), 3500);
}

/* ------------------------------------------------------------ router */
let cleanup = [];
function go(path, push = true) {
  if (push) history.pushState({}, "", path);
  route();
}
document.addEventListener("click", (e) => {
  const a = e.target.closest("a[data-link]");
  if (a && !e.metaKey && !e.ctrlKey) {
    e.preventDefault();
    if (a.dataset.from) sessionStorage.setItem("pulse_back", "/" + a.dataset.from);
    go(a.getAttribute("href"));
  }
});
addEventListener("popstate", () => route());

/* ---------------------------------------------------------------- accounts and sign-in (see auth.py) */
let AUTH_OK = false;
let AUTH = null;  // the last /api/auth/status
const postJson = async (path, body, method = "POST") => {
  const r = await fetch(path, { method, headers: { "content-type": "application/json" }, body: JSON.stringify(body || {}) });
  const j = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(j.detail || `Error ${r.status}`);
  return j;
};
// another person may use this phone or browser next: forget the saved pages and start fresh
async function switchedAccount() {
  try { await caches.delete("pulse-data-v1"); } catch {}
  try { window.PulseApp?.clearOffline?.(); } catch {}
  Object.keys(localStorage).filter((k) => k.startsWith("pulse-offline")).forEach((k) => localStorage.removeItem(k));
  location.replace("/");
}
async function authGate() {
  if (AUTH_OK) return false;
  try {
    const r = await fetch("/api/auth/status", { cache: "no-store", signal: AbortSignal.timeout(3000) });
    if (!r.ok) throw new Error(r.status);
    AUTH = await r.json();
  }
  catch { setOnline(false); return false; }  // offline (or a dead VPN that never answers): show the saved data
  const A = AUTH;
  if (!A.enabled) { AUTH_OK = true; return false; }
  if (!A.set_up) {
    if (!A.home) { authScreen("Not set up yet", `<p class="muted">Open PulseMatrix from your home network once to create the first account.</p>`); return true; }
    showCreateAccount(); return true;
  }
  if (A.signed_in && A.must_change) { showOwnPassword(); return true; }
  if (A.signed_in) { AUTH_OK = true; return false; }
  showSignIn();
  return true;
}
function authScreen(title, inner) {
  document.body.classList.add("welcome-mode");
  document.title = `${title} · PulseMatrix`;
  view.innerHTML = `<div class="welcome"><h1>${title}</h1>${inner}</div>`;
}
function pwField(id, label, auto) {
  return `<label class="field"><span>${label}</span><span class="inp"><input id="${id}" type="password" autocomplete="${auto}"></span></label>`;
}
function nameField(id, label, auto) {
  return `<label class="field"><span>${label}</span><span class="inp"><input id="${id}" autocomplete="${auto}" autocapitalize="none" spellcheck="false" maxlength="32"></span></label>`;
}
function onSubmit(btn, msg, fields, send) {
  const go = async () => {
    $(btn).disabled = true;
    try { await send(); }
    catch (err) { $(msg).textContent = err.message; $(btn).disabled = false; }
  };
  $(btn).addEventListener("click", go);
  fields.forEach((f) => $(f).addEventListener("keydown", (e) => { if (e.key === "Enter") go(); }));
  $(fields[0]).focus();
}
function showCreateAccount() {
  authScreen("Create your account", `<p class="muted">You are the first one here, so this account looks after the server. Later you can add accounts for others in Settings; everyone gets their own data.</p>
    <section class="section"><div class="form one">${nameField("an", "Your name", "username")}</div>
      <div class="form">${pwField("p1", "Password", "new-password")}${pwField("p2", "Confirm password", "new-password")}</div></section>
    <p class="muted small">A short name to sign in with (letters and digits). Password: at least 8 characters; a few random words work well.</p>
    <p><button class="btn primary" id="pgo">Create account</button> <span class="muted small" id="pmsg2"></span></p>`);
  onSubmit("#pgo", "#pmsg2", ["#an", "#p1", "#p2"], async () => {
    if ($("#p1").value !== $("#p2").value) throw new Error("The two passwords differ.");
    await postJson("/api/auth/setup", { name: $("#an").value, password: $("#p1").value });
    switchedAccount();
  });
}
function showSignIn() {
  authScreen("Sign in", `<p class="muted">Sign in to this PulseMatrix server.</p>
    <section class="section"><div class="form one">${nameField("sn", "Name", "username")}${pwField("pw", "Password", "current-password")}</div></section>
    <p><button class="btn primary" id="sgo">Sign in</button> <span class="muted small" id="smsg"></span></p>`);
  onSubmit("#sgo", "#smsg", ["#sn", "#pw"], async () => {
    await postJson("/api/auth/login", { name: $("#sn").value, password: $("#pw").value });
    switchedAccount();
  });
}
function showOwnPassword() {
  authScreen(`Welcome, ${esc(AUTH.name)}`, `<p class="muted">You signed in with a temporary password. Choose your own; only you will know it.</p>
    <section class="section"><div class="form one">${pwField("ot", "Temporary password", "current-password")}</div>
      <div class="form">${pwField("o1", "New password", "new-password")}${pwField("o2", "Confirm password", "new-password")}</div></section>
    <p><button class="btn primary" id="ogo">Save password</button> <span class="muted small" id="omsg"></span></p>`);
  onSubmit("#ogo", "#omsg", ["#ot", "#o1", "#o2"], async () => {
    if ($("#o1").value !== $("#o2").value) throw new Error("The two passwords differ.");
    await postJson("/api/auth/password", { current: $("#ot").value, new: $("#o1").value });
    switchedAccount();
  });
}
// Settings → Connectors: Health Connect (through the Android app) and Strava
async function wireHealthConnect() {
  const box = $("#hcbody"); if (!box) return;
  const app = window.PulseApp?.healthConnectStatus;
  let st = {};
  try { st = app ? JSON.parse(window.PulseApp.healthConnectStatus()) : {}; } catch {}
  const last = (await fetch("/api/healthconnect", { cache: "no-store" }).then((r) => r.json()).catch(() => ({}))).last;
  const when = last?.at ? new Date(last.at * 1000).toLocaleString("en-GB", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" }) : null;
  if (!app) {
    box.innerHTML = `<p class="muted small">Health Connect is Android's shared health store: food apps (MyFitnessPal, Cronometer, Yazio), smart scales and apps like Samsung Health and Strava put their data there. Connect it in the PulseMatrix app on your Android phone.</p>
      ${when ? `<p class="muted small">Last received ${when}.</p>` : ""}`;
    return;
  }
  if (!st.available) {
    box.innerHTML = `<p class="muted small">Health Connect is not available on this phone. On Android 13 and older, install “Health Connect” from the Play Store first.</p>`;
    return;
  }
  if (st.enabled && st.granted) {
    box.innerHTML = `<p>Connected. PulseMatrix reads ${esc(st.what || "food, weight, body fat and workouts")} with every sync${when ? ` · last received ${when}${last.food || last.body || last.workouts ? ` (${last.food} food entries, ${last.body} measurements, ${last.workouts} new workouts)` : ""}` : ""}.</p>
      <p class="muted small">It skips what PulseMatrix itself put there, and workouts your watch already recorded.</p>
      <p><button class="btn" id="hcperm">Permissions</button> <button class="btn" id="hcoff">Disconnect</button></p>`;
    $("#hcperm").addEventListener("click", () => window.PulseApp.healthConnect());
    $("#hcoff").addEventListener("click", async () => {
      if (!confirm("Disconnect Health Connect? PulseMatrix forgets the food, measurements and workouts it got from there.")) return;
      window.PulseApp.healthConnectOff();
      await fetch("/api/healthconnect", { method: "DELETE" });
      route();
    });
    return;
  }
  box.innerHTML = `<p class="muted small">Android's shared health store. PulseMatrix can read what other apps put there: food from MyFitnessPal, Cronometer or Yazio, your weight and body fat from a smart scale, and workouts from apps like Samsung Health or Strava. Read-only; you choose exactly what in the next screen.</p>
    <p><button class="btn primary" id="hcon">Connect</button></p>`;
  $("#hcon").addEventListener("click", () => window.PulseApp.healthConnect());
}
// the Android app calls this after the permission screen
window.pulseHealthConnectChanged = () => { if (location.pathname === "/settings") route(); };

async function wireStrava() {
  const box = $("#stbody"); if (!box) return;
  const field = (id, label, val, ph, unit, extra = "") => `<label class="field"><span>${label}</span><span class="inp"><input id="${id}" ${extra} value="${esc(val ?? "")}" placeholder="${esc(ph ?? "")}"></span></label>`;
  let S;
  try { S = await (await fetch("/api/strava", { cache: "no-store" })).json(); } catch { return; }
  if (S.connected && !S.expired) {
    const l = S.last, when = l?.at ? new Date(l.at * 1000).toLocaleString("en-GB", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" }) : null;
    box.innerHTML = `<p>Connected${S.athlete ? ` as ${esc(S.athlete)}` : ""}. New activities are fetched every 15 minutes${when ? ` · last check ${when}` : ""}.</p>
      ${l?.waiting ? `<p class="muted small">Still copying your history: Strava limits how fast apps may read, so this takes a few rounds.</p>` : ""}
      <p class="muted small">Activities your watch already recorded are skipped.</p>
      <p><button class="btn" id="stsync">Sync now</button> <button class="btn" id="stoff">Disconnect</button> <span class="muted small" id="stmsg"></span></p>`;
    $("#stsync").addEventListener("click", async (e) => {
      e.target.disabled = true; $("#stmsg").textContent = "Syncing…";
      try { const r = await postJson("/api/strava/sync"); $("#stmsg").textContent = r.activities ? `${r.activities} new` : "Up to date"; }
      catch (err) { $("#stmsg").textContent = err.message; }
      e.target.disabled = false;
    });
    $("#stoff").addEventListener("click", async () => {
      if (!confirm("Disconnect Strava? PulseMatrix gives up its access at Strava and forgets the copied activities.")) return;
      await postJson("/api/strava", {}, "DELETE"); route();
    });
    return;
  }
  box.innerHTML = `${S.expired ? `<p>PulseMatrix's access to Strava ended. Connect again below.</p>` : ""}
    <p class="muted small">Your Strava activities with route, heart rate, pace and power, read-only. Strava asks everyone to make their own small API app for this (free, two minutes):</p>
    <ol class="steps"><li>Open <a href="https://www.strava.com/settings/api" target="_blank" rel="noopener"><b>strava.com/settings/api</b></a> and create an app. Name and website can be anything (for example “PulseMatrix” and this address).</li>
      <li>As <b>Authorization Callback Domain</b>, enter <b style="white-space:nowrap">${esc(S.callback_domain)}</b> (exactly this; it is the address you opened PulseMatrix with)</li>
      <li>Copy the <b>Client ID</b> and <b>Client Secret</b> here, then sign in to Strava.</li></ol>
    <div class="form">${field("stid", "Client ID", S.client_id || "", "12345", "", 'inputmode="numeric" autocomplete="off"')}${field("stsec", "Client Secret", "", "", "", 'type="password" autocomplete="off" spellcheck="false"')}</div>
    <p><button class="btn primary" id="stcon">Connect</button> <span class="muted small" id="stmsg"></span></p>
    <p class="muted small">The secret stays on your server. PulseMatrix only asks Strava for permission to read your activities.</p>`;
  $("#stcon").addEventListener("click", async (e) => {
    e.target.disabled = true;
    try {
      const r = await postJson("/api/strava", { client_id: $("#stid").value, client_secret: $("#stsec").value }, "PUT");
      location.href = r.url;
    } catch (err) { $("#stmsg").textContent = err.message; e.target.disabled = false; }
  });
}

// Settings: your account, and for the admin everyone else's
function accountSection() {
  return `<section class="section" id="account" hidden><h3>Account</h3>
      <p class="muted small" id="acwho"></p>
      <div class="form">${pwField("pcur", "Current password", "current-password")}${pwField("pnew", "New password", "new-password")}</div>
      <p><button class="btn" id="pchg">Change password</button> <span class="muted small" id="pcmsg"></span></p>
      <p class="muted small">Changing the password signs out your other phones and browsers.</p>
      <p><button class="btn" id="pout">Sign out</button> <button class="btn" id="poutall">Sign out everywhere</button></p>
    </section>
    <section class="section" id="people" hidden><h3>People on this server</h3>
      <p class="muted small">Everyone has their own data; nobody sees anyone else's, you neither. A new account signs in with the temporary password you give them and then chooses their own.</p>
      <div id="plist"></div>
      <div class="form">${nameField("nn", "Name", "off")}<label class="field"><span>Temporary password</span><span class="inp"><input id="np" autocomplete="off" spellcheck="false"></span></label></div>
      <p><button class="btn" id="nadd">Add account</button> <span class="muted small" id="nmsg"></span></p>
    </section>`;
}
const tempPassword = () => Array.from(crypto.getRandomValues(new Uint8Array(8)), (b) => "abcdefghjkmnpqrstuvwxyz23456789"[b % 31]).join("").replace(/(....)(....)/, "$1-$2");
async function wireAccount() {
  let A;
  try { A = await (await fetch("/api/auth/status", { cache: "no-store" })).json(); } catch { return; }
  if (!A.enabled || !A.signed_in) return;
  $("#account").hidden = false;
  $("#acwho").innerHTML = `Signed in as <b>${esc(A.name)}</b>${A.admin ? " · admin" : ""}`;
  $("#pchg").addEventListener("click", async (e) => {
    e.target.disabled = true;
    try { await postJson("/api/auth/password", { current: $("#pcur").value, new: $("#pnew").value }); $("#pcmsg").textContent = "Saved. Your other devices are signed out."; $("#pcur").value = $("#pnew").value = ""; }
    catch (err) { $("#pcmsg").textContent = err.message; }
    e.target.disabled = false;
  });
  $("#pout").addEventListener("click", async () => { await postJson("/api/auth/logout"); switchedAccount(); });
  $("#poutall").addEventListener("click", async () => {
    if (!confirm("Sign out all your phones and browsers, this one too?")) return;
    await postJson("/api/auth/logout-all"); switchedAccount();
  });
  if (!A.admin) return;
  $("#people").hidden = false;
  $("#np").value = tempPassword();
  const when = (t) => t ? new Date(t * 1000).toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric" }) : "never";
  const load = async () => {
    const L = await (await fetch("/api/auth/accounts", { cache: "no-store" })).json();
    $("#plist").innerHTML = L.map((p) => `<div class="person" data-id="${p.id}"><div><b>${esc(p.name)}</b>${p.admin ? ' <span class="muted small">admin</span>' : ""}
        <div class="muted small">${p.name === A.name ? "you" : p.must_change ? "has not signed in yet" : `last seen ${when(p.seen)}`}</div></div>
        ${p.name === A.name ? "" : `<span><button class="btn small" data-act="reset">New password</button> <button class="btn small" data-act="del">Remove</button></span>`}</div>`).join("");
  };
  await load();
  $("#plist").addEventListener("click", async (e) => {
    const b = e.target.closest("button[data-act]"); if (!b) return;
    const row = b.closest(".person"), id = row.dataset.id, name = row.querySelector("b").textContent;
    try {
      if (b.dataset.act === "reset") {
        const pw = tempPassword();
        if (!confirm(`Give ${name} the temporary password ${pw}? They are signed out everywhere and choose a new one at the next sign-in.`)) return;
        await postJson(`/api/auth/accounts/${id}/password`, { password: pw });
        alert(`Temporary password for ${name}: ${pw}`);
      } else {
        if (!confirm(`Remove ${name} and ALL of their data from this server? This cannot be undone.`)) return;
        if (prompt(`Type ${name} to confirm`) !== name) return;
        await postJson(`/api/auth/accounts/${id}`, {}, "DELETE");
      }
      load();
    } catch (err) { alert(err.message); }
  });
  $("#nadd").addEventListener("click", async (e) => {
    e.target.disabled = true;
    try {
      const name = $("#nn").value.trim(), pw = $("#np").value;
      await postJson("/api/auth/accounts", { name, password: pw });
      $("#nmsg").textContent = `Added. ${name} signs in with “${pw}”.`;
      $("#nn").value = ""; $("#np").value = tempPassword();
      load();
    } catch (err) { $("#nmsg").textContent = err.message; }
    e.target.disabled = false;
  });
}

// first start: who you are, before anything else (zones, load and VO2 max depend on it)
let ONBOARDED = sessionStorage.getItem("pulse_onboarded") === "1";
async function needsWelcome() {
  if (ONBOARDED) return false;
  try {
    const P = await api("/api/profile");
    if (P.onboarded) { ONBOARDED = true; sessionStorage.setItem("pulse_onboarded", "1"); return false; }
    return P;
  } catch { return false; }  // offline: never lock someone out of their own data
}

async function showWelcome(P) {
  document.title = "Welcome · PulseMatrix";
  document.querySelectorAll("[data-nav]").forEach((a) => a.classList.remove("active"));
  const w = P.from_watch || {}, s = P.saved || {};
  const val = (k) => s[k] ?? w[k] ?? "";
  const bd = val("birth_year") ? `${val("birth_year")}-${String(val("birth_month") || 1).padStart(2, "0")}-${String(val("birth_day") || 1).padStart(2, "0")}` : "";
  const h = val("height") ? Math.round(val("height") * 100) : "";
  document.body.classList.add("welcome-mode");
  view.innerHTML = `<div class="welcome">
    <h1>Welcome to PulseMatrix</h1>
    <p class="muted">A few details first. Heart-rate zones, training load, VO2 max and fitness age are all calculated from them. Everything stays on ${window.PulseApp ? "your phone or your own server" : "your own server"}.</p>
    <section class="section"><div class="form">
      <label class="field"><span>Sex</span><span class="inp"><select id="wsex"><option value="">Choose…</option><option value="male" ${val("sex") === "male" ? "selected" : ""}>Male</option><option value="female" ${val("sex") === "female" ? "selected" : ""}>Female</option></select></span></label>
      <label class="field"><span>Birth date</span><span class="inp"><input id="wbd" type="date" value="${bd}"></span></label>
      <label class="field"><span>Height</span><span class="inp"><input id="wh" inputmode="decimal" value="${h}" placeholder="180"><em>cm</em></span></label>
      <label class="field"><span>Weight</span><span class="inp"><input id="ww" inputmode="decimal" value="${val("weight")}" placeholder="75"><em>kg</em></span></label>
    </div></section>
    <p class="muted small">You can change these any time in Settings. Max and resting heart rate are taken from your watch.</p>
    <p><button class="btn primary" id="wgo">Continue</button> <span class="muted small" id="wmsg"></span></p></div>`;
  $("#wgo").addEventListener("click", async (e) => {
    const v = (id) => $("#" + id).value.trim();
    const [y, m, d] = v("wbd") ? v("wbd").split("-").map(Number) : [];
    if (!v("wsex") || !y || !v("wh") || !v("ww")) { $("#wmsg").textContent = "Please fill in all four."; return; }
    const body = { ...s, sex: v("wsex"), birth_year: y, birth_month: m, birth_day: d,
      height: +v("wh").replace(",", "."), weight: +v("ww").replace(",", "."), onboard: true };
    e.target.disabled = true; $("#wmsg").textContent = "Saving…";
    try {
      await api("/api/profile", { method: "PUT", headers: { "content-type": "application/json" }, body: JSON.stringify(body) });
      ONBOARDED = true; sessionStorage.setItem("pulse_onboarded", "1");
      document.body.classList.remove("welcome-mode");
      if (window.PulseApp && !(JSON.parse(window.PulseApp.status() || "{}").devices || []).length) { go("/settings"); toast("Now pair your watch: Watch & pairing"); }
      else go("/");
    } catch (err) { $("#wmsg").textContent = "Could not save: " + err.message; e.target.disabled = false; }
  });
}

async function route(opt = {}) {
  VIEW_API = new Set();
  if (await authGate()) return;
  const W = await needsWelcome();
  if (W) return showWelcome(W);
  cleanup.forEach((f) => f()); cleanup = [];
  tabCleanup.forEach((f) => f()); tabCleanup = [];
  const p = location.pathname;
  document.querySelectorAll("[data-nav]").forEach((a) => a.classList.remove("active"));
  const nav = p === "/" ? "today" : p.startsWith("/calendar") ? "activities" : p.startsWith("/training") || p.startsWith("/records") ? "training" : p.startsWith("/import") || p.startsWith("/settings") ? "settings"
    : p.startsWith("/health") || p.startsWith("/nutrition") || p.startsWith("/metric") ? "health" : "activities";
  document.querySelectorAll(`[data-nav="${nav}"]`).forEach((a) => a.classList.add("active"));
  if (!opt.keepScroll) scrollTo(0, 0);
  try {
    const seg = decodeURIComponent(p.split("/")[2] || "");
    if (p.startsWith("/activity/") && seg.startsWith("hevy:")) await showWorkout(seg.slice(5));
    else if (p.startsWith("/activity/")) await showActivity(seg);
    else if (p.startsWith("/calendar")) await showCalendar();
    else if (p.startsWith("/records")) await showRecords();
    else if (p.startsWith("/health")) await showHealth();
    else if (p.startsWith("/nutrition")) await showNutrition();
    else if (p.startsWith("/metric/")) await showMetric(seg);
    else if (p.startsWith("/training")) await showTraining();
    else if (p.startsWith("/strength/exercise/")) await showExercise(decodeURIComponent(p.split("/")[3]));
    else if (p.startsWith("/strength/workout/")) await showWorkout(decodeURIComponent(p.split("/")[3]));
    else if (p.startsWith("/strength")) await showStrength();
    else if (p.startsWith("/import") || p.startsWith("/settings")) await showSettings();
    else if (p.startsWith("/activities")) await showList();
    else await showToday();
  } catch (err) {
    if (opt.keepScroll) return;  // a background refresh never replaces what you see with an error
    view.innerHTML = err.message === OFFLINE_MSG
      ? `<div class="empty"><h2>Not connected</h2><p>This page was not saved for offline use yet. It loads as soon as PulseMatrix can reach your server again.</p></div>`
      : `<div class="empty"><h2>Something went wrong</h2><p>${esc(err.message)}</p></div>`;
  }
}

/* ------------------------------------------------------------ list */
const KIND_LABEL = { strength: "Strength", running: "Run", swimming: "Swim", walking: "Walk", hiking: "Hike", cycling: "Ride", other: "Other" };
const LIST_PAGE = 100;
// old cached page shells still have a Strength tab: drop it (Strength lives in Activities now)
document.querySelectorAll('[data-nav="strength"]').forEach((a) => a.remove());

// List | Calendar | Strength at the top of Activities (Strength only once there are sets to show)
function viewToggle(on, hasSets) {
  if (hasSets !== undefined) localStorage.setItem("pulse-has-sets", hasSets ? "1" : "");
  const sets = hasSets ?? localStorage.getItem("pulse-has-sets") === "1";
  const tab = (k, href, label) => `<a${k === on ? ' class="on"' : ""} href="${href}" data-link>${label}</a>`;
  return `<div class="viewtoggle">${tab("list", "/activities", "List")}${tab("calendar", "/calendar", "Calendar")}${sets || on === "strength" ? tab("strength", "/strength", "Strength") : ""}</div>`;
}

async function showList() {
  const kind = new URLSearchParams(location.search).get("type") || "";
  const q = kind ? `&kind=${encodeURIComponent(kind)}` : "";
  const [acts, K] = await Promise.all([api(`/api/activities?limit=${LIST_PAGE}${q}`), api("/api/activities/kinds").catch(() => null)]);
  document.title = "PulseMatrix";
  if (!acts.length && !kind) {
    view.innerHTML = `<div class="empty"><h2>No activities yet</h2>
      <p>Import a FIT file from your watch, or your Garmin data export.</p>
      <a class="btn primary" href="/settings" data-link>Import activities</a></div>`;
    return;
  }
  // weekly bars (Monday-based weeks), for the selected type
  const now = new Date();
  const monday = new Date(now.getFullYear(), now.getMonth(), now.getDate() - ((now.getDay() + 6) % 7));
  const weeks = Array.from({ length: 12 }, () => ({ dist: 0, time: 0, n: 0 }));
  for (const w of acts.filter((a) => a.start)) {
    const idx = 11 - Math.floor((monday.getTime() / 1000 + 7 * 86400 - w.start) / (7 * 86400));
    if (idx >= 0 && idx < 12) { weeks[idx].dist += w.distance || 0; weeks[idx].time += w.timer_time || 0; weeks[idx].n++; }
  }
  const cur = weeks[11];
  const maxT = Math.max(1, ...weeks.map((w) => w.time));
  const kinds = Object.entries(K?.kinds || {});
  const noun = kind ? (KIND_LABEL[kind] || "").toLowerCase() : "";
  const chips = kinds.length > 1 ? `<div class="chips pick kindpick" role="tablist">
      <button data-k="" class="${kind ? "" : "on"}">All <span class="n">${K.total}</span></button>
      ${kinds.map(([k, n]) => `<button data-k="${k}" class="${k === kind ? "on" : ""}">${KIND_LABEL[k] || k} <span class="n">${n}</span></button>`).join("")}
    </div>` : "";
  view.innerHTML = `
    ${viewToggle("list", K?.has_sets)}
    <section class="week">
      <div><div class="label">This week</div><div class="value">${cur.n} <small class="muted">${kind ? (cur.n === 1 ? "session" : "sessions") : cur.n === 1 ? "activity" : "activities"}</small></div></div>
      <div><div class="label">Time</div><div class="value">${hhmm(cur.time)} <small class="muted">h</small></div></div>
      <div><div class="label">Distance</div><div class="value">${km(cur.dist, 1)} <small class="muted">km</small></div></div>
      <div class="chart"><div class="label">Training time, last 12 weeks</div>
        <div class="bars">${weeks.map((w, i) => `<div class="${i === 11 ? "cur" : w.time ? "has" : ""}" style="height:${Math.max(4, (w.time / maxT) * 100)}%" title="${fmtDur(w.time)} · ${w.n}×"></div>`).join("")}</div>
      </div>
    </section>
    ${chips}
    <div class="list">${acts.length ? acts.map(card).join("") : `<div class="empty"><p>No ${esc(noun)} activities yet.</p></div>`}</div>
    ${acts.length === LIST_PAGE ? `<div class="more"><button class="btn" id="more">Show more</button></div>` : ""}`;
  view.querySelectorAll(".kindpick button").forEach((b) => b.addEventListener("click", () => {
    history.replaceState({}, "", "/activities" + (b.dataset.k ? `?type=${b.dataset.k}` : ""));
    showList();
  }));
  let offset = acts.length;
  $("#more")?.addEventListener("click", async (e) => {
    e.target.disabled = true; e.target.textContent = "Loading…";
    const next = await api(`/api/activities?limit=${LIST_PAGE}&offset=${offset}${q}`);
    offset += next.length;
    $(".list").insertAdjacentHTML("beforeend", next.map(card).join(""));
    if (next.length < LIST_PAGE) e.target.parentElement.remove();
    else { e.target.disabled = false; e.target.textContent = "Show more"; }
  });
}
function card(a) {
  const run = isRun(a.sport);
  const kind = a.strength || a.sub_sport === "strength_training" ? "strength" : a.sport;
  return `<a class="card" href="/activity/${encodeURIComponent(a.id)}" data-link style="--sc:${SPORT_COL[kind] || "#9aa3b2"}">
    <div class="sport-ico">${sportIcon(a.sport)}</div>
    <div>
      <div class="title">${esc(a.title || defaultTitle(a))}</div>
      <div class="when">${fmtWhen(a)}</div>
      <div class="stats">
        ${a.strength ? `<span><b>${a.strength.sets}</b>sets</span><span><b>${tonnes(a.strength.volume)}</b>volume</span>` : ""}
        ${a.distance ? `<span><b>${km(a.distance)}</b>km</span>` : ""}
        <span><b>${fmtDur(a.timer_time)}</b>time</span>
        ${!a.distance ? (a.calories && !a.strength ? `<span><b>${a.calories}</b>kcal</span>` : "") : run ? `<span><b>${fmtPace(a.avg_speed)}</b>/km</span>` : `<span><b>${r1((a.avg_speed || 0) * 3.6)}</b>km/h</span>`}
        ${a.avg_hr ? `<span><b>${a.avg_hr}</b>bpm</span>` : ""}
      </div>
    </div></a>`;
}

/* ------------------------------------------------------------ activity */
let ACT = null;
async function showActivity(id) {
  const a = (ACT = await api(`/api/activities/${id}`));
  const s = a.summary;
  const title = a.title || defaultTitle(s);
  document.title = `${title} · PulseMatrix`;
  const TABS = a.strength ? ["Workout", "Overview", "Stats", "Charts"] : ["Overview", "Stats", "Laps", "Charts"];
  const startTab = TABS.find((t) => t === new URLSearchParams(location.search).get("tab")) || TABS[0];
  const badges = [
    ...a.prs.map((p) => `<span class="badge pr">${esc(p.key === "longest" ? p.label : "Best " + p.label)}</span>`),
  ];
  view.innerHTML = `
    ${(() => { const b = sessionStorage.getItem("pulse_back"); sessionStorage.removeItem("pulse_back"); return b === "/strength" ? `<a class="back" href="/strength" data-link>← Strength</a>` : `<a class="back" href="/activities" data-link>← Activities</a>`; })()}
    <div class="act-head">
      <div>
        <div class="meta"><span class="sport-ico" style="width:28px;height:28px;border-radius:8px">${sportIcon(s.sport)}</span>${fmtWhen(s, true)}</div>
        <h1 id="title" contenteditable="plaintext-only" spellcheck="false" title="Click to rename">${esc(title)}</h1>
        ${badges.length ? `<div class="badges">${badges.join("")}</div>` : ""}
      </div>
    </div>
    <div class="tabs" role="tablist">
      ${TABS.map((t) => `<button data-tab="${t}" class="${t === startTab ? "active" : ""}">${t}</button>`).join("")}
    </div>
    <div id="tab"></div>`;
  const h1 = $("#title");
  h1.addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); h1.blur(); } });
  h1.addEventListener("blur", async () => {
    const t = h1.textContent.trim();
    if (t && t !== title) { await api(`/api/activities/${id}`, { method: "PATCH", headers: { "content-type": "application/json" }, body: JSON.stringify({ title: t }) }); toast("Renamed"); }
  });
  view.querySelectorAll("[data-tab]").forEach((b) => b.addEventListener("click", () => {
    view.querySelectorAll("[data-tab]").forEach((x) => x.classList.toggle("active", x === b));
    history.replaceState({}, "", location.pathname + (b.dataset.tab === TABS[0] ? "" : "?tab=" + b.dataset.tab));
    renderTab(b.dataset.tab);
  }));
  renderTab(startTab);
}

let tabCleanup = [];
function renderTab(name) {
  tabCleanup.forEach((f) => f()); tabCleanup = [];
  const el = $("#tab");
  ({ Workout: tabWorkout, Overview: tabOverview, Stats: tabStats, Laps: tabLaps, Charts: tabCharts })[name](el, ACT);
}

/* pace colours: slow (blue) -> fast (red), like a heat scale */
const PACE_COLORS = ["#1e40af", "#2563eb", "#3d8bfd", "#2fbf71", "#f5c518", "#f5a524", "#f97316", "#ef4444"];

function smooth(arr, win = 5) {
  const out = new Array(arr.length);
  let sum = 0, n = 0;
  const q = [];
  for (let i = 0; i < arr.length; i++) {
    const v = arr[i];
    q.push(v); if (v != null) { sum += v; n++; }
    if (q.length > win) { const o = q.shift(); if (o != null) { sum -= o; n--; } }
    out[i] = n ? sum / n : null;
  }
  return out;
}
function quantile(vals, q) {
  const v = vals.filter((x) => x != null).sort((a, b) => a - b);
  if (!v.length) return null;
  return v[Math.min(v.length - 1, Math.max(0, Math.floor(q * (v.length - 1))))];
}

function buildMap(el, a) {
  const st = a.streams;
  if (!st.lat) { el.remove(); return null; }
  const pts = [];
  const speed = smooth(st.speed || [], 7);
  for (let i = 0; i < st.lat.length; i++) if (st.lat[i] != null && st.lon[i] != null) pts.push([st.lat[i], st.lon[i], speed[i], i]);
  if (pts.length < 2) { el.remove(); return null; }
  const map = L.map(el, { zoomControl: false, attributionControl: true, scrollWheelZoom: false });
  L.tileLayer("/tiles/{z}/{x}/{y}.png", {
    maxZoom: 19, attribution: '© <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a>',
  }).addTo(map);
  L.control.zoom({ position: "bottomright" }).addTo(map);
  const lo = quantile(pts.map((p) => p[2]), 0.05), hi = quantile(pts.map((p) => p[2]), 0.95);
  const bucket = (v) => (v == null || hi == null || hi <= lo ? 3 : Math.max(0, Math.min(7, Math.floor(((v - lo) / (hi - lo)) * 8))));
  // casing for contrast, then coloured segments
  L.polyline(pts.map((p) => [p[0], p[1]]), { color: "#000", weight: 7, opacity: 0.55 }).addTo(map);
  let seg = [pts[0]], cur = bucket(pts[0][2]);
  const flush = () => { if (seg.length > 1) L.polyline(seg.map((p) => [p[0], p[1]]), { color: PACE_COLORS[cur], weight: 4, opacity: 1 }).addTo(map); };
  for (let i = 1; i < pts.length; i++) {
    const b = bucket(pts[i][2]);
    seg.push(pts[i]);
    if (b !== cur) { flush(); seg = [pts[i]]; cur = b; }
  }
  flush();
  const dot = (p, color) => L.circleMarker([p[0], p[1]], { radius: 7, color: "#fff", weight: 2, fillColor: color, fillOpacity: 1 }).addTo(map);
  dot(pts[pts.length - 1], "#ef4444");
  dot(pts[0], "#22c55e");
  map.fitBounds(L.latLngBounds(pts.map((p) => [p[0], p[1]])), { padding: [24, 24] });
  const hover = L.circleMarker([0, 0], { radius: 6, color: "#fff", weight: 2, fillColor: "#ff3b5c", opacity: 0, fillOpacity: 0 }).addTo(map);
  map._pulseHover = (i) => {
    if (i == null || st.lat[i] == null) { hover.setStyle({ opacity: 0, fillOpacity: 0 }); return; }
    hover.setLatLng([st.lat[i], st.lon[i]]).setStyle({ opacity: 1, fillOpacity: 1 });
  };
  setTimeout(() => map.invalidateSize(), 50);
  tabCleanup.push(() => map.remove());
  return map;
}

function tabOverview(el, a) {
  const s = a.summary, run = isRun(s.sport);
  const te = (v, color) => v == null ? "" : `<div class="te-bar"><i style="width:${Math.min(100, (v / 5) * 100)}%" class="m-good"></i></div>`;
  el.innerHTML = `
    <div class="map" id="map"></div>
    ${s.start_lat != null ? `<div class="legend">Slower <i style="background:linear-gradient(90deg,${PACE_COLORS.join(",")})"></i> Faster</div>` : ""}
    ${s.distance ? `<div class="hero"><span class="big">${km(s.distance)}</span><span class="unit">km</span></div>
    <div class="grid4">
      <div class="stat"><b>${fmtDur(s.timer_time)}</b><span>Total time</span></div>
      <div class="stat"><b>${run ? fmtPace(s.avg_speed) + "<small>/km</small>" : r1(s.avg_speed * 3.6) + "<small>km/h</small>"}</b><span>${run ? "Avg pace" : "Avg speed"}</span></div>
      <div class="stat"><b>${r0(s.avg_hr)}<small>bpm</small></b><span>Avg heart rate</span></div>
      <div class="stat"><b>${r0(s.calories)}<small>kcal</small></b><span>Calories</span></div>
    </div>` : `<div class="hero"><span class="big">${fmtDur(s.timer_time)}</span><span class="unit">duration</span></div>
    <div class="grid4">
      <div class="stat"><b>${r0(s.avg_hr)}<small>bpm</small></b><span>Avg heart rate</span></div>
      <div class="stat"><b>${r0(s.max_hr)}<small>bpm</small></b><span>Max heart rate</span></div>
      <div class="stat"><b>${r0(s.calories)}<small>kcal</small></b><span>Calories</span></div>
      <div class="stat"><b>${s.sweat_loss != null ? r0(s.sweat_loss) + "<small>ml</small>" : "–"}</b><span>Est. sweat loss</span></div>
    </div>`}
    ${s.aerobic_te != null || s.primary_benefit || s.bb_impact != null ? `<h2>Evaluation</h2>
    <div class="eval">
      ${s.primary_benefit ? `<div class="stat"><b>${esc(s.primary_benefit)}</b><span>Primary benefit</span></div>` : ""}
      ${s.aerobic_te != null ? `<div class="stat"><b>${r1(s.aerobic_te)}</b><span>Aerobic training impact</span>${te(s.aerobic_te, "var(--pace)")}</div>` : ""}
      ${s.anaerobic_te != null ? `<div class="stat"><b>${r1(s.anaerobic_te)}</b><span>Anaerobic training impact</span>${te(s.anaerobic_te, "var(--power)")}</div>` : ""}
      ${s.training_load != null ? `<div class="stat"><b>${r0(s.training_load)}</b><span>Training load</span></div>` : ""}
      ${s.bb_impact != null ? `<div class="stat"><b>${s.bb_impact > 0 ? "+" : ""}${s.bb_impact}</b><span>Energy impact</span></div>` : ""}
    </div>` : ""}
    ${Object.keys(a.best).length ? `<h2>Best efforts</h2>
    <div class="eval">${Object.entries(a.best).map(([k, v]) => `<div class="stat"><b>${fmtDur(v)}</b><span>${esc(EFFORT_LABEL[k] || k)}</span>${a.prs.some((p) => p.key === k) ? ` <span class="badge pr">PR</span>` : ""}</div>`).join("")}</div>` : ""}
    ${a.has_fit === false ? "" : `<p style="margin-top:26px"><a class="btn" href="/api/activities/${a.id}/fit" download>Download original FIT</a></p>`}`;
  buildMap($("#map", el), a);
}
const EFFORT_LABEL = { "400m": "400 m", "1k": "1 km", "1mi": "1 mile", "5k": "5 km", "10k": "10 km", "15k": "15 km", hm: "Half marathon", m: "Marathon" };

function section(title, rows) {
  rows = rows.filter((r) => r[1] != null && r[1] !== "–" && !String(r[1]).startsWith("–"));
  if (!rows.length) return "";
  return `<div class="section"><h3>${title}</h3>${rows.map(([k, v]) => `<div class="row"><span>${k}</span><span>${v}</span></div>`).join("")}</div>`;
}
const u = (v, unit, f = r0) => (v == null ? null : `${f(v)} ${unit}`);

function tabStats(el, a) {
  const s = a.summary, run = isRun(s.sport);
  const moveSpeed = s.moving_time ? s.distance / s.moving_time : null;
  const rw = a.run_walk?.totals;
  const active = s.calories != null && s.resting_calories != null ? s.calories - s.resting_calories : null;
  const prod = s.device ? (PRODUCTS[s.device.product] || s.device.product) : null;
  el.innerHTML = `<div class="cols2">
    ${run ? section("Pace", [["Avg pace", s.avg_speed && fmtPace(s.avg_speed) + " /km"], ["Avg moving pace", moveSpeed && fmtPace(moveSpeed) + " /km"], ["Best pace", s.max_speed && fmtPace(s.max_speed) + " /km"]]) : ""}
    ${section("Speed", [["Avg speed", u(s.avg_speed && s.avg_speed * 3.6, "km/h", r1)], ["Avg moving speed", u(moveSpeed && moveSpeed * 3.6, "km/h", r1)], ["Max speed", u(s.max_speed && s.max_speed * 3.6, "km/h", r1)]])}
    ${section("Timing", [["Total time", fmtDur(s.timer_time)], ["Moving time", s.moving_time && fmtDur(s.moving_time)], ["Elapsed time", fmtDur(s.elapsed_time)]])}
    ${rw ? section("Run / walk", [["Run time", fmtDur(rw.run)], ["Walk time", fmtDur(rw.walk)], ["Idle time", fmtDur(rw.idle)]]) : ""}
    ${section("Heart rate", [["Avg heart rate", u(s.avg_hr, "bpm")], ["Max heart rate", u(s.max_hr, "bpm")], ["Lactate threshold", u(s.lactate_hr, "bpm")]])}
    ${section("Training impact", [["Primary benefit", s.primary_benefit && esc(s.primary_benefit)], ["Aerobic", s.aerobic_te != null && r1(s.aerobic_te)], ["Anaerobic", s.anaerobic_te != null && r1(s.anaerobic_te)], ["Training load", s.training_load != null && r0(s.training_load)], ["VO2 max", s.vo2max != null && r1(s.vo2max)], ["Recovery time", u(s.recovery_time && s.recovery_time / 60, "h")]].map(([k, v]) => [k, v === false ? null : v]))}
    ${section("Power", [["Avg power", u(s.avg_power, "W")], ["Max power", u(s.max_power, "W")], ["Normalized power", u(s.np, "W")], ["Critical power (est.)", u(a.power_zones?.critical_power, "W")]])}
    ${section(run ? "Running dynamics" : "Cadence", [["Avg cadence", u(s.avg_cad, run ? "spm" : "rpm")], ["Max cadence", u(s.max_cad, run ? "spm" : "rpm")], ["Avg stride length", u(s.avg_stride, "m", (v) => (+v).toFixed(2))], ["Avg vertical ratio", u(s.avg_vr, "%", r1)], ["Avg vertical oscillation", u(s.avg_vo, "cm", r1)], ["Avg ground contact time", u(s.avg_gct, "ms")], ["GCT balance", s.avg_gct_balance != null ? `${r1(s.avg_gct_balance)}% L / ${r1(100 - s.avg_gct_balance)}% R` : null], ["Steps", s.steps]])}
    ${section("Elevation", [["Total ascent", u(s.ascent, "m")], ["Total descent", u(s.descent, "m")], ["Min elevation", u(s.min_alt, "m")], ["Max elevation", u(s.max_alt, "m")]])}
    ${section("Nutrition & hydration", [["Resting calories", s.resting_calories], ["Active calories", active], ["Total calories", s.calories], ["Est. sweat loss", u(s.sweat_loss, "ml")]])}
    ${section("Active minutes", [["Moderate", u(s.intensity_moderate, "min")], ["Vigorous", u(s.intensity_vigorous, "min")]])}
    ${section("Energy", [["Net impact", s.bb_impact != null ? (s.bb_impact > 0 ? "+" : "") + s.bb_impact : null], ["Start", s.bb_start], ["End", s.bb_end]])}
    ${section("Conditions", [["Avg temperature", u(s.avg_temp, "°C")], ["Avg respiration", u(s.avg_resp, "brpm", r1)]])}
    ${section("Device", [["Watch", prod && esc(prod)], ["Software", s.device?.software]])}
  </div>`;
}

function tabLaps(el, a) {
  const s = a.summary, run = isRun(s.sport);
  const laps = a.laps;
  if (!laps.length) { el.innerHTML = `<p class="muted">No laps recorded.</p>`; return; }
  const full = laps.filter((l) => l.dist && l.dist > 0.9 * Math.max(...laps.map((x) => x.dist || 0)));
  const speeds = full.map((l) => l.speed).filter(Boolean);
  const fastest = Math.max(...speeds), slowest = Math.min(...speeds);
  const maxSpeed = Math.max(...laps.map((l) => l.speed || 0));
  const has = (k) => laps.some((l) => l[k] != null);
  el.innerHTML = `<div class="laps-wrap"><table class="laps">
    <thead><tr><th>Lap</th><th>Time</th><th>km</th><th>${run ? "Pace" : "Speed"}</th><th></th>
      ${has("hr") ? "<th>HR</th>" : ""}${has("cad") ? `<th>${run ? "Cad" : "Cad"}</th>` : ""}${has("power") ? "<th>Power</th>" : ""}${has("ascent") ? "<th>Ascent</th>" : ""}
    </tr></thead>
    <tbody>${laps.map((l, i) => {
      const cls = full.includes(l) && full.length > 2 ? (l.speed === fastest ? "fast" : l.speed === slowest ? "slow" : "") : "";
      return `<tr><td>${i + 1}</td><td>${fmtDur(l.time, true)}</td><td>${km(l.dist)}</td>
        <td class="${cls}">${run ? fmtPace(l.speed) : r1(l.speed * 3.6)}</td>
        <td class="bar"><i style="width:${((l.speed || 0) / maxSpeed) * 100}%"></i></td>
        ${has("hr") ? `<td>${r0(l.hr)}</td>` : ""}${has("cad") ? `<td>${r0(l.cad)}</td>` : ""}${has("power") ? `<td>${r0(l.power)}</td>` : ""}${has("ascent") ? `<td>${r0(l.ascent)}</td>` : ""}</tr>`;
    }).join("")}
    <tr class="total"><td>Total</td><td>${fmtDur(s.timer_time, true)}</td><td>${km(s.distance)}</td><td>${run ? fmtPace(s.avg_speed) : r1(s.avg_speed * 3.6)}</td><td></td>
      ${has("hr") ? `<td>${r0(s.avg_hr)}</td>` : ""}${has("cad") ? `<td>${r0(s.avg_cad)}</td>` : ""}${has("power") ? `<td>${r0(s.avg_power)}</td>` : ""}${has("ascent") ? `<td>${r0(s.ascent)}</td>` : ""}</tr>
    </tbody></table></div>`;
}

/* ------------------------------------------------------------ charts */
// Garmin's running-dynamics colour bands (purple best -> red)
const BANDS = {
  cad: { cuts: [153, 164, 174, 184], dir: 1 },          // higher is "better"
  gct: { cuts: [218, 249, 278, 309], dir: -1 },         // lower is better
  vo: { cuts: [6.4, 8.2, 9.8, 11.6], dir: -1 },
  vr: { cuts: [6.1, 7.5, 8.7, 10.2], dir: -1 },
};
const BAND_COLORS = ["#ef4444", "#f5a524", "#2fbf71", "#3d8bfd", "#a855f7"]; // worst..best
const BAND_LABELS = { cad: ["<153", "153–163", "164–173", "174–183", ">183"], gct: [">308", "278–308", "249–277", "218–248", "<218"], vo: [">11.5", "9.8–11.5", "8.2–9.7", "6.4–8.1", "<6.4"], vr: [">10.1", "8.7–10.1", "7.5–8.6", "6.1–7.4", "<6.1"] };
function bandOf(key, v) {
  const b = BANDS[key];
  let i = 0; while (i < b.cuts.length && v >= b.cuts[i]) i++;
  return b.dir === 1 ? i : 4 - i;
}

function tabCharts(el, a) {
  const st = a.streams, s = a.summary, run = isRun(s.sport);
  let mode = "time";
  el.innerHTML = `<div class="seg"><button data-x="time" class="active">Time</button><button data-x="dist">Distance</button></div><div id="charts"></div><div id="zones"></div>`;
  el.querySelectorAll("[data-x]").forEach((b) => b.addEventListener("click", () => {
    mode = b.dataset.x; el.querySelectorAll("[data-x]").forEach((x) => x.classList.toggle("active", x === b)); draw();
  }));
  zones($("#zones", el), a);
  let plots = [];
  const destroy = () => { plots.forEach((p) => p.destroy()); plots = []; };
  tabCleanup.push(destroy);
  const ro = new ResizeObserver(() => { const w = $("#charts", el)?.clientWidth; plots.forEach((p) => p.setSize({ width: w - 20, height: p.height })); });
  ro.observe($("#charts", el)); tabCleanup.push(() => ro.disconnect());

  function xs() {
    if (mode === "time") return st.t;
    let last = 0;
    return (st.dist || st.t.map(() => null)).map((d) => (last = d != null ? d / 1000 : last));
  }
  function draw() {
    destroy();
    const box = $("#charts", el); box.innerHTML = "";
    const x = xs();
    const W = box.clientWidth - 20;
    const sync = uPlot.sync("act");
    const xFmt = mode === "time" ? (v) => fmtDur(Math.round(v)) : (v) => v.toFixed(2) + " km";

    function add({ key, title, data, color, fmt, unit, avg, max, best, fill = true, invert = false, range, dots = null, height = 170, step = false }) {
      if (!data || !data.some((v) => v != null)) return;
      const card = document.createElement("section");
      card.className = "chart-card";
      const vals = [];
      if (avg != null) vals.push(`<span><b>${fmt(avg)}</b>${unit} avg</span>`);
      if (best != null) vals.push(`<span><b>${fmt(best)}</b>${unit} best</span>`);
      if (max != null) vals.push(`<span><b>${fmt(max)}</b>${unit} max</span>`);
      card.innerHTML = `<header><h4>${title}</h4><div class="vals">${vals.join("")}<span class="hover"></span></div></header>`;
      if (dots) card.innerHTML += `<div class="dots-legend">${BAND_LABELS[dots].map((l, i) => `<span><i style="background:${BAND_COLORS[i]}"></i>${l}</span>`).join("")}</div>`;
      const target = document.createElement("div");
      card.append(target); box.append(card);
      const hoverEl = card.querySelector(".hover");
      const lo = range ? range[0] : quantile(data, 0.01), hi = range ? range[1] : quantile(data, 0.995);
      const padv = (hi - lo) * 0.08 || 1;
      const series = [{ value: (u, v) => xFmt(v) }];
      const dataset = [x];
      if (dots) {
        for (let bi = 0; bi < 5; bi++) {
          dataset.push(data.map((v) => (v != null && bandOf(dots, v) === bi ? v : null)));
          series.push({ stroke: BAND_COLORS[bi], width: 0, paths: () => null, points: { show: true, size: 4, width: 0, fill: BAND_COLORS[bi] } });
        }
      } else {
        dataset.push(data);
        series.push({
          stroke: color, width: 1.5,
          fill: fill ? color + "55" : undefined,
          fillTo: invert ? (u) => u.scales.y.max : undefined,
          paths: step ? uPlot.paths.stepped({ align: 1 }) : undefined,
          points: { show: false },
        });
      }
      const opts = {
        width: W, height,
        cursor: { sync: { key: sync.key, setSeries: false }, points: { show: !dots, size: 7, fill: color }, drag: { x: false, y: false } },
        legend: { show: false },
        scales: { x: { time: false }, y: { range: [lo - padv, hi + padv], dir: invert ? -1 : 1 } },
        axes: [
          { stroke: cv("--muted"), grid: { show: false }, ticks: { stroke: cv("--grid") }, values: (u, t) => t.map(xFmt), font: "11px system-ui" },
          { stroke: cv("--muted"), grid: { stroke: cv("--grid"), width: 1 }, ticks: { show: false }, values: (u, t) => t.map((v) => fmt(v)), size: 52, font: "11px system-ui" },
        ],
        series,
        hooks: {
          setCursor: [(u) => {
            const i = u.cursor.idx;
            if (i == null) { hoverEl.innerHTML = ""; mapHover(null); return; }
            const v = data[i];
            hoverEl.innerHTML = v == null ? "" : `<b>${fmt(v)}</b>${unit} @ ${xFmt(x[i])}`;
            mapHover(i);
          }],
        },
      };
      const p = new uPlot(opts, dataset, target);
      sync.sub(p);
      plots.push(p);
    }

    if (st.speed) {
      const sp = smooth(st.speed, 6);
      if (run) {
        const pace = sp.map((v) => (v && v > 0.8 ? 1000 / v : null));
        add({ key: "pace", title: "Pace", data: pace, color: "#3d8bfd", fmt: fmtPaceSec, unit: "/km", avg: paceSec(s.avg_speed), best: paceSec(s.max_speed), invert: true });
      } else {
        add({ key: "speed", title: "Speed", data: sp.map((v) => v && v * 3.6), color: "#3d8bfd", fmt: (v) => v.toFixed(1), unit: " km/h", avg: s.avg_speed * 3.6, max: s.max_speed && s.max_speed * 3.6 });
      }
    }
    add({ key: "hr", title: "Heart rate", data: st.hr, color: "#ff4d4f", fmt: (v) => Math.round(v), unit: " bpm", avg: s.avg_hr, max: s.max_hr });
    add({ key: "alt", title: "Elevation", data: st.alt && smooth(st.alt, 3), color: "#2fbf71", fmt: (v) => Math.round(v), unit: " m", range: st.alt && [Math.min(...st.alt.filter((v) => v != null)), Math.max(...st.alt.filter((v) => v != null))] });
    add({ key: "power", title: "Power", data: st.power && smooth(st.power, 3), color: "#d84ee8", fmt: (v) => Math.round(v), unit: " W", avg: s.avg_power, max: s.max_power });
    if (run) {
      add({ key: "cad", title: "Cadence", data: st.cad, dots: "cad", fmt: (v) => Math.round(v), unit: " spm", avg: s.avg_cad, max: s.max_cad, range: [quantile(st.cad || [], 0.02) - 10, (quantile(st.cad || [], 0.99) || 0) + 10] });
      add({ key: "stride", title: "Stride length", data: st.stride, color: "#3d8bfd", fmt: (v) => v.toFixed(2), unit: " m", avg: s.avg_stride, fill: false });
      add({ key: "vr", title: "Vertical ratio", data: st.vr, dots: "vr", fmt: (v) => v.toFixed(1), unit: " %", avg: s.avg_vr });
      add({ key: "vo", title: "Vertical oscillation", data: st.vo, dots: "vo", fmt: (v) => v.toFixed(1), unit: " cm", avg: s.avg_vo });
      add({ key: "gct", title: "Ground contact time", data: st.gct, dots: "gct", fmt: (v) => Math.round(v), unit: " ms", avg: s.avg_gct });
    } else {
      add({ key: "cad", title: "Cadence", data: st.cad, color: "#f5a524", fmt: (v) => Math.round(v), unit: " rpm", avg: s.avg_cad, fill: false });
    }
    add({ key: "temp", title: "Temperature", data: st.temp, color: "#f5a524", fmt: (v) => Math.round(v), unit: " °C", fill: false });
    add({ key: "resp", title: "Respiration", data: st.resp, color: "#22d3ee", fmt: (v) => Math.round(v), unit: " brpm", fill: false });

    // run / walk strip
    if (a.run_walk && a.run_walk.segments.length) {
      const segs = a.run_walk.segments, total = st.t[st.t.length - 1] || 1;
      const col = { run: "#3d8bfd", walk: "#2fbf71", idle: "#f5d77a" };
      const tt = a.run_walk.totals;
      const c = document.createElement("section");
      c.className = "chart-card";
      c.innerHTML = `<header><h4>Run / walk</h4><div class="vals"><span><b>${fmtDur(tt.run)}</b> run</span><span><b>${fmtDur(tt.walk)}</b> walk</span><span><b>${fmtDur(tt.idle)}</b> idle</span></div></header>
        <div class="rw">${segs.map(([a0, a1, k]) => `<i style="width:${((a1 - a0) / total) * 100}%;background:${col[k]}" title="${k}"></i>`).join("")}</div>
        <div class="dots-legend"><span><i style="background:${col.run}"></i>Run</span><span><i style="background:${col.walk}"></i>Walk</span><span><i style="background:${col.idle}"></i>Idle</span></div>`;
      box.append(c);
    }
  }
  function mapHover() { /* map lives on the Overview tab */ }
  draw();
}

function zones(el, a) {
  let html = "";
  const zcol = ["var(--z1)", "var(--z2)", "var(--z3)", "var(--z4)", "var(--z5)"];
  const block = (title, z, labels, note = "") => {
    const total = z.time.reduce((x, y) => x + y, 0) || 1;
    return `<section class="chart-card zones"><header><h4>${title}</h4></header>${note}
      ${[4, 3, 2, 1, 0].map((i) => `<div class="z"><div><div class="name">Zone ${i + 1}<small>${labels[i]} · ${z.names[i]}</small></div>
        <div class="track"><i style="width:${(z.time[i] / total) * 100}%;background:${zcol[i]}"></i></div></div>
        <div class="t">${fmtDur(z.time[i])}</div><div class="p">${Math.round((z.time[i] / total) * 100)}%</div></div>`).join("")}</section>`;
  };
  if (a.hr_zones) {
    const b = a.hr_zones.bounds;
    const lbl = [`${b[0]}–${b[1] - 1} bpm`, `${b[1]}–${b[2] - 1} bpm`, `${b[2]}–${b[3] - 1} bpm`, `${b[3]}–${b[4] - 1} bpm`, `> ${b[4] - 1} bpm`];
    html += block("Time in heart rate zones", a.hr_zones, lbl);
  }
  if (a.power_zones) {
    const b = a.power_zones.bounds;
    const lbl = [`< ${b[0]} W`, `${b[0]}–${b[1] - 1} W`, `${b[1]}–${b[2] - 1} W`, `${b[2]}–${b[3] - 1} W`, `≥ ${b[3]} W`];
    const note = `<div class="zone-note">Based on your critical power of <input id="cp" type="number" min="100" max="700" value="${a.power_zones.critical_power}"> W
      (estimated from how your power rises with heart rate, up to your threshold heart rate; change it if you know better).</div>`;
    html += block("Time in power zones", a.power_zones, lbl, note);
  }
  el.innerHTML = html;
  $("#cp", el)?.addEventListener("change", async (e) => {
    await api("/api/settings", { method: "PUT", headers: { "content-type": "application/json" }, body: JSON.stringify({ critical_power: +e.target.value || null }) });
    ACT = await api(`/api/activities/${ACT.id}`);
    zones(el, ACT); toast("Power zones updated");
  });
}

/* ------------------------------------------------------------ records */
async function showRecords() {
  const M = await api("/api/milestones");
  document.title = "Records · PulseMatrix";
  const dateOf = (v) => (v ? new Date(typeof v === "number" ? v * 1000 : v + "T12:00").toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric" }) : "");
  const tile = (lbl, val, sub, href, isNew) => `<${href ? `a href="${href}" data-link` : "div"} class="rtile${isNew ? " new" : ""}">
      <span class="lbl">${esc(lbl)}${isNew ? `<span class="newtag">NEW</span>` : ""}</span><b>${val}</b><span class="ts">${sub}</span></${href ? "a" : "div"}>`;
  const H = [...M.health, ...M.consistency].map((r) => tile(r.label, esc(r.value),
    r.since ? `since ${dateOf(r.day)}` : r.week ? `week of ${dateOf(r.day)}` : dateOf(r.day), r.key === "steps" || r.key === "sleep" || r.key === "rhr" ? `/health?day=${r.day}` : null));
  const run = M.running.filter((r) => r.key !== "longest").map((r) => tile(r.label, fmtDur(r.top[0].time),
    `${fmtPaceSec(r.top[0].time / (r.metres / 1000))} /km · ${dateOf(r.top[0].start)}`, `/activity/${r.top[0].id}`, r.top[0].start > Date.now() / 1000 - 7 * 86400)).join("");
  const sports = M.sports.map((sp) => {
    const L = sp.longest, T = sp.duration;
    return [L ? tile(`Longest ${sp.name.toLowerCase()}`, `${km(L.distance, sp.sport === "swimming" ? 2 : 1)}<small> km</small>`, dateOf(L.start), `/activity/${L.id}`, L.start > Date.now() / 1000 - 7 * 86400) : "",
      T ? tile(`Longest ${sp.name.toLowerCase()} · time`, fmtDur(T.timer_time), dateOf(T.start), `/activity/${T.id}`) : ""].join("");
  }).join("");
  const totals = M.sports.map((sp) => `<div class="row"><span>${sp.name}</span><span>${sp.count} × · ${Math.round(sp.distance / 1000).toLocaleString("en-GB")} km · ${Math.round(sp.time / 3600)} h</span></div>`).join("");
  const str = M.strength.map((e) => `<a class="strow" href="/strength/exercise/${encodeURIComponent(e.title)}" data-link>
      <span>${esc(e.title)}${e.new ? ` <span class="newtag" style="font-family:var(--mono);font-size:9.5px;letter-spacing:.14em;color:var(--accent)">NEW</span>` : ""}<br><small>${dateOf(e.e1rm_t)}</small></span>
      <span><b>${e.weight ?? "–"}</b><small> kg × ${e.reps ?? "–"}</small></span><span><b>${e.e1rm}</b><small> e1RM</small></span></a>`).join("");
  const ms = M.milestones;
  view.innerHTML = `<h1>Records</h1><p class="muted">Your bests across everything PulseMatrix knows about you.</p>
    ${ms.next.length || ms.done.length ? `<h2 class="sechead">Milestones</h2><section class="section">
      ${ms.next.map((m) => `<div class="mstone"><b>${esc(m.label)}</b><span class="ts">${esc(m.left)}</span><div class="gbar"><i style="width:${Math.round(m.progress * 100)}%"></i></div></div>`).join("")}
      ${ms.done.map((m) => `<div class="mstone"><span>${esc(m.label)}${m.new ? ` <span style="font-family:var(--mono);font-size:9.5px;letter-spacing:.14em;color:var(--accent)">NEW</span>` : ""}</span><span class="ts">${dateOf(m.day)}</span></div>`).join("")}</section>` : ""}
    ${str ? `<h2 class="sechead">Strength <a href="/strength" data-link>All exercises</a></h2><section class="section">${str}</section>` : ""}
    ${run ? `<h2 class="sechead">Running</h2><div class="recgrid">${run}</div>` : ""}
    ${sports ? `<h2 class="sechead">Longest</h2><div class="recgrid">${sports}</div>` : ""}
    <h2 class="sechead">Health &amp; consistency</h2><div class="recgrid">${H.join("")}</div>
    ${totals ? `<h2 class="sechead">All-time totals</h2><section class="section">${totals}</section>` : ""}`;
}

/* ------------------------------------------------------------ nutrition (MacroMatrix) */
async function showNutrition() {
  const N = await api("/api/nutrition?days=7");
  document.title = "Nutrition · PulseMatrix";
  const days = N.days, T = days[days.length - 1];
  const fmtK = (v) => (v == null ? "–" : Math.round(v).toLocaleString("en-GB"));
  const dname = (iso) => (iso === T.day ? "Today" : new Date(iso + "T12:00").toLocaleDateString("en-GB", { weekday: "short", day: "numeric", month: "short" }));
  const f = T.food, burn = T.calories;
  // today: what you ate so far against what you burned so far
  const today = f
    ? `<section class="section ntoday">
        <div class="nrow"><div><span class="lbl">Eaten</span><b>${fmtK(f.kcal)}<small>kcal</small></b></div>
          <div><span class="lbl">Burned so far</span><b>${fmtK(burn?.total)}<small>kcal</small></b></div></div>
        <div class="macro big"><i style="flex:${f.protein * 4}"></i><i style="flex:${f.carbs * 4}"></i><i style="flex:${f.fat * 9}"></i></div>
        <div class="nmac"><span><b>${f.protein} g</b> protein</span><span><b>${f.carbs} g</b> carbs</span><span><b>${f.fat} g</b> fat</span></div></section>`
    : `<section class="section ntoday"><div class="fempty" style="padding:22px 16px"><b>Nothing logged today</b>
        <span>${burn?.total ? `You burned ${fmtK(burn.total)} kcal so far. ` : ""}Log your meals in your food app and they show up here.</span></div></section>`;
  // the last 7 days: one row per day you actually logged
  const rows = days.slice(0, -1).reverse().filter((d) => d.food);
  const week = rows.length
    ? `<h2 class="sechead">Last 7 days</h2><section class="section">${rows.map((d) => {
        const b = d.calories?.complete ? d.calories.total : null, partial = d.food.kcal < 1200;
        return `<div class="row"><span>${dname(d.day)}${partial ? ` <small class="muted">· partly logged</small>` : ""}</span>
          <span>${fmtK(d.food.kcal)} eaten${b ? ` · ${fmtK(b)} burned` : ""}</span></div>`;
      }).join("")}</section>`
    : `<p class="muted small" style="margin:16px 4px">No meals logged in the last 7 days.</p>`;
  const wts = days.filter((d) => d.weight != null);
  const w = wts.length ? `<h2 class="sechead">Weight</h2><section class="section"><div class="row"><span>${dname(wts[wts.length - 1].day)}</span><span>${(+wts[wts.length - 1].weight).toFixed(1)} kg</span></div>
      ${wts.length > 1 ? `<div class="row"><span>Change this week</span><span>${(wts[wts.length - 1].weight - wts[0].weight > 0 ? "+" : "")}${(wts[wts.length - 1].weight - wts[0].weight).toFixed(1)} kg</span></div>` : ""}</section>` : "";
  view.innerHTML = `<a class="back" href="/" data-link>‹ Today</a><h1>Nutrition</h1><p class="muted">From your food app, next to what your watch says you burn.</p>
    ${!N.connected ? `<section class="section"><p style="padding:0 16px">Connect MacroMatrix or Health Connect in <a href="/settings#mm" data-link>Settings</a> to see this page.</p></section>` : ""}
    ${N.expired ? `<section class="section"><p style="padding:0 16px">Your MacroMatrix sign-in expired. <a href="/settings#mm" data-link>Sign in again</a>.</p></section>` : ""}
    ${N.connected ? today + week + w : ""}`;
}

/* ------------------------------------------------------------ import */
async function showSettings() {
  document.title = "Settings · PulseMatrix";
  const [P, ST] = await Promise.all([api("/api/profile"), api("/api/settings")]);
  const p = P.saved, w = P.from_watch, cur = P.profile;
  const bd = p.birth_year ? `${p.birth_year}-${pad(p.birth_month || 1)}-${pad(p.birth_day || 1)}` : "";
  const wbd = w.birth_year ? `${w.birth_year}-${pad(w.birth_month || 1)}-${pad(w.birth_day || 1)}` : "";
  const hv = ST.saved;
  const field = (id, label, val, ph, unit, extra = "") => `<label class="field"><span>${label}</span><span class="inp"><input id="${id}" ${extra} value="${esc(val ?? "")}" placeholder="${esc(ph ?? "")}">${unit ? `<em>${unit}</em>` : ""}</span></label>`;
  view.innerHTML = `<h1>Settings</h1>
    ${window.PulseApp ? watchSection() : ""}
    <section class="section"><h3>Profile</h3>
      <p class="muted small">Used for heart-rate zones, training load, VO2 max and fitness age. Empty fields use what your watch says (shown in grey).</p>
      <div class="form">
        <label class="field"><span>Sex</span><span class="inp"><select id="sex"><option value="">${w.sex ? `From watch (${w.sex})` : "—"}</option><option value="male" ${p.sex === "male" ? "selected" : ""}>Male</option><option value="female" ${p.sex === "female" ? "selected" : ""}>Female</option></select></span></label>
        ${field("bd", "Birth date", bd, wbd, "", 'type="date"')}
        ${field("height", "Height", p.height ? Math.round(p.height * 100) : "", w.height ? Math.round(w.height * 100) : "", "cm", 'inputmode="decimal"')}
        ${field("weight", "Weight", p.weight, w.weight, "kg", 'inputmode="decimal"')}
        ${field("max_hr", "Max heart rate", p.max_hr, w.max_hr, "bpm", 'inputmode="numeric"')}
        ${field("rest_hr", "Resting heart rate", p.rest_hr, w.rest_hr, "bpm", 'inputmode="numeric"')}
      </div>
      <p><button class="btn primary" id="psave">Save</button> <span class="muted small" id="pmsg"></span></p>
      <p class="muted small">Your watch uses a max heart rate of ${cur.max_hr ?? "–"} bpm. If you have seen a higher heart rate in a hard effort, enter that: zones and load get more accurate.</p></section>

    <section class="section" id="look"><h3>Appearance</h3>
      <div style="padding:0 16px 14px;display:flex;gap:12px;align-items:center;flex-wrap:wrap">
        <div class="seg3" id="theme">${[["dark", "Dark"], ["light", "Light"], ["auto", "Like my phone"]].map(([k, l]) => `<button data-t="${k}" class="${(localStorage.getItem("pulse-theme") || "dark") === k ? "on" : ""}">${l}</button>`).join("")}</div></div></section>

    <h2 class="sechead">Connectors</h2>
    <p class="muted small" style="margin:-6px 0 12px">Optional: link other apps you already use. Nothing is shared unless you connect it here, and every connector only reads.</p>
    <section class="section" id="hevy"><h3>Hevy <small class="muted">strength workouts</small></h3>
      ${hv.hevy_api_key ? `<p>Connected (key ${esc(hv.hevy_api_key)}). New workouts are fetched every 15 minutes.</p>
        <p><button class="btn" id="hsync2">Sync now</button> <button class="btn" id="hoff">Disconnect</button></p>`
      : `<p class="muted small">Log your workouts in Hevy as usual; PulseMatrix reads them (read-only) and joins them with the heart rate from your watch.</p>
        <ol class="steps"><li>On <b>hevy.com</b> (Hevy Pro): Settings → <b>Developer</b> → copy your API key.</li><li>Paste it here. It stays on your server and is never shown again.</li></ol>
        <div class="form one">${field("hkey", "API key", "", "xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx", "", 'autocomplete="off" spellcheck="false"')}</div>
        <p><button class="btn primary" id="hcon">Connect</button> <span class="muted small" id="hmsg"></span></p>
        <p class="muted small">No Hevy Pro? In the Hevy app: Profile → Settings → <b>Export &amp; import data</b> → Export workouts, then drop the CSV below.</p>`}
    </section>

    <section class="section" id="mm"><h3>MacroMatrix <small class="muted">food and weight</small></h3>
      ${hv.mm_connected ? `<p>${hv.mm_expired ? "Your sign-in expired: sign in again below." : `Connected as ${esc(hv.mm_email || "")}. Your food diary and weight are read every 10 minutes.`}</p>
        <p><button class="btn" id="mmsync">Sync now</button> <button class="btn" id="mmoff">Disconnect</button></p>` : ""}
      ${!hv.mm_connected || hv.mm_expired ? `<p class="muted small">PulseMatrix reads what you eat and weigh in MacroMatrix and puts it next to what your watch says you burn. Read-only: PulseMatrix never changes anything in MacroMatrix.</p>
        <div class="form">${field("mmemail", "Email", hv.mm_email || "", "you@example.com", "", 'type="email" autocomplete="username"')}
          ${field("mmpass", "Password", "", "", "", 'type="password" autocomplete="current-password"')}</div>
        <p><button class="btn primary" id="mmcon">Connect</button> <span class="muted small" id="mmmsg"></span></p>
        <p class="muted small">Your password is only used to sign in once and is not stored; PulseMatrix keeps the session on your server.</p>` : ""}
    </section>

    <section class="section" id="hc"><h3>Health Connect <small class="muted">food, weight and workouts from other apps</small></h3><div class="cbody" id="hcbody"></div></section>

    <section class="section" id="strava"><h3>Strava <small class="muted">activities</small></h3><div class="cbody" id="stbody"></div></section>

    <section class="section"><h3>Import</h3>
      <p class="muted small">FIT files from your watch, the zip from Garmin's “Export your data”, or a Hevy CSV. Duplicates are skipped.</p>
      <label class="drop" id="drop">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 16V4M6 10l6-6 6 6M4 20h16"/></svg>
        <p><b>Drop files here</b> or tap to choose<br><span class="muted">.fit, .zip or .csv</span></p>
        <input type="file" id="file" multiple accept=".fit,.FIT,.zip,.csv" hidden>
      </label>
      <div id="result"></div>
      <ol class="steps">
        <li><b>Automatically</b>: the PulseMatrix app on your phone sends new watch data after every sync.</li>
        <li><b>From the watch over USB</b>: copy <code>GARMIN/Activity/*.fit</code>.</li>
        <li><b>Your history</b>: drop the whole zip from Garmin's data export here.</li>
      </ol></section>
    <section class="section" id="export"><h3>Export your data</h3>
      <p class="muted small" style="padding:0 16px">Everything PulseMatrix has from your watch in one zip: the original FIT files (Strava, Garmin Connect, Runalyze and most other apps read them), CSV tables of your activities, days, measurements and strength sets, and a full copy of the database. Passwords and connection keys are left out.</p>
      <div style="padding:0 16px 14px">${window.PulseApp?.exportData ? `<button class="btn" id="expall">Export all data</button>` : `<a class="btn" href="/api/export" download>Export all data</a>`}
        <span class="muted small" id="expmsg"></span></div></section>
    <section class="section"><h3>Offline</h3>
      <p class="muted small" style="padding:0 16px">PulseMatrix keeps a copy of your workouts, exercises and recent activities on this device, so you can look at them without a connection. It refreshes by itself every few hours.</p>
      <div style="padding:0 16px 14px;display:flex;gap:12px;align-items:center;flex-wrap:wrap"><button class="btn" id="offnow">Save now</button>
        <span class="muted small" id="offinfo">${hasCopy() ? `${localStorage.getItem("pulse-offline-count") || 0} pages saved${+localStorage.getItem("pulse-offline-at") ? ` · ${new Date(+localStorage.getItem("pulse-offline-at")).toLocaleString("en-GB", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" })}` : ""}` : IS_APP ? "Not needed: your data is stored on this phone." : "Not available: open PulseMatrix over https with a trusted certificate (or install it as an app)."}</span></div></section>
    <p class="muted small"><a href="/records" data-link>Records &amp; milestones</a> · <a href="/nutrition" data-link>Nutrition</a></p>
    ${accountSection()}
    <section class="section" id="about"><h3>About</h3>
      <p>PulseMatrix keeps your watch data on your own phone or your own server. No cloud account, no tracking: it collects nothing and has no servers of its own.</p>
      <p class="muted small">Free software under the GNU Affero General Public License v3.0. The Android app is built on <b>Gadgetbridge</b> (AGPL-3.0), which does the talking to your watch. Also inside: fitdecode (MIT), FastAPI (MIT), Leaflet (BSD-2), uPlot (MIT), the Geist font (OFL) and map data © OpenStreetMap contributors (ODbL).</p>
      <p class="muted small">Garmin, Huawei, Hevy and other names belong to their owners; PulseMatrix is not affiliated with them. Numbers such as readiness, load and VO2 max estimates are for training, not medical advice.</p>
    </section>`;

  $("#expall")?.addEventListener("click", () => window.PulseApp.exportData());
  $("#wsync")?.addEventListener("click", () => { window.PulseApp.syncNow(); toast("Syncing your watch · the data follows in about a minute"); });
  $("#wopen")?.addEventListener("click", () => window.PulseApp.openWatch());
  $("#wmode")?.addEventListener("click", () => window.PulseApp.changeStorage());
  $("#bexp")?.addEventListener("click", () => window.PulseApp.exportBackup());
  $("#bimp")?.addEventListener("click", () => window.PulseApp.restoreBackup());
  view.querySelectorAll("#theme button").forEach((b) => b.addEventListener("click", () => {
    localStorage.setItem("pulse-theme", b.dataset.t);
    applyTheme();
    view.querySelectorAll("#theme button").forEach((x) => x.classList.toggle("on", x === b));
  }));
  $("#mmcon")?.addEventListener("click", async (e) => {
    e.target.disabled = true; $("#mmmsg").textContent = "Signing in…";
    const r = await fetch("/api/macromatrix", { method: "PUT", headers: { "content-type": "application/json" },
      body: JSON.stringify({ email: $("#mmemail").value.trim(), password: $("#mmpass").value }) });
    const j = await r.json().catch(() => ({}));
    $("#mmpass").value = "";
    if (r.ok) { toast(`MacroMatrix connected · ${j.diary} diary entries`); go("/nutrition"); }
    else { $("#mmmsg").textContent = j.detail || "Failed"; e.target.disabled = false; }
  });
  $("#mmsync")?.addEventListener("click", async () => { try { const r = await api("/api/macromatrix/sync", { method: "POST" }); toast(r.diary || r.biometrics ? `${r.diary} food entries, ${r.biometrics} measurements updated` : "Up to date"); } catch { toast("Sync failed: sign in again"); route(); } });
  $("#mmoff")?.addEventListener("click", async () => { if (!confirm("Disconnect MacroMatrix? PulseMatrix forgets the copied diary.")) return; await api("/api/macromatrix", { method: "DELETE" }); route(); });

  wireAccount();
  wireHealthConnect();
  wireStrava();
  $("#psave").addEventListener("click", async (e) => {
    const v = (id) => $("#" + id).value.trim();
    const [y, m, d] = v("bd") ? v("bd").split("-").map(Number) : [];
    const body = { sex: v("sex"), birth_year: y, birth_month: m, birth_day: d, height: v("height") ? +v("height").replace(",", ".") : "",
      weight: v("weight") ? +v("weight").replace(",", ".") : "", max_hr: v("max_hr"), rest_hr: v("rest_hr") };
    e.target.disabled = true; $("#pmsg").textContent = "Saving and recalculating…";
    try { const r = await api("/api/profile", { method: "PUT", headers: { "content-type": "application/json" }, body: JSON.stringify(body) });
      $("#pmsg").textContent = `Saved · ${r.recomputed} activities recalculated`; }
    catch (err) { $("#pmsg").textContent = "Could not save: " + err.message; }
    e.target.disabled = false;
  });
  $("#hcon")?.addEventListener("click", async (e) => {
    e.target.disabled = true; $("#hmsg").textContent = "Checking with Hevy…";
    const r = await fetch("/api/hevy", { method: "PUT", headers: { "content-type": "application/json" }, body: JSON.stringify({ key: $("#hkey").value.trim() }) });
    const j = await r.json().catch(() => ({}));
    if (r.ok) { toast(`Hevy connected · ${j.workouts} workouts`); go("/strength"); }
    else { $("#hmsg").textContent = j.detail || "Failed"; e.target.disabled = false; }
  });
  $("#hsync2")?.addEventListener("click", async () => { try { const r = await api("/api/hevy/sync", { method: "POST" }); toast(r.workouts ? `${r.workouts} workout(s) updated` : "Up to date"); } catch { toast("Sync failed"); } });
  $("#hoff")?.addEventListener("click", async () => { if (!confirm("Disconnect Hevy? Imported workouts stay.")) return; await api("/api/hevy", { method: "DELETE" }); route(); });

  const drop = $("#drop"), input = $("#file");
  const send = async (files) => {
    if (!files.length) return;
    $("#result").innerHTML = `<p class="muted">Importing ${files.length} file(s)…</p>`;
    const fd = new FormData();
    [...files].forEach((f) => fd.append("files", f));
    try {
      const r = await api("/api/upload", { method: "POST", body: fd });
      $("#result").innerHTML = `<div class="section" style="margin-top:14px">
        <div class="row"><span>New activities</span><span>${r.added}</span></div>
        ${r.strength != null ? `<div class="row"><span>Hevy workouts</span><span>${r.strength}</span></div>` : ""}
        <div class="row"><span>Already imported</span><span>${r.skipped}</span></div>
        <div class="row"><span>Health files (sleep, stress, HRV…)</span><span>${r.other}</span></div>
        ${r.sleep || r.days ? `<div class="row"><span>Garmin history (nights · days)</span><span>${r.sleep} · ${r.days}</span></div>` : ""}
        ${r.errors.length ? `<div class="row"><span>Problems</span><span>${r.errors.map(esc).join("<br>")}</span></div>` : ""}</div>`;
    } catch (e) { $("#result").innerHTML = `<p>Import failed: ${esc(e.message)}</p>`; }
  };
  input.addEventListener("change", () => send(input.files));
  ["dragenter", "dragover"].forEach((ev) => drop.addEventListener(ev, (e) => { e.preventDefault(); drop.classList.add("over"); }));
  ["dragleave", "drop"].forEach((ev) => drop.addEventListener(ev, (e) => { e.preventDefault(); drop.classList.remove("over"); }));
  drop.addEventListener("drop", (e) => send(e.dataTransfer.files));
  if (location.hash === "#hevy") $("#hevy").scrollIntoView();
  if (location.hash === "#mm") $("#mm").scrollIntoView();
}

/* ------------------------------------------------------------ calendar */
const SPORT_COL = { running: "#ff3b5c", cycling: "#f5a524", walking: "#2fbf71", hiking: "#2fbf71", swimming: "#22b8f0", strength: "#c05df0" };
async function showCalendar() {
  const q = new URLSearchParams(location.search);
  const now = new Date();
  const month = q.get("month") || `${now.getFullYear()}-${pad(now.getMonth() + 1)}`;
  const C = await api(`/api/calendar/${month}`);
  const [y, m] = month.split("-").map(Number);
  const shift = (n) => { const d = new Date(y, m - 1 + n, 1); return `${d.getFullYear()}-${pad(d.getMonth() + 1)}`; };
  const isFuture = shift(1) > `${now.getFullYear()}-${pad(now.getMonth() + 1)}`;
  const todayIso = `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())}`;
  document.title = "Calendar · PulseMatrix";
  const cells = [];
  for (let i = 0; i < C.first_weekday; i++) cells.push(`<div class="cday empty"></div>`);
  for (let d = 1; d <= C.days_in_month; d++) {
    const iso = `${month}-${pad(d)}`;
    const list = C.days[iso] || [];
    cells.push(`<div class="cday ${iso === todayIso ? "today" : ""} ${list.length ? "has" : ""}"><span class="dn">${d}</span>
      ${list.map((a) => { const kind = a.strength || a.sub_sport === "strength_training" ? "strength" : a.sport;
        const what = a.distance ? `${km(a.distance, 1)} km` : a.strength ? `${a.strength.sets} sets` : hhmm(a.timer_time);
        return `<a href="/activity/${encodeURIComponent(a.id)}" data-link class="cev" style="--c:${SPORT_COL[kind] || "#9aa3b2"}" title="${esc(a.title || defaultTitle(a))}"><i>${sportIcon(a.sport === "training" ? "training" : a.sport)}</i><span>${esc(what)}</span></a>`; }).join("")}</div>`);
  }
  const T = C.totals;
  const tot = Object.entries(T).sort((a, b) => b[1].count - a[1].count).map(([k, t]) => `<div class="hcard"><span class="lbl" style="color:${SPORT_COL[k] || "inherit"}">${k === "strength" ? "Strength" : SPORT[k] || k}</span>
      <b>${t.count}<small> ×</small></b><small>${t.distance ? `${km(t.distance, 1)} km · ` : ""}${hhmm(t.time)} h${t.volume ? ` · ${tonnes(t.volume)}` : ""}</small></div>`).join("");
  const title = new Date(y, m - 1, 1).toLocaleDateString("en-GB", { month: "long", year: "numeric" });
  view.innerHTML = `
    ${viewToggle("calendar")}
    <div class="daynav">
      <a class="btn icon" href="/calendar?month=${shift(-1)}" data-link aria-label="Previous month">‹</a>
      <div><h1>${title}</h1><div class="muted">${C.active_days} active day${C.active_days === 1 ? "" : "s"}</div></div>
      ${isFuture ? `<span class="btn icon disabled">›</span>` : `<a class="btn icon" href="/calendar?month=${shift(1)}" data-link aria-label="Next month">›</a>`}
    </div>
    <div class="cal"><div class="cwd">${["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"].map((d) => `<span>${d}</span>`).join("")}</div>
      <div class="cgrid">${cells.join("")}</div></div>
    ${tot ? `<h2>This month</h2><div class="hgrid">${tot}</div>` : `<p class="muted">No activities this month.</p>`}`;
}

if (IS_APP) navigator.serviceWorker?.getRegistrations?.().then((rs) => rs.forEach((r) => r.unregister())).catch(() => {});
else if ("serviceWorker" in navigator && location.protocol === "https:") navigator.serviceWorker.register("/sw.js").catch(() => {});
topStatus();
NET.devices = appDevices();
renderStatus();
route();
checkStatus();
pollSoon(20000);

/* ------------------------------------------------------------ live: new activity arrives */
// The watch → Gadgetbridge → Syncthing → PulseMatrix chain takes ~30 s after you save a workout.
// Keep an eye out while the app is open (and right when it comes back to the foreground).
let LATEST = null;
async function checkNew() {
  if (document.hidden) return;
  let a;
  try { [a] = await api("/api/activities?limit=1"); } catch { return; }
  if (!a) return;
  if (LATEST === null) { LATEST = a.id; return; }
  if (a.id === LATEST) return;
  LATEST = a.id;
  const km = a.distance ? ` · ${(a.distance / 1000).toFixed(2)} km` : "";
  const t = document.createElement("a");
  t.className = "toast new-act"; t.href = `/activity/${encodeURIComponent(a.id)}`; t.setAttribute("data-link", "");
  t.innerHTML = `<b>New activity</b> ${esc(a.title || defaultTitle(a))}${esc(km)} <span class="go">Open →</span>`;
  t.addEventListener("click", () => t.remove());
  document.body.append(t); setTimeout(() => t.remove(), 15000);
}
checkNew();  // remembers the newest activity; checkStatus calls it again when data changes

/* ------------------------------------------------------------ offline copy
   Once every few hours, quietly load the pages you might want without a connection
   (all workouts, exercises, recent activities), so the service worker saves them. */
const appCopy = () => { try { return !!window.PulseApp?.clearOffline && JSON.parse(window.PulseApp.status()).mode === "server"; } catch { return false; } };
const hasCopy = () => !!navigator.serviceWorker?.controller || appCopy();
async function saveForOffline(force = false) {
  if (!hasCopy() || !navigator.onLine || !NET.online) return;
  const last = +localStorage.getItem("pulse-offline-at") || 0;
  if (!force && Date.now() - last < 6 * 3600e3) return;
  localStorage.setItem("pulse-offline-at", String(Date.now()));
  const get = (u) => fetch(u).then((r) => (r.ok ? r.json() : null)).catch(() => null);
  const now = new Date();
  const [acts, S, K] = await Promise.all([get("/api/activities?limit=2000"), get("/api/strength"), get("/api/activities/kinds"),
    get("/api/today"), get("/api/training"), get("/api/records?sport=running")]);
  // the list pages as the Activities screen asks for them (all + every type)
  const urls = [`/api/activities?limit=${LIST_PAGE}`, ...Object.keys(K?.kinds || {}).map((k) => `/api/activities?limit=${LIST_PAGE}&kind=${k}`)];
  for (let i = 0; i < 3; i++) { const d = new Date(now.getFullYear(), now.getMonth() - i, 1); urls.push(`/api/calendar/${d.getFullYear()}-${pad(d.getMonth() + 1)}`); }
  for (const a of acts || []) {
    if (String(a.id).startsWith("hevy:")) urls.push(`/api/strength/workout/${encodeURIComponent(a.id.slice(5))}`);
  }
  (acts || []).filter((a) => !String(a.id).startsWith("hevy:")).slice(0, 40).forEach((a) => urls.push(`/api/activities/${a.id}`));
  for (const e of S?.exercises || []) urls.push(`/api/strength/exercise?title=${encodeURIComponent(e.title)}`);
  // a few at a time, so it never gets in the way
  let i = 0;
  const worker = async () => { while (i < urls.length && navigator.onLine) await get(urls[i++]); };
  await Promise.all([worker(), worker(), worker()]);
  localStorage.setItem("pulse-offline-count", String(urls.length));
}
setTimeout(() => saveForOffline(), 4000);
document.addEventListener("click", async (e) => {
  if (e.target.id !== "offnow") return;
  e.target.disabled = true; $("#offinfo").textContent = "Saving…";
  await saveForOffline(true);
  $("#offinfo").textContent = `${localStorage.getItem("pulse-offline-count")} pages saved · just now`; e.target.disabled = false;
});
