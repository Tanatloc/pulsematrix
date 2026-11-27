/* Today: one screen with everything that matters right now. */

/* A ring gauge. frac 0..1; returns inline SVG. */
function ring(frac, col, size = 64, stroke = 7, inner = "") {
  const r = (size - stroke) / 2, c = 2 * Math.PI * r, f = Math.max(0, Math.min(1, frac || 0));
  return `<svg class="ring" viewBox="0 0 ${size} ${size}" width="${size}" height="${size}" aria-hidden="true">
    <circle cx="${size / 2}" cy="${size / 2}" r="${r}" fill="none" stroke="var(--surface-2)" stroke-width="${stroke}"/>
    <circle cx="${size / 2}" cy="${size / 2}" r="${r}" fill="none" stroke="${col}" stroke-width="${stroke}" stroke-linecap="round"
      stroke-dasharray="${(c * f).toFixed(1)} ${c.toFixed(1)}" transform="rotate(-90 ${size / 2} ${size / 2})"/>
    ${inner ? `<text x="50%" y="50%" dominant-baseline="central" text-anchor="middle">${inner}</text>` : ""}</svg>`;
}

/* A small line of the last days; gaps where there is no value. */
function spark(points, col, band) {
  const vals = points.map((p) => p.v).filter((v) => v != null);
  if (vals.length < 2) return "";
  let lo = Math.min(...vals), hi = Math.max(...vals);
  if (band) { lo = Math.min(lo, band[0]); hi = Math.max(hi, band[1]); }
  const span = hi - lo || 1, W = 120, H = 34, n = points.length;
  const x = (i) => (i / (n - 1)) * W, y = (v) => H - 3 - ((v - lo) / span) * (H - 6);
  let d = "", pen = false;
  // days without a value are bridged, so a missing night doesn't break the line
  points.forEach((p, i) => { if (p.v == null) return; d += `${pen ? "L" : "M"}${x(i).toFixed(1)} ${y(p.v).toFixed(1)}`; pen = true; });
  const lastI = points.map((p) => p.v != null).lastIndexOf(true);
  const bandRect = band ? `<rect x="0" y="${y(band[1])}" width="${W}" height="${Math.max(1, y(band[0]) - y(band[1]))}" fill="${col}" opacity=".12" rx="3"/>` : "";
  return `<svg class="spark" viewBox="0 0 ${W} ${H}" preserveAspectRatio="none" aria-hidden="true">${bandRect}
    <path d="${d}" fill="none" stroke="${col}" stroke-width="2" stroke-linejoin="round" stroke-linecap="round" vector-effect="non-scaling-stroke"/>
    <circle cx="${x(lastI)}" cy="${y(points[lastI].v)}" r="3" fill="${col}"/></svg>`;
}

const ago = (ts) => {
  if (!ts) return "never";
  const s = Date.now() / 1000 - ts;
  return s < 90 ? "just now" : s < 3600 ? `${Math.round(s / 60)} min ago` : s < 86400 ? `${Math.round(s / 3600)} h ago` : Math.round(s / 86400) === 1 ? "1 day ago" : `${Math.round(s / 86400)} days ago`;
};
const asOf = (day, today) => (day && day !== today ? `<span class="asof">${new Date(day + "T12:00").toLocaleDateString("en-GB", { day: "numeric", month: "short" })}</span>` : "");
const TONE_ICON = { warn: "!", good: "✓", neutral: "i" };

