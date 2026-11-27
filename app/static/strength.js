/* PulseMatrix: strength training from Hevy, joined with heart rate from the watch. */
"use strict";

const MUSCLE = { chest: "Chest", lats: "Lats", upper_back: "Upper back", lower_back: "Lower back", traps: "Traps",
  shoulders: "Shoulders", biceps: "Biceps", triceps: "Triceps", forearms: "Forearms", abdominals: "Abs",
  quadriceps: "Quads", hamstrings: "Hamstrings", glutes: "Glutes", calves: "Calves", adductors: "Adductors",
  abductors: "Abductors", neck: "Neck", cardio: "Cardio", full_body: "Full body", other: "Other" };
const mName = (m) => MUSCLE[m] || (m || "Other").replace(/_/g, " ").replace(/^./, (c) => c.toUpperCase());
const kg = (v) => (v == null ? "–" : `${+(+v).toFixed(1)}`);
const tonnes = (v) => (v >= 10000 ? `${(v / 1000).toFixed(1)} t` : `${Math.round(v).toLocaleString("en-GB")} kg`);
const when = (ts) => new Date(ts * 1000).toLocaleString("en-GB", { weekday: "short", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" }).replace(",", " ·");
const fmtMin = (sec) => { if (!sec) return "–"; const m = Math.round(sec / 60); return m < 60 ? `${m}<small> min</small>` : `${Math.floor(m / 60)}<small> h</small> ${pad(m % 60)}`; };
const SET_TYPE = { warmup: "W", dropset: "D", failure: "F" };

async function showStrength() {
  const S = await api("/api/strength");
  document.title = "Strength · PulseMatrix";
  if (!S.count) {
    view.innerHTML = `${viewToggle("strength", false)}<div class="empty"><h2>No workouts yet</h2>
      <p>Log your sets on your watch: start a strength activity and press Lap after each set.<br>PulseMatrix picks up the exercise, reps and weight with the next sync.</p>
      <p class="muted small">Use Hevy? Connect it with your Hevy API key (Hevy Pro), or drop its CSV export on the Settings page.</p>
      <a class="btn" href="/settings#hevy" data-link>Connect Hevy</a></div>`;
    return;
  }
  const W = S.weeks, cur = W[W.length - 1];
  const maxV = Math.max(1, ...W.map((w) => w.volume));
  const m7 = Object.entries(S.muscles_7);
  const avgV = W.reduce((a, w) => a + w.volume, 0) / W.length;
  // records this week: a better est. 1RM or a heavier top set than ever before
  const now = new Date(), mon = new Date(now.getFullYear(), now.getMonth(), now.getDate() - ((now.getDay() + 6) % 7)).getTime() / 1000;
  const prs = [];
  let lastPr = null;
  for (const e of S.exercises) {
    const h = e.history || [];
    let best1 = 0, bestW = 0;
    h.forEach((x, i) => {
      const w = x.top?.weight || 0;
      if (i > 0 && x.e1rm && x.e1rm > best1 && best1 > 0) {
        if (!lastPr || x.t > lastPr.t) lastPr = { title: e.title, t: x.t };
        if (x.t >= mon) prs.push({ title: e.title, t: x.t, value: `${kg(x.e1rm)} kg`, what: `est. 1RM · ${x.top ? `${kg(x.top.weight)} kg × ${x.top.reps}` : ""}`, before: `was ${kg(best1)} kg` });
      } else if (i > 0 && w > bestW && bestW > 0 && x.t >= mon) {
        prs.push({ title: e.title, t: x.t, value: `${kg(w)} kg`, what: `heaviest set · × ${x.top.reps}`, before: `was ${kg(bestW)} kg` });
      }
      best1 = Math.max(best1, x.e1rm || 0); bestW = Math.max(bestW, w);
    });
  }
  prs.sort((a, b) => b.t - a.t);
  const maxM = Math.max(20, ...m7.map(([, v]) => v));
  view.innerHTML = `
    ${viewToggle("strength", true)}
    <div class="synchead">
      <div>${S.connected ? `<span class="muted small">Hevy synced ${S.last_sync ? shortAgo(S.last_sync) : "–"}</span> <button class="btn" id="hsync">Sync now</button>` : `<a class="btn" href="/settings#hevy" data-link>Connect Hevy</a>`}</div></div>
    <section class="section wkcard">
      <div class="week">
        <div><div class="label">This week</div><div class="value">${cur.workouts} <small class="muted">${cur.workouts === 1 ? "workout" : "workouts"}</small></div></div>
        <div><div class="label">Sets</div><div class="value">${cur.sets}</div></div>
        <div><div class="label">Volume</div><div class="value">${tonnes(cur.volume)}</div></div>
      </div>
      <h3>Records this week</h3>
      ${prs.length ? prs.map((p) => `<a class="row link" href="${exLink(p.title)}" data-link><span><b>${esc(p.title)}</b><br><small class="muted">${p.what}</small></span>
        <span><b>${p.value}</b><br><small class="muted">${p.before}</small></span></a>`).join("")
      : `<p class="muted small" style="padding:0 16px 14px">No new records yet this week.${lastPr ? ` Your last one: ${esc(lastPr.title)}, ${shortDay(lastPr.t)}.` : ""}</p>`}
    </section>
    <section class="section wchart"><div class="wchead"><div><b id="wcval"></b> <span class="muted" id="wclbl"></span></div><span class="muted small">last 12 weeks</span></div>
      <div id="wcsvg"></div>
      <div class="seg3 wcpick">${[["time", "Duration"], ["volume", "Volume"], ["sets", "Sets"], ["reps", "Reps"]].map(([k, l]) => `<button data-k="${k}" class="${k === (localStorage.getItem("pulse-wc") || "time") ? "on" : ""}">${l}</button>`).join("")}</div></section>
    <div class="tgrid">
      <section class="section"><h3>Sets per muscle <small class="muted">last 7 days</small></h3>
        ${m7.length ? m7.map(([m, v]) => `<div class="factor"><span>${mName(m)}</span><div class="fbar"><em style="left:${(10 / maxM) * 100}%;width:${(10 / maxM) * 100}%"></em><i style="width:${(v / maxM) * 100}%;" class="${v >= 10 && v <= 20 ? "m-good" : v < 10 ? "m-low" : "m-bad"}"></i></div><b>${v}</b></div>`).join("") : `<p class="muted">No sets this week.</p>`}
        <p class="muted small">Shaded = 10–20 hard sets per muscle per week, the range most studies find best for muscle growth. Secondary muscles count as half a set.</p></section>
      <section class="section"><h3>Recent workouts</h3>
        ${S.recent.map((w) => `<a class="row link" href="${w.activity ? `/activity/${w.activity}` : `/strength/workout/${encodeURIComponent(w.id)}`}" data-link data-from="strength"><span><b>${esc(w.title || "Workout")}</b><br><small class="muted">${when(w.start)} · ${esc(w.exercises.slice(0, 3).join(", "))}${w.exercises.length > 3 ? "…" : ""}</small></span><span>${w.sets} sets<br><small class="muted">${tonnes(w.volume)}${w.activity ? " · ♥" : ""}</small></span></a>`).join("")}</section>
    </div>
    <h2>Exercises</h2>
    <div class="exlist">${S.exercises.map((e) => `
      <a class="ex" href="${exLink(e.title)}" data-link><span><b>${esc(e.title)}</b><small class="muted">${mName(e.muscle)} · ${e.count}× · last ${shortDay(e.last)}</small></span>
        <span class="exbest">${e.best_e1rm ? `<b>${kg(e.best_e1rm)}</b><small>kg est. 1RM</small>` : e.best_weight ? `<b>${kg(e.best_weight)}</b><small>kg best</small>` : ""}</span></a>`).join("")}</div>
    <p class="muted small">Estimated 1RM (Epley) from your best set of 20 reps or fewer (≈ above 12 reps: a rougher estimate). With RPE logged, the reps you had left in the tank count too (10 − RPE, max 4): the same weight at a lower RPE means you got stronger.</p>`;
  weekChart(W, localStorage.getItem("pulse-wc") || "time");
  view.querySelectorAll(".wcpick button").forEach((b) => b.addEventListener("click", () => {
    localStorage.setItem("pulse-wc", b.dataset.k);
    view.querySelectorAll(".wcpick button").forEach((x) => x.classList.toggle("on", x === b));
    weekChart(W, b.dataset.k);
  }));
  $("#hsync")?.addEventListener("click", async (e) => {
    e.target.disabled = true; e.target.textContent = "Syncing…";
    try { const r = await api("/api/hevy/sync", { method: "POST" }); toast(r.workouts ? `${r.workouts} workout(s) updated` : "Up to date"); route(); }
    catch (err) { toast("Sync failed"); e.target.disabled = false; e.target.textContent = "Sync now"; }
  });
}

function shortAgo(ts) {
  const m = Math.round((Date.now() / 1000 - ts) / 60);
  return m < 1 ? "just now" : m < 60 ? `${m} min ago` : m < 1440 ? `${Math.round(m / 60)} h ago` : `${Math.round(m / 1440)} d ago`;
}

function workoutHtml(w, withHead = true, act = null) {
  const muscles = Object.entries(w.muscles).sort((a, b) => b[1] - a[1]);
  return `${withHead ? `<div class="hgrid">
      <div class="hcard"><span class="lbl">Duration</span><b>${fmtMin(w.duration || act?.timer_time)}</b><small>${w.exercises.length} exercises</small></div>
      <div class="hcard"><span class="lbl">Sets</span><b>${w.sets}</b><small>${w.reps} reps</small></div>
      <div class="hcard"><span class="lbl">Volume</span><b>${tonnes(w.volume)}</b><small>weight × reps</small></div>
      ${act ? `<div class="hcard"><span class="lbl">Heart rate</span><b>${r0(act.avg_hr)}<small> bpm</small></b><small>max ${r0(act.max_hr)} bpm</small></div>
      <div class="hcard"><span class="lbl">Calories</span><b>${r0(act.calories)}<small> kcal</small></b><small>${act.resting_calories ? `${act.calories - act.resting_calories} active` : "from your watch"}</small></div>
      <div class="hcard"><span class="lbl">Load</span><b>${r0(Math.max(act.pulse?.load || 0, w.load_est.load))}</b><small>${(act.pulse?.load || 0) >= w.load_est.load ? "heart-rate based" : `effort RPE ${w.load_est.session_rpe}${w.load_est.rpe_logged ? "" : " (assumed)"}`}</small></div>`
      : `<div class="hcard"><span class="lbl">Load</span><b>${r0(w.load_est.load)}</b><small>est. · effort RPE ${w.load_est.session_rpe}${w.load_est.rpe_logged ? "" : " (assumed)"}</small></div>`}
    </div>` : ""}
    ${w.description ? `<p class="muted">${esc(w.description)}</p>` : ""}
    <div class="chips">${muscles.map(([m, n]) => `<span>${mName(m)} <b>${n}</b></span>`).join("")}</div>
    ${w.exercises.map((e) => `<section class="section exw"><h3><a href="${exLink(e.title)}" data-link>${esc(e.title)}</a> ${e.pr ? `<span class="badge pr">PR</span>` : ""}<small class="muted">${mName(e.muscle)}${e.e1rm ? ` · est. 1RM ${kg(e.e1rm)} kg` : ""}</small></h3>
      ${e.notes ? `<p class="muted small">${esc(e.notes)}</p>` : ""}
      <table class="sets"><tr><th>Set</th><th>Weight</th><th>Reps</th><th>Est. 1RM</th></tr>
      ${(() => { let n = 0; return e.sets.map((s) => { const lab = SET_TYPE[s.type] || String(++n); const tot = s.reps + (s.rpe ? Math.max(0, Math.min(4, 10 - s.rpe)) : 0); const one = s.weight_kg && s.reps && s.reps <= 20 ? (tot <= 1 ? s.weight_kg : s.weight_kg * (1 + tot / 30)) : null;
        return `<tr class="${s.type === "warmup" ? "warm" : ""}"><td>${lab}</td><td>${s.weight_kg != null ? kg(s.weight_kg) + " kg" : s.distance_meters ? km(s.distance_meters) + " km" : "–"}</td><td>${s.reps ?? (s.duration_seconds ? fmtDur(s.duration_seconds) : "–")}${s.rpe ? ` <small class="muted">RPE ${s.rpe}</small>` : ""}</td><td>${one ? (s.reps > 12 ? "≈ " : "") + kg(one) : ""}</td></tr>`; }).join(""); })()}
      </table></section>`).join("")}`;
}

async function showWorkout(id) {
  const w = await api(`/api/strength/workout/${encodeURIComponent(id)}`);
  if (w.activity) {
    // one page per workout: the watch recording shows the sets too (its Workout tab)
    sessionStorage.setItem("pulse_back", "/strength");
    history.replaceState(null, "", `/activity/${w.activity}`);
    return route();
  }
  document.title = `${w.title || "Workout"} · PulseMatrix`;
  view.innerHTML = `<a class="back" href="/strength" data-link>← Strength</a>
    <div class="act-head"><div><div class="meta">${when(w.start)} · ${String(w.id).startsWith("watch-") ? "logged on the watch" : "from Hevy"}</div><h1>${esc(w.title || "Workout")}</h1></div></div>
    ${workoutHtml(w)}`;
}

function tabWorkout(el, a) {
  el.innerHTML = `<p class="muted small" style="margin-top:14px">${String(a.strength.id).startsWith("watch-") ? "Sets logged on the watch" : `Sets from Hevy: ${esc(a.strength.title || "workout")}`}</p>${workoutHtml(a.strength, true, a.summary)}`;
}

/* ------------------------------------------------------------ one exercise */
const EX_METRICS = [
  ["heaviest", "Heaviest weight", (s) => s.heaviest, (v) => `${kg(v)} kg`],
  ["e1rm", "Est. 1RM", (s) => s.e1rm, (v) => `${kg(v)} kg`],
  ["best_set", "Best set", (s) => s.best_set.volume || null, (v) => `${Math.round(v)} kg`],
  ["volume", "Session volume", (s) => s.volume || null, (v) => tonnes(v)],
  ["reps", "Total reps", (s) => s.reps || null, (v) => `${v} reps`],
];
const exLink = (title) => `/strength/exercise/${encodeURIComponent(title)}`;
const dateLong = (ts) => new Date(ts * 1000).toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric" });

async function showExercise(title) {
  const E = await api(`/api/strength/exercise?title=${encodeURIComponent(title)}`);
  document.title = `${E.title} · PulseMatrix`;
  const q = new URLSearchParams(location.search);
  const tab = q.get("tab") === "history" ? "history" : "summary";
  view.innerHTML = `<a class="back" href="/strength" data-link>← Strength</a>
    <div class="act-head"><div><div class="meta">${mName(E.muscle)} · ${E.count} session${E.count === 1 ? "" : "s"} · since ${dateLong(E.first)}</div><h1>${esc(E.title)}</h1></div></div>
    <div class="tabs" role="tablist">${[["summary", "Summary"], ["history", "History"]].map(([k, l]) => `<button data-t="${k}" class="${k === tab ? "active" : ""}">${l}</button>`).join("")}</div>
    <div id="extab"></div>`;
  view.querySelectorAll("[data-t]").forEach((b) => b.addEventListener("click", () => {
    view.querySelectorAll("[data-t]").forEach((x) => x.classList.toggle("active", x === b));
    history.replaceState({}, "", location.pathname + (b.dataset.t === "history" ? "?tab=history" : ""));
    tabCleanup.forEach((f) => f()); tabCleanup = [];
    (b.dataset.t === "history" ? exHistory : exSummary)($("#extab"), E);
  }));
  (tab === "history" ? exHistory : exSummary)($("#extab"), E);
}

function exSummary(el, E) {
  const R = E.records;
  const rec = (label, r, fmt) => r ? `<a class="row link" href="/strength/workout/${encodeURIComponent(r.workout)}" data-link><span>${label}</span><span>${fmt(r)}<br><small class="muted">${dateLong(r.t)}</small></span></a>` : "";
  el.innerHTML = `
    <section class="chart-card exchart"><header><h4 id="exval"></h4><div class="vals"><select id="exrange"><option value="90">Last 3 months</option><option value="365">Last year</option><option value="0">All time</option></select></div></header>
      <div id="explot"></div>
      <div class="chips pick">${EX_METRICS.map(([k, l], i) => `<button data-m="${k}" class="${i === 0 ? "on" : ""}">${l}</button>`).join("")}</div></section>
    <div class="tgrid">
      <section class="section"><h3>Personal records</h3>
        ${rec("Heaviest weight", R.heaviest, (r) => `${kg(r.value)} kg`)}
        ${rec("Best est. 1RM", R.e1rm, (r) => `${kg(r.value)} kg`)}
        ${rec("Best set", R.best_set, (r) => `${kg(r.weight)} kg × ${r.reps}`)}
        ${rec("Best session volume", R.session_volume, (r) => tonnes(r.value))}
        ${rec("Most reps in a session", R.reps, (r) => `${r.value}`)}</section>
      <section class="section"><h3>Set records <small class="muted">heaviest weight per rep count</small></h3>
        <table class="sets"><tr><th>Reps</th><th>Best</th><th>When</th></tr>
        ${E.rep_records.map((r) => `<tr><td>${r.reps}</td><td><b>${kg(r.weight)} kg</b>${r.rpe ? ` <small class="muted">@${r.rpe}</small>` : ""}</td><td><a href="/strength/workout/${encodeURIComponent(r.workout)}" data-link>${dateLong(r.t)}</a></td></tr>`).join("")}</table></section>
    </div>
    <p class="muted small">Est. 1RM: Epley, counting reps in reserve when you logged RPE (10 − RPE). Hevy uses its own formula, so its number can differ a little.</p>`;
  let metric = "heaviest", plot = null;
  const draw = () => {
    plot?.destroy();
    const days = +$("#exrange").value;
    const [, label, get, fmt] = EX_METRICS.find((m) => m[0] === metric);
    const pts = E.sessions.filter((s) => (!days || s.t > Date.now() / 1000 - days * 86400) && get(s) != null);
    const box = $("#explot");
    const head = $("#exval");
    const show = (i) => { const s = pts[i]; head.innerHTML = s ? `${fmt(get(s))} <small class="muted">${dateLong(s.t)}</small>` : `${label}`; };
    if (!pts.length) { box.innerHTML = `<p class="muted" style="padding:30px 6px">No sessions in this period.</p>`; show(-1); return; }
    box.innerHTML = "";
    const xs = pts.map((s) => s.t), ys = pts.map(get);
    const lo = Math.min(...ys), hi = Math.max(...ys), pad_ = (hi - lo) * 0.15 || hi * 0.1 || 1;
    plot = new uPlot({
      width: box.clientWidth, height: 220, legend: { show: false }, cursor: { drag: { x: false, y: false }, points: { size: 9 } },
      scales: { x: { time: false, range: xs.length === 1 ? [xs[0] - 7 * 86400, xs[0] + 7 * 86400] : undefined }, y: { range: [Math.max(0, lo - pad_), hi + pad_] } },
      axes: [{ stroke: cv("--muted"), grid: { show: false }, values: (u, ts) => ts.map(shortDay), font: "11px system-ui", space: 70 },
        { stroke: cv("--muted"), grid: { stroke: cv("--grid") }, ticks: { show: false }, size: 46, font: "11px system-ui" }],
      series: [{}, { stroke: "#ff4d5e", width: 2.5, fill: (u) => { const g = u.ctx.createLinearGradient(0, u.bbox.top, 0, u.bbox.top + u.bbox.height); g.addColorStop(0, "rgba(255,77,94,.35)"); g.addColorStop(1, "rgba(255,77,94,0)"); return g; }, points: { show: true, size: 7, fill: "#ff4d5e" } }],
      hooks: { setCursor: [(u) => show(u.cursor.idx ?? pts.length - 1)] },
    }, [xs, ys], box);
    show(pts.length - 1);
  };
  el.querySelectorAll("[data-m]").forEach((b) => b.addEventListener("click", () => {
    el.querySelectorAll("[data-m]").forEach((x) => x.classList.toggle("on", x === b));
    metric = b.dataset.m; draw();
  }));
  $("#exrange").addEventListener("change", draw);
  // a single session over 3 months shows nothing useful: widen the range when needed
  if (E.sessions.filter((s) => s.t > Date.now() / 1000 - 90 * 86400).length < 2) $("#exrange").value = E.sessions.filter((s) => s.t > Date.now() / 1000 - 365 * 86400).length >= 2 ? "365" : "0";
  draw();
  const ro = new ResizeObserver(() => plot?.setSize({ width: $("#explot").clientWidth, height: 220 }));
  ro.observe(el); tabCleanup.push(() => { ro.disconnect(); plot?.destroy(); });
}

function exHistory(el, E) {
  el.innerHTML = [...E.sessions].reverse().map((s) => {
    let n = 0;
    return `<section class="section exw"><h3><a href="/strength/workout/${encodeURIComponent(s.workout)}" data-link>${dateLong(s.t)}</a> ${s.pr.map((p) => `<span class="badge pr">${p} PR</span>`).join("")}<small class="muted">${esc(s.workout_title || "")}</small></h3>
      ${s.notes ? `<p class="muted small">${esc(s.notes)}</p>` : ""}
      <table class="sets"><tr><th>Set</th><th>Weight</th><th>Reps</th><th>Est. 1RM</th></tr>
      ${s.sets.map((st) => { const lab = SET_TYPE[st.type] || String(++n); const tot = (st.reps || 0) + (st.rpe ? Math.max(0, Math.min(4, 10 - st.rpe)) : 0);
        const one = st.weight_kg && st.reps && st.reps <= 20 ? (tot <= 1 ? st.weight_kg : st.weight_kg * (1 + tot / 30)) : null;
        return `<tr class="${st.type === "warmup" ? "warm" : ""}"><td>${lab}</td><td>${st.weight_kg != null ? kg(st.weight_kg) + " kg" : "–"}</td><td>${st.reps ?? "–"}${st.rpe ? ` <small class="muted">@${st.rpe}</small>` : ""}</td><td>${one ? (st.reps > 12 ? "≈ " : "") + kg(one) : ""}</td></tr>`; }).join("")}
      </table></section>`;
  }).join("");
}


/* Weekly bar chart like Hevy's: y-axis with round steps, a date under every other bar, tap a bar to read it. */
function weekChart(W, key) {
  const vals = W.map((w) => w[key] || 0);
  const fmt = { time: (v) => (v >= 3600 ? `${(v / 3600).toFixed(v >= 36000 ? 0 : 1)} h` : `${Math.round(v / 60)} min`),
    volume: (v) => (v >= 1000 ? `${(v / 1000).toFixed(1)} t` : `${Math.round(v)} kg`), sets: (v) => `${v} sets`, reps: (v) => `${v.toLocaleString("en-GB")} reps` }[key];
  const axis = { time: (v) => `${v / 3600} h`, volume: (v) => `${v / 1000} t`, sets: (v) => v, reps: (v) => v }[key];
  // a round step: 1/2/5 × 10^n, in hours for time and tonnes for volume
  const unit = key === "time" ? 3600 : key === "volume" ? 1000 : 1;
  const raw = Math.max(...vals, unit) / unit / 3;
  const mag = 10 ** Math.floor(Math.log10(raw)), step = [1, 2, 5, 10].map((m) => m * mag).find((s) => s >= raw) * unit;
  const top = Math.ceil(Math.max(...vals, 1) / step) * step;
  const Wd = 340, Ht = 170, L = 38, B = 20, T = 6, pw = Wd - L - 4, ph = Ht - B - T, bw = pw / W.length;
  const y = (v) => T + ph - (v / top) * ph;
  let g = "";
  for (let v = 0; v <= top + 1e-9; v += step) g += `<line x1="${L}" x2="${Wd}" y1="${y(v)}" y2="${y(v)}" stroke="var(--line-2)"/><text x="${L - 6}" y="${y(v) + 3.5}" text-anchor="end">${axis(+v.toFixed(6))}</text>`;
  const bars = W.map((w, i) => {
    const v = vals[i], x = L + i * bw + bw * 0.2, cur = i === W.length - 1;
    return `<rect class="wb" data-i="${i}" x="${x.toFixed(1)}" y="${y(v).toFixed(1)}" width="${(bw * 0.6).toFixed(1)}" height="${Math.max(0, T + ph - y(v)).toFixed(1)}" rx="2" fill="${cur ? "var(--accent)" : "var(--text)"}" opacity="${cur ? 1 : 0.85}"/>
      <rect class="wbhit" data-i="${i}" x="${(L + i * bw).toFixed(1)}" y="${T}" width="${bw.toFixed(1)}" height="${ph}" fill="transparent"/>
      ${i % 2 === 0 ? `<text x="${(L + i * bw + bw / 2).toFixed(1)}" y="${Ht - 5}" text-anchor="middle">${new Date(w.week + "T12:00").toLocaleDateString("en-GB", { day: "numeric", month: "short" })}</text>` : ""}`;
  }).join("");
  $("#wcsvg").innerHTML = `<svg viewBox="0 0 ${Wd} ${Ht}" class="wcs">${g}${bars}</svg>`;
  const show = (i) => {
    $("#wcval").textContent = fmt(vals[i]);
    $("#wclbl").textContent = i === W.length - 1 ? "this week" : `week of ${new Date(W[i].week + "T12:00").toLocaleDateString("en-GB", { day: "numeric", month: "short" })}`;
    view.querySelectorAll(".wb").forEach((r) => r.setAttribute("opacity", +r.dataset.i === i ? 1 : 0.55));
  };
  show(W.length - 1);
  view.querySelectorAll(".wbhit").forEach((r) => r.addEventListener("click", () => show(+r.dataset.i)));
}
