/* One metric in depth: opened from a tile on Today. Today's value, today's curve, the last 4 weeks, what it means. */

const METRICS = {
  rhr: { title: "Resting heart rate", icon: "heart", unit: "bpm", col: "#ff4d4f", lowerBetter: true,
    get: (d) => d.rhr, fmt: (v) => Math.round(v), intraday: "hr", intradayTitle: "Heart rate today",
    about: "Your lowest steady heart rate of the day. It drops as your fitness grows. A rise of 4+ bpm above your normal often means stress, poor sleep, alcohol or an illness coming on." },
  hrv: { title: "HRV", icon: "hrv", unit: "ms", col: "#2fbf71",
    get: (d) => d.hrv_status?.last_night_average ?? d.sleep?.avg_hrv ?? null, fmt: (v) => Math.round(v), intraday: "hrv", intradayTitle: "HRV last night",
    about: "Heart rate variability: the small differences between heartbeats, measured while you sleep. Higher than your own normal means your body is recovered; a few nights below your range means it is still dealing with training, stress or illness. Only compare it with yourself." },
  bb: { title: "Energy", icon: "battery", unit: "", col: "#4cc3ff",
    get: (d) => d.bb_high, today: (d) => d.bb_last, headline: "now", fmt: (v) => Math.round(v), intraday: "bb", intradayTitle: "Energy today", dailyLabel: "Highest of the day", max: 100,
    about: "Your energy reserve from 0 to 100. Sleep and rest charge it; activity and stress drain it. Waking up above 70 is a good night; below 40 means you did not recharge." },
  stress: { title: "Stress", icon: "stress", unit: "", col: "#f5a524", lowerBetter: true,
    get: (d) => d.stress_avg, fmt: (v) => Math.round(v), intraday: "stress", intradayTitle: "Stress today", dailyLabel: "Daily average", max: 100, levels: true,
    colOf: (v) => STRESS_COL[v <= 25 ? "rest" : v <= 50 ? "low" : v <= 75 ? "medium" : "high"],
    about: "Measured from your heart rate variability when you are not moving. 0–25 is rest, 26–50 low, 51–75 medium, 76–100 high. Exercise itself is not counted as stress." },
  steps: { title: "Steps", icon: "steps", unit: "", col: "#9aa3b2",
    get: (d) => d.steps, fmt: (v) => Math.round(v).toLocaleString("en-GB"), goal: 8000,
    about: "Every step your watch counted. More than the number itself, what matters is moving a little throughout the day instead of sitting for hours." },
  intensity: { title: "Active minutes", icon: "bolt", unit: "min", col: "#ff9f43",
    get: (d) => d.intensity?.total ?? null, fmt: (v) => Math.round(v), weekly: 150,
    about: "Minutes of moderate activity, plus vigorous minutes counted double. Health guidelines (WHO) ask for 150 a week. Strength training logged only in Hevy does not count here unless your watch recorded it." },
  calories: { title: "Calories burned", icon: "flame", unit: "kcal", col: "#ff9f43",
    get: (d) => (d.calories?.complete ? d.calories.total : null), today: (d) => d.calories?.total, fmt: (v) => Math.round(v).toLocaleString("en-GB"),
    about: "What you burn at rest (estimated by your watch from your profile) plus what you burn by moving. Today's number grows during the day. Only days you wore the watch nearly all day are shown in the chart." },
};