async function showToday() {
  const [D, MS] = await Promise.all([api("/api/today"), api("/api/milestones").catch(() => null)]);
  document.title = "Today · PulseMatrix";
  const C = D.cards, R = D.readiness, rec = D.recovery;
  const now = new Date();
  const hour = now.getHours();
  const hello = hour < 5 ? "Good night" : hour < 12 ? "Good morning" : hour < 18 ? "Good afternoon" : "Good evening";

  /* ---- hero: readiness, or recovery when there is no readiness yet */
  const left = rec?.hours_left || 0;
  const score = R?.score;
  let advice, col;
  if (left > 24 || (score != null && score < 25)) { advice = "Take it easy: a walk or some mobility work."; col = "#f97316"; }
  else if (left > 6 || (score != null && score < 50)) { advice = "Keep it light today: easy effort, nothing hard."; col = "#f5a524"; }
  else if (score != null && score < 75) { advice = "Good for a normal training day."; col = "#3d8bfd"; }
  else if (score != null) { advice = "Well recovered: a good day for a hard session."; col = "#2fbf71"; }
  else { advice = "Fully recovered from your last session."; col = "#2fbf71"; }
  const heroRing = score != null
    ? ring(score / 100, READY_COL[R.level] || col, 108, 10, `<tspan class="rv">${score}</tspan>`)
    : ring(left > 0 && rec?.hours_total ? 1 - left / rec.hours_total : 1, col, 108, 10, `<tspan class="rv">${left > 0 ? Math.ceil(left) + "h" : "✓"}</tspan>`);
  const parts = R?.parts || {};
  const PART = { sleep: "Sleep", recovery: "Recovery", hrv: "HRV", load: "Load", sleep_history: "Sleep history", stress: "Stress" };
  const chips = Object.entries(PART).filter(([k]) => parts[k] != null)
    .map(([k, l]) => `<span class="pchip" style="--c:${parts[k] >= 70 ? "var(--text)" : parts[k] >= 40 ? "var(--muted)" : "var(--accent)"}">${l}</span>`).join("");
  const hero = `<section class="hero fcard" style="--mc:${col}">
    ${heroRing}
    <div><div class="eyebrow">${score != null ? "Readiness" : "Recovery"}<span class="statuspill" style="--sc:${col}"><i></i>${score != null ? R.level : left > 0 ? `${Math.ceil(left)} h left` : "Ready"}</span></div>
      <p class="advice">${advice}</p>
      ${chips ? `<div class="pchips">${chips}</div>` : `<p class="muted small">Wear your watch tonight for a full readiness score (sleep + HRV).</p>`}
      <a class="morelink" href="/training" data-link>Training details ›</a></div></section>`;

  /* ---- insights: one quiet bar, opens on tap */
  const insList = D.insights.map((i) =>
    `<${i.link ? `a href="${esc(i.link)}" data-link` : "div"} class="insight ${i.tone}"><i>${TONE_ICON[i.tone]}</i><span>${esc(i.text)}</span>${i.link ? "<b>›</b>" : ""}</${i.link ? "a" : "div"}>`).join("");
  const warn = D.insights.some((i) => i.tone === "warn");
  const ins = D.insights.length ? `<details class="insbar${warn ? " warn" : ""}">
      <summary><i>${warn ? "!" : "i"}</i><span class="first" data-closed="${esc(D.insights[0].text)}">${esc(D.insights[0].text)}</span><span class="cnt">${D.insights.length}</span></summary>
      <div class="insights">${insList}</div></details>` : "";

  /* ---- In Focus: big cards you swipe through */
  const sl = C.sleep;
  const focusSleep = `<a class="fcard" href="/health${sl ? `?day=${sl.day}` : ""}" data-link>
      <div class="fhead">${ICON.sleep}<span>Sleep</span>${sl ? asOf(sl.day, D.day) : ""}</div>
      ${sl ? `<div class="fbody">${sl.score != null ? ring(sl.score / 100, "var(--text)", 96, 9, `<tspan class="rv">${sl.score}</tspan>`) : ""}
        <div><div class="fbig">${hm(sl.asleep)}</div><div class="ts">${sl.score != null ? scoreWord(sl.score) : "asleep"}${sl.need ? ` · need ${hm(sl.need)}` : ""}</div>
        ${sl.stages ? `<div class="stagebar">${["deep", "light", "rem", "awake"].map((k) => `<i style="flex:${sl.stages[k] || 0};background:${STAGE_COL[k]}"></i>`).join("")}</div>
          <div class="legend">${["deep", "light", "rem"].map((k) => `<span><i style="background:${STAGE_COL[k]}"></i>${k === "rem" ? "REM" : k[0].toUpperCase() + k.slice(1)} ${hm(sl.stages[k] || 0)}</span>`).join("")}</div>` : ""}</div></div>`
      : `<div class="fempty"><b>No sleep detected</b><span>Wear your watch to bed to see your sleep here.</span></div>`}</a>`;
  const L = C.last;
  let focusLast = "";
  if (L) {
    const stats = [
      L.distance ? [km(L.distance, 2), "km"] : null, L.timer_time ? [fmtDur(L.timer_time).replace(/^0:/, ""), "time"] : null,
      L.strength ? [L.strength.sets, "sets"] : null, L.strength?.volume ? [tonnes(L.strength.volume), "volume"] : null,
      L.avg_hr ? [L.avg_hr, "avg bpm"] : null].filter(Boolean).slice(0, 4);
    focusLast = `<a class="fcard" href="/activity/${encodeURIComponent(L.id)}" data-link>
      <div class="fhead">${ICON.act}<span>Last activity</span><span class="asof">${ago(L.start)}</span></div>
      <div class="la"><i>${sportIcon(L.sport)}</i><div><b>${esc(L.title || defaultTitle(L))}</b><div class="ts">${fmtWhen(L)}</div></div></div>
      <div class="fstats">${stats.map(([v, l]) => `<div><b>${v}</b><span>${l}</span></div>`).join("")}</div></a>`;
  }
  const st = D.status, ld = D.load, v = D.vo2max;
  const focusTrain = `<a class="fcard" href="/training" data-link>
      <div class="fhead">${ICON.train}<span>Training status</span></div>
      <div class="fbig">${esc(st?.name || "No status")}</div><div class="ts">${esc(st?.text || "")}</div>
      ${ld?.optimal ? loadBar(ld) : ""}
      <div class="fstats">${v?.value ? `<div><b>${v.value}</b><span>VO2 max</span></div>` : ""}${ld ? `<div><b>${Math.round(ld.fitness)}</b><span>fitness</span></div><div><b>${ld.form > 0 ? "+" : ""}${Math.round(ld.form)}</b><span>form</span></div>` : ""}</div></a>`;
  /* ---- Morning brief: last night, recovery and a plan for today */
  const M = D.morning;
  let focusMorning = "";
  if (M) {
    const fmtV = (l) => (l.fmt === "dur" ? hm(l.value) : `${l.value}${l.unit ? `<small>${l.unit}</small>` : ""}`);
    const Y = M.yesterday || {};
    const yd = [Y.steps ? [Y.steps.toLocaleString("en-GB"), "steps"] : null, Y.calories ? [Y.calories.toLocaleString("en-GB"), "kcal burned"] : null,
      Y.food ? [Y.food.toLocaleString("en-GB"), "kcal eaten"] : null, Y.intensity ? [Y.intensity, "intensity min"] : null].filter(Boolean).slice(0, 3);
    focusMorning = `<a class="fcard morningr" href="/health?day=${D.day}" data-link>
      <div class="fhead">${ICON.sun}<span>Morning brief</span></div>
      <div class="mword"><b>${esc(M.word)}</b>${M.readiness != null ? `<span class="ts">readiness ${M.readiness}${M.level ? ` · ${esc(M.level)}` : ""}</span>` : ""}</div>
      <p class="mplan">${esc(M.plan)}</p>
      <div class="mlines">${M.lines.map((l) => `<div class="${l.tone}"><span>${esc(l.label)}</span><b>${fmtV(l)}</b><em>${esc(l.note)}</em></div>`).join("")}</div>
      ${M.suggest ? `<p class="ts msug">${esc(M.suggest)}</p>` : ""}
      ${yd.length ? `<div class="fstats yd"><span class="ts">Yesterday</span>${yd.map(([v, l]) => `<div><b>${v}</b><span>${l}</span></div>`).join("")}</div>` : ""}</a>`;
  }
  const focus = (hour < 12 ? [focusMorning, hero] : [hero, focusMorning]).concat([focusSleep, focusLast, focusTrain]).filter(Boolean);

  /* ---- At a Glance: small, even tiles */
  const g = (href, icon, label, value, sub, extra = "", opts = {}) => `<a class="gtile${opts.empty ? " nodata" : ""}${opts.small ? " small" : ""}" href="${href}" data-link>
      <div class="gl">${icon}<span>${label}</span>${opts.asof || ""}</div>
      <div class="gv">${value}</div><div class="ts">${sub}</div>${extra}</a>`;
  const glance = [];
  // a tile for something this watch never measures is left out (a Huawei has no Energy, a basic tracker no HRV)
  const has = (k) => !D.available || D.available.includes(k);
  const rh = C.rhr;
  const rdiff = rh?.baseline != null ? rh.value - rh.baseline : null;
  glance.push(rh ? g("/metric/rhr", ICON.heart, "Resting HR", `${rh.value}<small>bpm</small>`,
    rdiff == null ? "resting" : Math.abs(rdiff) < 2 ? "your normal" : `${rdiff > 0 ? "+" : ""}${Math.round(rdiff)} vs normal`, spark(rh.trend, "currentColor"), { asof: asOf(rh.day, D.day) })
    : has("rhr") || has("hr") ? g("/metric/rhr", ICON.heart, "Resting HR", "–", "no data yet", "", { empty: true }) : "");
  const W = C.week;
  glance.push(g("/metric/intensity", ICON.bolt, "Active minutes", `${W.intensity}<small>/ 150</small>`, "minutes this week",
    `<div class="gbar"><i style="width:${Math.min(100, (W.intensity / 150) * 100)}%"></i></div>`));
  const bb = C.body_battery;
  glance.push(bb ? g("/metric/bb", ICON.battery, "Energy", Math.round(bb.value), bb.estimate ? "PulseMatrix estimate" : `high ${Math.round(bb.high)} · low ${Math.round(bb.low)}`,
    `<div class="gbar"><i style="width:${bb.value}%"></i></div>`, { asof: asOf(bb.day, D.day) })
    : has("bb") ? g("/metric/bb", ICON.battery, "Energy", "–", "no data yet", "", { empty: true }) : "");
  const sr = C.stress;
  glance.push(sr ? g("/metric/stress", ICON.stress, "Stress", sr.value, `${sr.value <= 25 ? "Resting" : sr.value <= 50 ? "Low" : sr.value <= 75 ? "Medium" : "High"} average${sr.estimate ? " · estimate" : ""}`,
    sr.time ? `<div class="stagebar">${["rest", "low", "medium", "high"].map((k) => `<i style="flex:${sr.time[k] || 0};background:${STRESS_COL[k]}"></i>`).join("")}</div>` : "", { asof: asOf(sr.day, D.day) })
    : has("stress") ? g("/metric/stress", ICON.stress, "Stress", "–", "no data yet", "", { empty: true }) : "");
  const hv = C.hrv;
  glance.push(hv ? g("/metric/hrv", ICON.hrv, "HRV", `${Math.round(hv.value)}<small>ms</small>`, hv.low ? `normal ${Math.round(hv.low)}–${Math.round(hv.high)}` : "building baseline",
    spark(hv.trend, "currentColor", hv.low ? [hv.low, hv.high] : null), { asof: asOf(hv.day, D.day) })
    : has("hrv") ? g("/metric/hrv", ICON.hrv, "HRV", "–", "measured while you sleep", "", { empty: true }) : "");
  const stp = C.steps;
  glance.push(stp ? g("/metric/steps", ICON.steps, "Steps", stp.value.toLocaleString("en-GB"), `goal ${stp.goal.toLocaleString("en-GB")}`,
    `<div class="gbar"><i style="width:${Math.min(100, (stp.value / stp.goal) * 100)}%"></i></div>`, { asof: asOf(stp.day, D.day) })
    : has("steps") ? g("/metric/steps", ICON.steps, "Steps", "–", "no data yet", "", { empty: true }) : "");
  glance.push(g("/calendar", ICON.cal, "This week", `${W.sessions}<small>session${W.sessions === 1 ? "" : "s"}</small>`,
    `usually ${W.avg}/week${W.streak > 1 ? ` · ${W.streak}-day streak` : ""}`,
    `<div class="wdots">${["M", "T", "W", "T", "F", "S", "S"].map((d, i) => `<span class="${W.days[i] ? "on" : ""} ${i === (now.getDay() + 6) % 7 ? "today" : ""}">${d}</span>`).join("")}</div>`));
  glance.push(v?.value ? g("/training", ICON.lungs, "VO2 max", v.value, v.trend == null ? (v.source === "watch" ? "from your watch" : "estimated") : `${v.trend > 0 ? "+" : ""}${v.trend.toFixed(1)} in 4 weeks`,
    spark((v.points || []).slice(-12).map((p) => ({ v: p.watch ?? p.estimate })), "currentColor"))
    : has("runs") ? g("/training", ICON.lungs, "VO2 max", "–", "run outdoors with GPS", "", { empty: true }) : "");

  const cal = C.calories;
  glance.push(cal ? g("/metric/calories", ICON.flame, "Calories", `${cal.total.toLocaleString("en-GB")}<small>kcal</small>`,
    `${cal.active.toLocaleString("en-GB")} active${cal.day === D.day ? " · so far" : ""}`, spark(cal.trend, "currentColor"), { asof: asOf(cal.day, D.day) })
    : has("cal") ? g("/metric/calories", ICON.flame, "Calories", "–", "burned today", "", { empty: true }) : "");
  const fd = C.food;
  if (fd) {
    const burned = fd.burned?.total;
    glance.push(g("/nutrition", ICON.food, "Nutrition", `${fd.kcal.toLocaleString("en-GB")}<small>kcal</small>`,
      `${fd.day === D.day ? "so far · " : ""}${fd.protein} g protein${burned && fd.day !== D.day && fd.kcal >= 1200 && fd.burned?.complete ? ` · ${fd.kcal - burned > 0 ? "+" : ""}${(fd.kcal - burned).toLocaleString("en-GB")} balance` : ""}`,
      `<div class="macro"><i style="flex:${fd.protein * 4}"></i><i style="flex:${fd.carbs * 4}"></i><i style="flex:${fd.fat * 9}"></i></div>`, { asof: asOf(fd.day, D.day) }));
  } else {
    if (D.mm_connected) glance.push(g("/nutrition", ICON.food, "Nutrition", "–", "nothing logged today", "", { empty: true }));
  }
  const wt = C.weight;
  if (wt) glance.push(g("/nutrition", ICON.scale, "Weight", `${(+wt.value).toFixed(1)}<small>kg</small>`,
    wt.change != null ? `${wt.change > 0 ? "+" : ""}${wt.change.toFixed(1)} kg in 30 days` : wt.body_fat ? `${(+wt.body_fat).toFixed(1)} % body fat` : "latest",
    spark(wt.trend, "currentColor"), { asof: asOf(wt.day, D.day) }));
  const nx = MS?.milestones?.next?.[0], fresh = MS?.fresh?.[0];
  if (nx || fresh) glance.push(g("/records", ICON.trophy, fresh ? "New record" : "Next milestone",
    fresh ? esc(fresh.title || fresh.label) : esc(nx.label),
    fresh ? (fresh.e1rm ? `est. 1RM ${fresh.e1rm} kg` : "reached this week") : esc(nx.left),
    !fresh && nx ? `<div class="gbar"><i style="width:${Math.round(nx.progress * 100)}%"></i></div>` : "", { small: true }));

  /* ---- consistency map */
  const CM = C.consistency;
  let cmapTile = "";
  if (CM) {
    const start = new Date(CM.start + "T12:00"), on = new Set(CM.days);
    const todayIso = D.day;
    const cols = [];
    let lastMonth = -1;
    for (let w = 0; w < 13; w++) {
      const first = new Date(start.getTime() + w * 7 * 86400e3);
      const m = first.getMonth();
      const label = (w === 0 ? first.getDate() <= 21 : m !== lastMonth) ? first.toLocaleDateString("en-GB", { month: "short" }) : "";
      if (w === 0) lastMonth = m;
      if (label) lastMonth = m;
      const dots = [];
      for (let d = 0; d < 7; d++) {
        const day = new Date(first.getTime() + d * 86400e3);
        const iso = `${day.getFullYear()}-${pad(day.getMonth() + 1)}-${pad(day.getDate())}`;
        dots.push(`<i class="${on.has(iso) ? "on" : ""} ${iso > todayIso ? "future" : ""} ${iso === todayIso ? "today" : ""}" title="${iso}"></i>`);
      }
      cols.push(`<div class="col"><span class="m">${label}</span>${dots.join("")}</div>`);
    }
    cmapTile = `<a class="tile wide" href="/calendar" data-link>
      <div class="tl">Consistency · 13 weeks</div>
      <div class="cmap">${cols.join("")}</div>
      <div class="cfoot"><span class="ts">${CM.days.length} training days</span><span><b>${CM.weeks_hit}</b><span class="ts"> of ${CM.weeks} weeks with ${CM.target}+ sessions</span></span></div></a>`;
  }

  view.innerHTML = `
    <div class="todayhead"><div><div class="muted">${now.toLocaleDateString("en-GB", { weekday: "long", day: "numeric", month: "long" })}</div><h1>${hello}</h1></div>
      ${syncPill(D)}</div>
    <h2 class="sechead">In Focus</h2>
    <div class="focus">${focus.join("")}</div>
    <div class="fdots">${focus.map((_, i) => `<i class="${i ? "" : "on"}"></i>`).join("")}</div>
    ${ins}
    <h2 class="sechead">At a Glance <a href="/health" data-link>Day by day ›</a></h2>
    <div class="glance">${glance.join("")}</div>
    ${cmapTile ? `<div class="tiles">${cmapTile}</div>` : ""}`;

  const F = $(".focus"), dots = [...view.querySelectorAll(".fdots i")];
  F.addEventListener("scroll", () => {
    const i = Math.round(F.scrollLeft / (F.firstElementChild.offsetWidth + 12));
    dots.forEach((d, j) => d.classList.toggle("on", j === i));
  }, { passive: true });
  dots.forEach((d, i) => d.addEventListener("click", () => F.scrollTo({ left: i * (F.firstElementChild.offsetWidth + 12), behavior: "smooth" })));
  $(".sync")?.addEventListener("click", () => toast(D.imported
    ? `Last new data from your watch: ${new Date(D.imported * 1000).toLocaleString("en-GB", { weekday: "short", hour: "2-digit", minute: "2-digit" })}. Newest measurement: ${ago(D.synced)}.`
    : "No data from your watch yet."));
  $(".insbar")?.addEventListener("toggle", (e) => {
    const f = e.target.querySelector(".first"), c = e.target.querySelector(".cnt");
    f.textContent = e.target.open ? `${D.insights.length} insights` : f.dataset.closed;
    c.textContent = e.target.open ? "Hide" : D.insights.length;
  });
  sessionStorage.removeItem("pulse-ins-open");
}

