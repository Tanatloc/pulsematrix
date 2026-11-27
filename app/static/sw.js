// PulseMatrix service worker: installable app + offline copy of your data.
// Network first, but when a saved copy exists the network only gets a moment: on a dead
// connection (airplane mode with the VPN still "up") you see the copy almost at once,
// and the network answer, if it still comes, refreshes the copy for next time.
const SHELL = "pulse-shell-v53";
const DATA = "pulse-data-v1";
const SHELL_FILES = ["/", "/static/style.css", "/static/theme.css", "/static/light.css", "/static/vendor/fonts/Geist-Regular.otf", "/static/vendor/fonts/Geist-SemiBold.otf", "/static/vendor/fonts/Geist-Bold.otf", "/static/vendor/fonts/GeistMono-Regular.otf", "/static/app.js", "/static/today.js", "/static/metric.js", "/static/health.js", "/static/training.js",
  "/static/strength.js", "/static/icon.svg", "/static/icon-192.png", "/static/vendor/leaflet.js", "/static/vendor/leaflet.css",
  "/static/vendor/uPlot.iife.min.js", "/static/vendor/uPlot.min.css"];
const NO_CACHE = ["/api/auth", "/api/upload", "/api/settings", "/api/hevy", "/api/macromatrix", "/api/status", "/api/sync", "/api/strava", "/api/export"];
const LIVE_CHECK = "/api/activities?limit=1";  // exactly: limit=100 is the list, which is worth a copy
const GRACE = 1500;      // ms the network gets when we have a copy (unless the server answered just now: then it is only slow)
let lastAnswer = 0;
const NO_COPY_WAIT = 10000;

self.addEventListener("install", (e) => {
  e.waitUntil(caches.open(SHELL).then((c) => c.addAll(SHELL_FILES.map((u) => new Request(u, { cache: "reload" })))));
  self.skipWaiting();
});
self.addEventListener("activate", (e) => {
  e.waitUntil(caches.keys().then((ks) => Promise.all(ks.filter((k) => k !== SHELL && k !== DATA).map((k) => caches.delete(k)))));
  self.clients.claim();
});

const wait = (ms) => new Promise((r) => setTimeout(() => r(null), ms));

async function markOffline(hit) {
  const h = new Headers(hit.headers);
  h.set("x-pulse-offline", hit.headers.get("x-pulse-saved") || "1");
  return new Response(await hit.blob(), { status: hit.status, headers: h });
}

// fetch, and store a copy when it worked
function network(req, cacheName, stamp, key) {
  // our own files skip the browser's HTTP cache, so an old style.css can never outlive an update
  const own = typeof req !== "string" && new URL(req.url).pathname.startsWith("/static/") && !req.url.includes("/vendor/");
  return (own ? fetch(req, { cache: "no-cache" }) : fetch(req)).then(async (r) => {
    lastAnswer = r.status >= 502 && r.status <= 504 ? 0 : Date.now();
    if (r.ok) {
      const h = new Headers(r.headers);
      if (stamp) h.set("x-pulse-saved", String(Date.now()));
      const copy = new Response(await r.clone().blob(), { status: r.status, headers: h });
      const c = await caches.open(cacheName); await c.put(key || req, copy);
    }
    return r;
  });
}

async function handle(req, { cacheName, stamp, copyKey, cacheFirst }) {
  const copy = await caches.match(copyKey || req, { cacheName });
  const net = network(req, cacheName, stamp, copyKey).catch(() => { lastAnswer = 0; return null; });
  if (copy && cacheFirst) return copy;   // the network answer still refreshes the copy
  if (copy) {
    const r = await Promise.race([net, wait(Date.now() - lastAnswer < 30000 ? NO_COPY_WAIT : GRACE)]);
    if (r && r.ok) return r;
    return stamp ? markOffline(copy) : copy;
  }
  const r = await Promise.race([net, wait(NO_COPY_WAIT)]);
  if (r) return r;
  return stamp ? new Response(JSON.stringify({ detail: "offline" }), { status: 503, headers: { "content-type": "application/json" } })
    : new Response("Offline", { status: 503 });
}

self.addEventListener("fetch", (e) => {
  const req = e.request, url = new URL(req.url);
  if (req.method !== "GET" || url.origin !== location.origin) return;
  if (url.pathname.startsWith("/api/")) {
    if (url.pathname + url.search === LIVE_CHECK || NO_CACHE.some((p) => (url.pathname + url.search).startsWith(p))) return;
    e.respondWith(handle(req, { cacheName: DATA, stamp: true }));
  } else if (req.mode === "navigate") {
    // every page is the same app shell
    e.respondWith(handle(req, { cacheName: SHELL, copyKey: "/", cacheFirst: true }));
  } else if (url.pathname.startsWith("/static/") || url.pathname.startsWith("/tiles/") || url.pathname === "/manifest.webmanifest") {
    e.respondWith(handle(req, { cacheName: SHELL }));
  }
});