async function showMetric(key) {
  const M = METRICS[key];
  if (!M) return go("/", false);
  const now = new Date();
  const realToday = `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())}`;
  // ?day= opens the same page for another day (from Health): that day takes the place of "today"
  const sel = new URLSearchParams(location.search).get("day");
  const todayIso = sel && sel < realToday ? sel : realToday;
  const isPast = todayIso !== realToday;
  const [H, T] = await Promise.all([api(`/api/health/days?days=28&end=${todayIso}`), api(`/api/health/day/${todayIso}`)]);
  document.title = `${M.title} · PulseMatrix`;
  const days = H.days;
  const short = (iso) => new Date(iso + "T12:00").toLocaleDateString("en-GB", { day: "numeric", month: "short" });
  const vals = days.map((d) => (d.day === todayIso && M.today && !isPast ? M.today(d) : M.get(d)));
  const known = vals.map((v, i) => [i, v]).filter((p) => p[1] != null);
  const last = known[known.length - 1];
  const past = known.filter((p) => days[p[0]].day !== todayIso).map((p) => p[1]);
  const avg = past.length ? past.reduce((a, b) => a + b, 0) / past.length : null;
  const u = M.unit ? `<small>${M.unit}</small>` : "";

  // headline: latest value against your 4-week average
  let vs = "";
  if (M.headline === "now" && last && !isPast) vs = `right now${T.bb_high != null ? ` · highest today ${Math.round(T.bb_high)}` : ""}`;
  else if (last && avg != null && past.length >= 5) {
    const diff = last[1] - avg;
    const same = Math.abs(diff) < Math.max(1, avg * 0.04);
    const good = M.lowerBetter ? diff < 0 : diff > 0;
    vs = same ? "about your normal" : `${M.fmt(Math.abs(diff))} ${diff > 0 ? "above" : "below"} your normal (${M.fmt(avg)})`;
    vs = `<span class="${same ? "" : good ? "good" : "bad"}">${vs}</span>`;
  }
  let lastDay = last ? days[last[0]].day : null;
  if (M.weekly) {
    // a weekly goal: the headline is this week so far
    const mon = new Date(now - ((now.getDay() + 6) % 7) * 86400e3);
    const monIso = `${mon.getFullYear()}-${pad(mon.getMonth() + 1)}-${pad(mon.getDate())}`;
    const wsum = days.reduce((a, d, i) => a + (d.day >= monIso ? vals[i] || 0 : 0), 0);
    lastDay = todayIso;
    vs = `of ${M.weekly} this week${wsum >= M.weekly ? " · goal reached" : ` · ${M.weekly - Math.round(wsum)} to go`}`;
    known.push([days.length - 1, wsum]);
  }

  // today's (or last night's) curve
  let curve = "";
  const series = M.intraday === "hrv" ? (T.sleep?.hrv || []) : M.intraday ? (T.series?.[M.intraday] || []) : [];
  if (series.length > 5) curve = `<h2 class="sechead">${isPast ? M.intradayTitle.replace(/ (today|last night)$/, "") + " · " + short(todayIso) : M.intradayTitle}</h2><section class="section nchart">${M.levels ? levelSvg(series, M.colOf) : lineSvg(series, M.col, M.max)}</section>`;
  let extra = "";
  if (key === "stress" && T.stress_time) {
    const st = T.stress_time, tot = Object.values(st).reduce((a, b) => a + b, 0) || 1;
    extra = `<section class="section"><div class="stagebar" style="margin:14px 16px 6px">${["rest", "low", "medium", "high"].map((k) => `<i style="flex:${st[k] || 0};background:${STRESS_COL[k]}"></i>`).join("")}</div>
      ${["rest", "low", "medium", "high"].map((k) => `<div class="row"><span><i class="dot" style="background:${STRESS_COL[k]}"></i>${k[0].toUpperCase() + k.slice(1)}</span><span>${hm(st[k] || 0)} · ${Math.round(((st[k] || 0) / tot) * 100)}%</span></div>`).join("")}</section>`;
  }
  if (key === "bb" && T.bb_charged != null) extra = `<section class="section"><div class="row"><span>Charged today</span><span>+${T.bb_charged}</span></div><div class="row"><span>Drained today</span><span>−${T.bb_drained}</span></div>${T.sleep?.bb_end != null ? `<div class="row"><span>When you woke up</span><span>${Math.round(T.sleep.bb_end)}</span></div>` : ""}</section>`;
  if (key === "rhr" && T.hr_min != null) extra = `<section class="section"><div class="row"><span>Lowest today</span><span>${T.hr_min} bpm</span></div><div class="row"><span>Highest today</span><span>${T.hr_max} bpm</span></div></section>`;
  if (key === "hrv" && T.hrv_status?.baseline_balanced_lower) extra = `<section class="section"><div class="row"><span>Your normal range</span><span>${T.hrv_status.baseline_balanced_lower}–${T.hrv_status.baseline_balanced_upper} ms</span></div>${T.hrv_status.weekly_average ? `<div class="row"><span>7-day average</span><span>${T.hrv_status.weekly_average} ms</span></div>` : ""}</section>`;
  if (key === "calories" && T.calories) {
    const C = T.calories, n = (v) => (v || 0).toLocaleString("en-GB");
    extra = `<section class="section"><div class="row"><span>Resting${C.complete ? "" : " (so far)"}</span><span>${n(C.resting)} kcal</span></div>
      <div class="row"><span>Active${C.estimated ? " (estimated)" : ""}</span><span>${n(C.active)} kcal</span></div>
      ${C.rmr && !C.complete ? `<div class="row"><span>Resting per full day</span><span>${n(C.rmr)} kcal</span></div>` : ""}</section>
      <section class="section"><h3>How it's counted</h3>
      <p class="muted small" style="padding:0 16px">Like Garmin: <b>resting</b> is what your body burns doing nothing at all (your resting metabolic rate), counted hour by hour through the day. ${C.rmr_source === "watch" ? "Your watch works it out" : "PulseMatrix works it out the same way Garmin watches do"}: 1.22 × the Mifflin-St Jeor formula with your weight, height, age and sex${C.rmr_source === "watch" ? "" : " from Settings (and your latest weigh-in)"}. <b>Active</b> is everything on top: steps through the day and your workouts, ${C.estimated ? "estimated from your steps and workout heart rate because your watch does not count them (within about 3% of the daily total on a Garmin)" : "as your watch measures them"}.</p></section>`;
  }
  if (key === "steps") extra = `<section class="section"><div class="row"><span>Goal</span><span>8,000</span></div><div class="row"><span>Days at goal (4 weeks)</span><span>${past.filter((v) => v >= 8000).length} of ${past.length}</span></div></section>`;

  // the last 4 weeks (or weeks, for intensity)
  let hist = "";
  if (M.weekly) {
    const wk = {};
    days.forEach((d, i) => { const dt = new Date(d.day + "T12:00"); const mon = new Date(dt - ((dt.getDay() + 6) % 7) * 86400e3); const k = mon.toISOString().slice(0, 10); wk[k] = (wk[k] || 0) + (vals[i] || 0); });
    const ws = Object.entries(wk);
    hist = `<h2 class="sechead">Per week</h2><section class="section">${ws.map(([k, v]) => `<div class="mstone"><span>Week of ${short(k)}</span><span class="ts">${Math.round(v)} / ${M.weekly}</span><div class="gbar"><i style="width:${Math.min(100, (v / M.weekly) * 100)}%"></i></div></div>`).join("")}</section>`;
  } else if (known.length >= 5) {
    hist = `<h2 class="sechead">Last 4 weeks${M.dailyLabel ? ` <small class="muted" style="font-size:12px;font-weight:400">${M.dailyLabel}</small>` : ""}</h2>
      <section class="section wchart"><div class="wchead"><div><b id="dcval"></b> <span class="muted" id="dclbl"></span></div><span class="muted small">tap a day</span></div><div id="dcsvg"></div>
      <div class="nlegend" style="padding:8px 2px 0">${avg != null ? `<span><i style="background:var(--text);height:1px"></i>your average ${M.fmt(avg)}</span>` : ""}${M.goal ? `<span><i style="background:var(--accent);height:1px"></i>goal ${M.fmt(M.goal)}</span>` : ""}${key === "hrv" && T.hrv_status?.baseline_balanced_lower ? `<span><i style="background:${M.col};opacity:.3;height:8px"></i>normal range</span>` : ""}</div></section>`;
  } else hist = `<p class="muted small" style="margin:16px 4px">A 4-week chart appears after 5 days of data (now ${known.length}).</p>`;

  view.innerHTML = `${sel ? `<a class="back" href="/health?day=${sel}" data-link>‹ ${isPast ? short(sel) : "Health"}</a>` : `<a class="back" href="/" data-link>‹ Today</a>`}
    <div class="mhead"><div class="gl">${ICON[M.icon]}<span>${M.title}</span>${lastDay && lastDay !== todayIso ? `<span class="asof">${short(lastDay)}</span>` : ""}</div>
      <div class="mbig">${known.length ? M.fmt(known[known.length - 1][1]) + u : "–"}</div><div class="mvs">${vs || (last ? "" : "No data yet")}</div></div>
    ${curve}${extra}${hist}
    <section class="section about"><h3>What this means</h3><p>${M.about}</p></section>`;
  if ($("#dcsvg")) dayChart(days.map((d, i) => ({ day: d.day, v: vals[i] })), M, avg,
    key === "hrv" && T.hrv_status?.baseline_balanced_lower ? [T.hrv_status.baseline_balanced_lower, T.hrv_status.baseline_balanced_upper] : null, todayIso, isPast);
}