/* Sync status: when PulseMatrix last received a file from the phone. Stale after 3 hours. */
function syncPill(D) {
  // in the app: the last successful sync counts too, also when the watch had nothing new
  let sent = 0;
  try { sent = (JSON.parse(window.PulseApp.status()).lastUpload || 0) / 1000; } catch {}
  const t = Math.max(D.imported || D.synced || 0, sent) || null;
  const age = t ? Date.now() / 1000 - t : Infinity;
  const stale = age > 3 * 3600;
  return `<button class="sync${stale ? " stale" : ""}" title="When PulseMatrix last got data from your watch"><i></i>${stale ? (t ? `No sync · ${ago(t).replace(" ago", "")}` : "Not synced yet") : `Synced ${ago(t)}`}</button>`;
}

/* small line icons for the Today labels (1.6 px strokes, currentColor) */
const _i = (d) => `<svg class="gi" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${d}</svg>`;
const ICON = {
  sleep: _i('<path d="M20 14.5A8 8 0 0 1 9.5 4a8 8 0 1 0 10.5 10.5z"/>'),
  act: _i('<path d="M3 12h4l3-8 4 16 3-8h4"/>'),
  train: _i('<path d="M4 19V11M10 19V5M16 19v-6M22 19H2"/>'),
  heart: _i('<path d="M12 20s-7-4.4-9.2-9A5 5 0 0 1 12 6a5 5 0 0 1 9.2 5c-2.2 4.6-9.2 9-9.2 9z"/>'),
  bolt: _i('<path d="M13 2 4 14h7l-1 8 9-12h-7z"/>'),
  battery: _i('<rect x="2" y="7" width="17" height="10" rx="2"/><path d="M22 11v2M6 10v4M10 10v4"/>'),
  stress: _i('<path d="M2 12c2-4 4-4 6 0s4 4 6 0 4-4 6 0"/><path d="M2 18c2-4 4-4 6 0" opacity=".5"/>'),
  hrv: _i('<path d="M3 12h3l2-5 3 10 3-7 2 2h5"/>'),
  steps: _i('<path d="M8 3c2 0 3 2 3 5s-1 5-3 5-3-2-3-5 1-5 3-5zM16 9c2 0 3 2 3 5s-1 5-3 5-3-2-3-5 1-5 3-5zM6 16h4M14 22h4"/>'),
  cal: _i('<rect x="3" y="4" width="18" height="17" rx="3"/><path d="M3 9h18M8 2v4M16 2v4"/>'),
  sun: _i('<circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"/>'),
  flame: _i('<path d="M12 22c4 0 7-2.7 7-7 0-3.5-2.2-6-4-8 0 2.5-1.2 4-3 4 .5-3.3-1-6.5-4-9 .3 3.6-1.6 6.1-3 8-1.1 1.5-1 3.3-1 5 0 4.3 3.6 7 8 7z"/>'),
  food: _i('<path d="M7 2v8a2 2 0 0 0 2 2v10M11 2v8a2 2 0 0 1-2 2M7 6h4M17 22V2c-2 1-3.5 3.5-3.5 7s1.5 4 3.5 4"/>'),
  scale: _i('<rect x="3" y="3" width="18" height="18" rx="4"/><path d="M8.5 9a5 5 0 0 1 7 0L12 12z"/>'),
  trophy: _i('<path d="M8 21h8M12 17v4M7 4h10v5a5 5 0 0 1-10 0zM7 6H4a3 3 0 0 0 3 4M17 6h3a3 3 0 0 1-3 4"/>'),
  lungs: _i('<path d="M12 4v8M12 12c-1 1-3 1-4-1M12 12c1 1 3 1 4-1M8 8C5 8 3 13 3 17c0 2 1 3 3 3 3 0 4-2 4-5M16 8c3 0 5 5 5 9 0 2-1 3-3 3-3 0-4-2-4-5"/>'),
};

/* acute load against the optimal range, as one bar */
function loadBar(ld) {
  const max = Math.max(ld.optimal[1] * 1.4, ld.acute * 1.1, 1);
  const p = (v) => `${Math.min(100, (v / max) * 100).toFixed(1)}%`;
  return `<div class="loadbar"><span class="opt" style="left:${p(ld.optimal[0])};width:calc(${p(ld.optimal[1])} - ${p(ld.optimal[0])})"></span>
    <span class="cur" style="left:${p(ld.acute)}"></span></div><div class="ts">load ${ld.acute} · optimal ${ld.optimal[0]}–${ld.optimal[1]}</div>`;
}