/* 4 weeks, one bar per day: y-axis with round steps, dates, your average, tap a bar to read it */
function dayChart(pts, M, avg, band, todayIso, isPast) {
  const vs = pts.map((p) => p.v).filter((v) => v != null);
  const hiV = Math.max(...vs, M.goal || 0, band ? band[1] : 0);
  let lo = 0;
  if (!M.max && !M.goal && !M.weekly) { const mn = Math.min(...vs, band ? band[0] : Infinity); lo = Math.max(0, mn - (hiV - mn) * 0.6); }
  const raw = (hiV - lo) / 3 || 1, mag = 10 ** Math.floor(Math.log10(raw));
  const step = [1, 2, 2.5, 5, 10].map((m) => m * mag).find((x) => x >= raw);
  lo = Math.floor(lo / step) * step;
  const top = M.max || Math.ceil(hiV / step) * step;
  const Wd = 340, Ht = 170, L = 40, B = 20, T = 6, pw = Wd - L - 4, ph = Ht - B - T, n = pts.length, bw = pw / n;
  const y = (v) => T + ph - ((v - lo) / (top - lo || 1)) * ph;
  const tick = (v) => (v >= 10000 ? `${v / 1000}k` : M.fmt ? String(M.fmt(v)).replace(/\.0$/, "") : v);
  let g = "";
  for (let v = lo; v <= top + 1e-9; v += M.max ? 25 : step) g += `<line x1="${L}" x2="${Wd}" y1="${y(v).toFixed(1)}" y2="${y(v).toFixed(1)}" stroke="var(--line-2)"/><text x="${L - 6}" y="${(y(v) + 3.5).toFixed(1)}" text-anchor="end">${tick(+v.toFixed(4))}</text>`;
  if (band) g += `<rect x="${L}" y="${y(band[1]).toFixed(1)}" width="${pw + 4}" height="${(y(band[0]) - y(band[1])).toFixed(1)}" fill="${M.col}" opacity=".14"/>`;
  const bars = pts.map((p, i) => {
    const x = L + i * bw, cx = x + bw / 2, col = M.colOf && p.v != null ? M.colOf(p.v) : M.col;
    const d = new Date(p.day + "T12:00");
    const lab = i === n - 1 ? (isPast ? d.toLocaleDateString("en-GB", { day: "numeric", month: "short" }) : "today") : d.getDay() === 1 && i < n - 4 ? d.toLocaleDateString("en-GB", { day: "numeric", month: "short" }) : "";
    return `${p.v == null ? `<circle cx="${cx.toFixed(1)}" cy="${(T + ph - 2).toFixed(1)}" r="1.3" fill="var(--faint)"/>`
      : `<rect class="db" data-i="${i}" x="${(x + bw * 0.16).toFixed(1)}" y="${y(p.v).toFixed(1)}" width="${(bw * 0.68).toFixed(1)}" height="${Math.max(1.5, T + ph - y(p.v)).toFixed(1)}" rx="1.5" fill="${col}"/>`}
      <rect class="dbhit" data-i="${i}" x="${x.toFixed(1)}" y="${T}" width="${bw.toFixed(1)}" height="${ph}" fill="transparent"/>
      ${lab ? `<text x="${(i === n - 1 ? Wd : cx).toFixed(1)}" y="${Ht - 5}" text-anchor="${i === n - 1 ? "end" : "middle"}">${lab}</text>` : ""}`;
  }).join("");
  const lines = `${avg != null ? `<line x1="${L}" x2="${Wd}" y1="${y(avg).toFixed(1)}" y2="${y(avg).toFixed(1)}" stroke="var(--text)" stroke-dasharray="4 3" opacity=".7"/>` : ""}
    ${M.goal ? `<line x1="${L}" x2="${Wd}" y1="${y(M.goal).toFixed(1)}" y2="${y(M.goal).toFixed(1)}" stroke="var(--accent)" stroke-dasharray="4 3"/>` : ""}`;
  $("#dcsvg").innerHTML = `<svg viewBox="0 0 ${Wd} ${Ht}" class="wcs">${g}${bars}${lines}</svg>`;
  const show = (i) => {
    const p = pts[i];
    $("#dcval").textContent = p.v == null ? "no data" : `${M.fmt(p.v)}${M.unit ? " " + M.unit : ""}`;
    $("#dclbl").textContent = p.day === todayIso && !isPast ? "today" : new Date(p.day + "T12:00").toLocaleDateString("en-GB", { weekday: "short", day: "numeric", month: "short" });
    document.querySelectorAll("#dcsvg .db").forEach((r) => r.setAttribute("opacity", +r.dataset.i === i ? 1 : 0.6));
  };
  let lastI = pts.length - 1;
  while (lastI > 0 && pts[lastI].v == null) lastI--;
  show(lastI);
  document.querySelectorAll("#dcsvg .dbhit").forEach((r) => r.addEventListener("click", () => show(+r.dataset.i)));
}

/* stress over the day as thin bars coloured by level (rest / low / medium / high), like the watch shows it */
function levelSvg(series, colOf) {
  const W = 340, H = 120, L = 26, B = 16;
  const t0 = series[0][0], t1 = series[series.length - 1][0];
  const x = (t) => L + ((t - t0) / (t1 - t0 || 1)) * (W - L - 2), y = (v) => 4 + (1 - v / 100) * (H - B - 4);
  // 3-minute buckets so the bars stay readable
  const bk = new Map();
  series.forEach(([t, v]) => { const k = Math.floor(t / 180) * 180; if (!bk.has(k) || v > bk.get(k)) bk.set(k, v); });
  const bw = Math.max(0.8, ((W - L - 2) / ((t1 - t0) / 180 || 1)) * 0.85);
  let g = "";
  [25, 50, 75, 100].forEach((v) => { g += `<line x1="${L}" x2="${W}" y1="${y(v).toFixed(1)}" y2="${y(v).toFixed(1)}" stroke="var(--line-2)"/><text x="${L - 4}" y="${(y(v) + 3).toFixed(1)}" text-anchor="end">${v}</text>`; });
  const bars = [...bk].map(([t, v]) => `<rect x="${x(t).toFixed(1)}" y="${y(v).toFixed(1)}" width="${bw.toFixed(2)}" height="${(y(0) - y(v)).toFixed(1)}" fill="${colOf(v)}"/>`).join("");
  const clock = (t) => new Date(t * 1000).toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit" });
  const hours = [];
  for (let h = Math.ceil(t0 / 10800) * 10800; h < t1; h += 10800) hours.push(`<text x="${x(h).toFixed(1)}" y="${H - 3}" text-anchor="middle">${clock(h)}</text>`);
  return `<svg viewBox="0 0 ${W} ${H}" class="wcs">${g}${bars}${hours.join("")}</svg>
    <div class="nlegend" style="padding:8px 0 0">${[["rest", "Rest"], ["low", "Low"], ["medium", "Medium"], ["high", "High"]].map(([k, l]) => `<span><i style="background:${STRESS_COL[k]};height:8px;width:8px;border-radius:2px"></i>${l}</span>`).join("")}</div>`;
}

/* a line over the day: [[ts, v], ...], with a value axis and the hours */
function lineSvg(series, col, max) {
  const W = 340, H = 130, L = 30, B = 16;
  const t0 = series[0][0], t1 = series[series.length - 1][0];
  const vs = series.map((p) => p[1]);
  const mn = Math.min(...vs), mx = Math.max(...vs);
  const raw = ((max || mx) - (max ? 0 : mn)) / 3 || 1, mag = 10 ** Math.floor(Math.log10(raw));
  const step = [1, 2, 2.5, 5, 10].map((m) => m * mag).find((x) => x >= raw);
  const lo = max ? 0 : Math.floor(mn / step) * step, hi = max || Math.ceil(mx / step) * step;
  const x = (t) => L + ((t - t0) / (t1 - t0 || 1)) * (W - L - 2), y = (v) => 4 + (1 - (v - lo) / (hi - lo || 1)) * (H - B - 4);
  let g = "";
  for (let v = lo; v <= hi + 1e-9; v += step) g += `<line x1="${L}" x2="${W}" y1="${y(v).toFixed(1)}" y2="${y(v).toFixed(1)}" stroke="var(--line-2)"/><text x="${L - 4}" y="${(y(v) + 3).toFixed(1)}" text-anchor="end">${+v.toFixed(1)}</text>`;
  let d = "";
  series.forEach((p, i) => { const gap = i && p[0] - series[i - 1][0] > 1800; d += `${!i || gap ? "M" : "L"}${x(p[0]).toFixed(1)} ${y(p[1]).toFixed(1)}`; });
  const clock = (t) => new Date(t * 1000).toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit" });
  const span = t1 - t0, every = span > 12 * 3600 ? 10800 : span > 5 * 3600 ? 7200 : 3600;
  const hours = [];
  for (let h = Math.ceil(t0 / every) * every; h < t1; h += every) hours.push(`<text x="${x(h).toFixed(1)}" y="${H - 3}" text-anchor="middle">${clock(h)}</text>`);
  return `<svg viewBox="0 0 ${W} ${H}" class="wcs">${g}<path d="${d}" fill="none" stroke="${col}" stroke-width="1.6" stroke-linejoin="round"/>${hours.join("")}</svg>
    <div class="trx"><span>low ${Math.round(mn)}</span><span>high ${Math.round(mx)}</span></div>`;
}

/* one bar per day; empty days stay empty */
function barsSvg(pts, col, avg, max) {
  const W = 320, H = 110, n = pts.length, bw = W / n;
  const vs = pts.map((p) => p.v).filter((v) => v != null);
  const hi = max || Math.max(...vs) * 1.08, lo = max ? 0 : Math.max(0, Math.min(...vs) * 0.8);
  const y = (v) => H - ((v - lo) / (hi - lo || 1)) * H;
  return `<svg viewBox="0 0 ${W} ${H}" preserveAspectRatio="none" aria-hidden="true">
    ${pts.map((p, i) => p.v == null ? "" : `<rect x="${(i * bw + bw * 0.18).toFixed(1)}" y="${y(p.v).toFixed(1)}" width="${(bw * 0.64).toFixed(1)}" height="${Math.max(2, H - y(p.v)).toFixed(1)}" rx="1.5" fill="${col}" opacity="${i === n - 1 ? 1 : 0.75}"/>`).join("")}
    ${avg != null ? `<line x1="0" x2="${W}" y1="${y(avg).toFixed(1)}" y2="${y(avg).toFixed(1)}" stroke="var(--text)" stroke-dasharray="3 4" stroke-width="1" opacity=".6" vector-effect="non-scaling-stroke"/>` : ""}</svg>`;
}
