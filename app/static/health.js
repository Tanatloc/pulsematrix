/* PulseMatrix: daily health (sleep, Energy, stress, HRV, resting HR, steps). */
"use strict";

// sleep stages in the same palette as the other charts (blue of Training, sky of Energy, purple, amber)
const STAGE_COL = { deep: "#3d8bfd", light: "#4cc3ff", rem: "#a855f7", awake: "#f5a524", unmeasurable: "#5c6270" };
const STAGE_ROW = { awake: 0, rem: 1, light: 2, deep: 3, unmeasurable: 2 };
const STRESS_COL = { rest: "#5868d8", low: "#cfae6a", medium: "#ee8a3e", high: "#ff3b4f" };
const HRV_COL = { balanced: "#2fbf71", unbalanced: "#f5a524", low: "#f97316", poor: "#ef4444", none: "#5c6270" };
const BB_COL = "#4cc3ff";

const hm = (s) => (s == null ? "–" : `${Math.floor(s / 3600)}h ${pad(Math.round((s % 3600) / 60))}m`);
const clock = (ts) => new Date(ts * 1000).toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit" });
const isoDay = (d) => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
const addDays = (day, n) => { const d = new Date(day + "T12:00:00"); d.setDate(d.getDate() + n); return isoDay(d); };
const dayLabel = (day) => {
  const today = isoDay(new Date());
  if (day === today) return "Today";
  if (day === addDays(today, -1)) return "Yesterday";
  return new Date(day + "T12:00:00").toLocaleDateString("en-GB", { weekday: "long", day: "numeric", month: "long" });
};
const scoreWord = (s) => (s == null ? "" : s >= 90 ? "Excellent" : s >= 80 ? "Good" : s >= 60 ? "Fair" : "Poor");
const stressWord = (s) => (s == null ? "" : s <= 25 ? "Rest" : s <= 50 ? "Low" : s <= 75 ? "Medium" : "High");
const hrvStatus = (h) => String(h?.status || "").toLowerCase().replace(/^hrv_status\./, "");

async function showHealth() {
  const params = new URLSearchParams(location.search);
  const today = isoDay(new Date());
  const day = params.get("day") || today;
  const [d, trend, T, AV] = await Promise.all([api(`/api/health/day/${day}`), api(`/api/health/days?days=28&end=${day}`),
    day === today ? api("/api/training").catch(() => null) : null, api("/api/available").catch(() => null)]);
  const has = (k) => !AV || AV.includes(k);
  document.title = "Health · PulseMatrix";
  const hasAny = trend.range != null;
  if (!hasAny) {
    view.innerHTML = `<div class="empty"><h2>No health data yet</h2>
      <p>Sleep, Energy, stress and HRV live in separate files on the watch<br>(<code>GARMIN/Monitor</code>, <code>Sleep</code>, <code>HRVStatus</code>, <code>Metrics</code>).</p>
      <p>They arrive automatically once the PulseMatrix app syncs your watch, or drop them on the Import page.</p>
      <a class="btn" href="/import" data-link>Import files</a></div>`;
    return;
  }
  const sl = d.sleep, hs = d.hrv_status;
  const st = hrvStatus(hs);
  const stressBar = d.stress_time ? (() => {
    const tot = Object.values(d.stress_time).reduce((a, b) => a + b, 0) || 1;
    return `<div class="stackbar">${["rest", "low", "medium", "high"].map((k) => `<i style="width:${(d.stress_time[k] / tot) * 100}%;background:${STRESS_COL[k]}"></i>`).join("")}</div>`;
  })() : "";
  const sleepBar = sl ? (() => {
    const tot = sl.stages.deep + sl.stages.light + sl.stages.rem + sl.stages.awake || 1;
    return `<div class="stackbar">${["deep", "light", "rem", "awake"].map((k) => `<i style="width:${(sl.stages[k] / tot) * 100}%;background:${STAGE_COL[k]}"></i>`).join("")}</div>`;
  })() : "";

  // Health = look back at one day: its timelines. The "how am I now" summary lives on Today,
  // the 4-week trends on each metric's own page (tap a value below).
  const chip = (href, lbl, v) => (href ? `<a class="dchip" href="${href}" data-link><span>${lbl}</span><b>${v}</b></a>` : `<button class="dchip" data-sleep><span>${lbl}</span><b>${v}</b></button>`);
  view.innerHTML = `
    <div class="daynav">
      <a class="btn icon" href="/health?day=${addDays(day, -1)}" data-link aria-label="Previous day">‹</a>
      <div><h1>${dayLabel(day)}</h1><div class="muted">${day}</div></div>
      ${day < today ? `<a class="btn icon" href="/health?day=${addDays(day, 1)}" data-link aria-label="Next day">›</a>` : `<span class="btn icon disabled">›</span>`}
    </div>
    <div class="dchips">
      ${chip(null, "Sleep", sl?.score ?? (sl ? hm(sl.asleep) : "–"))}
      ${has("bb") ? chip(`/metric/bb?day=${day}`, (d.estimated || []).includes("bb") ? "Energy · est." : "Energy", d.bb_high != null ? `${r0(d.bb_low)}–${r0(d.bb_high)}` : "–") : ""}
      ${has("stress") ? chip(`/metric/stress?day=${day}`, (d.estimated || []).includes("stress") ? "Stress · est." : "Stress", r0(d.stress_avg)) : ""}
      ${has("hrv") ? chip(`/metric/hrv?day=${day}`, "HRV", hs?.last_night_average ?? (sl?.avg_hrv != null ? Math.round(sl.avg_hrv) : "–")) : ""}
      ${chip(`/metric/rhr?day=${day}`, "Resting HR", r0(d.rhr))}
      ${chip(`/metric/steps?day=${day}`, "Steps", d.steps != null ? d.steps.toLocaleString("en-GB") : "–")}
    </div>
    <div id="hcharts"></div>`;

  const box = $("#hcharts");
  const plots = [];
  tabCleanup.push(() => plots.forEach((p) => p.destroy()));
  const W = () => box.clientWidth - 20;
  const [a0] = [Math.floor(new Date(day + "T00:00:00").getTime() / 1000)];
  const xAxis = { stroke: cv("--muted"), grid: { show: false }, ticks: { stroke: cv("--grid") }, values: (u, t) => t.map((v) => clock(v)), font: "11px system-ui", space: 60 };
  const yAxis = (fmt = (v) => v) => ({ stroke: cv("--muted"), grid: { stroke: cv("--grid") }, ticks: { show: false }, values: (u, t) => t.map(fmt), size: 40, font: "11px system-ui" });
  // every card links to the same detail page a Today tile opens, for this day
  const more = (links) => (links.length ? `<div class="cmore">${links.map(([k, l]) => `<a href="/metric/${k}?day=${day}" data-link>${l} ›</a>`).join("")}</div>` : "");
  const card = (title, vals = "", links = []) => {
    const c = document.createElement("section");
    c.className = "chart-card";
    c.innerHTML = `<header><h4>${title}</h4><div class="vals">${vals}<span class="hover"></span></div></header>${more(links)}`;
    box.append(c);
    return c;
  };
  const hover = (c, fmtFn) => [(u) => { const i = u.cursor.idx; c.querySelector(".hover").innerHTML = i == null ? "" : fmtFn(u, i); }];

  // Energy + stress
  const S = d.series;
  if (S.bb.length || S.stress.length) {
    const xs = [...new Set([...S.bb.map((p) => p[0]), ...S.stress.map((p) => p[0])])].sort((a, b) => a - b);
    const bbm = new Map(S.bb), stm = new Map(S.stress);
    const c = card((S.bb.length ? "Energy & stress" : "Stress") + ((d.estimated || []).length ? " · PulseMatrix estimate" : ""), S.bb.length ? `<span><b style="color:${BB_COL}">${r0(d.bb_high)}</b> high</span><span><b>${r0(d.bb_low)}</b> low</span>` : "", [...(S.bb.length ? [["bb", "Energy details"]] : []), ["stress", "Stress details"]]);
    const t = document.createElement("div"); c.append(t);
    c.insertAdjacentHTML("beforeend", `<div class="dots-legend">${S.bb.length ? `<span><i style="background:${BB_COL}"></i>Energy</span>` : ""}${Object.entries(STRESS_COL).map(([k, v]) => `<span><i style="background:${v}"></i>${k[0].toUpperCase() + k.slice(1)} stress</span>`).join("")}</div>`);
    const stressColor = (v) => STRESS_COL[v <= 25 ? "rest" : v <= 50 ? "low" : v <= 75 ? "medium" : "high"];
    const bars = uPlot.paths.bars({ size: [0.9, 6] });
    plots.push(new uPlot({
      width: W(), height: 190, legend: { show: false }, cursor: { points: { show: false }, drag: { x: false, y: false } },
      scales: { x: { time: false, range: [a0, a0 + 86400] }, y: { range: [0, 100] } },
      axes: [xAxis, yAxis()],
      series: [{}, { stroke: "transparent", paths: bars, points: { show: false } },
        { stroke: BB_COL, width: 2, fill: BB_COL + "33", spanGaps: true, points: { show: false } }],
      hooks: {
        draw: [(u) => { // recolour stress bars per category
          const ctx = u.ctx; const data = u.data[1];
          ctx.save();
          const bw = Math.max(1, (u.bbox.width / 480) * 0.85);
          for (let i = 0; i < data.length; i++) {
            const v = data[i]; if (v == null) continue;
            const x = u.valToPos(u.data[0][i], "x", true), y = u.valToPos(v, "y", true), y0 = u.valToPos(0, "y", true);
            ctx.fillStyle = stressColor(v); ctx.globalAlpha = 0.75; ctx.fillRect(x - bw / 2, y, bw, y0 - y);
          }
          ctx.restore();
          // redraw BB on top
        }],
        setCursor: hover(c, (u, i) => `${clock(u.data[0][i])} · BB <b>${r0(u.data[2][i])}</b>${u.data[1][i] != null ? ` · stress <b>${u.data[1][i]}</b>` : ""}`),
      },
    }, [xs, xs.map((x) => stm.get(x) ?? null), xs.map((x) => bbm.get(x) ?? null)], t));
  }
  // heart rate
  if (S.hr.length) {
    const c = card("Heart rate", `<span><b>${r0(d.rhr)}</b> resting</span><span><b>${r0(d.hr_max)}</b> max</span>`, [["rhr", "Heart rate details"]]);
    const t = document.createElement("div"); c.append(t);
    plots.push(new uPlot({
      width: W(), height: 160, legend: { show: false }, cursor: { points: { size: 6, fill: "#ff4d4f" }, drag: { x: false, y: false } },
      scales: { x: { time: false, range: [a0, a0 + 86400] }, y: { range: [Math.max(30, (d.hr_min || 40) - 10), (d.hr_max || 150) + 10] } },
      axes: [xAxis, yAxis()],
      series: [{}, { stroke: "#ff4d4f", width: 1.2, fill: "#ff4d4f22", points: { show: false } }],
      hooks: { setCursor: hover(c, (u, i) => `${clock(u.data[0][i])} · <b>${u.data[1][i]}</b> bpm`) },
    }, [S.hr.map((p) => p[0]), S.hr.map((p) => p[1])], t));
  }
  // sleep
  if (sl) {
    const c = card("Sleep", `<span><b>${clock(sl.start)}</b> – <b>${clock(sl.end)}</b></span><span><b>${hm(sl.asleep)}</b> asleep</span>`);
    $(".dchip[data-sleep]")?.addEventListener("click", () => c.scrollIntoView({ behavior: "smooth", block: "start" }));
    const tot = sl.end - sl.start;
    const rows = ["awake", "rem", "light", "deep"];
    c.insertAdjacentHTML("beforeend", `
      <div class="hyp">${hypnoSvg(sl)}</div>
      <div class="hyplegend">${["deep", "light", "rem", "awake"].map((k) => `<span><i style="background:${STAGE_COL[k]}"></i>${k === "rem" ? "REM" : k[0].toUpperCase() + k.slice(1)}</span>`).join("")}</div>
      <div class="stage-list">${["deep", "light", "rem", "awake"].map((k) => `<div><i style="background:${STAGE_COL[k]}"></i>${k === "rem" ? "REM" : k[0].toUpperCase() + k.slice(1)}<b>${hm(sl.stages[k])}</b><span>${Math.round((sl.stages[k] / (sl.asleep + sl.stages.awake || 1)) * 100)}%</span></div>`).join("")}</div>
      <div class="cols2" style="margin-top:10px">
        ${section("During sleep", [["Avg heart rate", u(sl.avg_hr, "bpm")], ["Lowest heart rate", u(sl.min_hr, "bpm")], ["Avg HRV", u(sl.avg_hrv, "ms")], ["Avg respiration", u(sl.avg_resp, "brpm", r1)], ["Avg SpO₂", u(sl.avg_spo2, "%")], ["Avg stress", r0(sl.avg_stress)], ["Energy", sl.bb_start != null ? `${r0(sl.bb_start)} → ${r0(sl.bb_end)} (+${r0(sl.bb_end - sl.bb_start)})` : null]])}
        ${sl.sleep_assessment ? section("Sleep score", [["Overall", sl.sleep_assessment.overall_sleep_score], ["Duration", sl.sleep_assessment.sleep_duration_score], ["Quality", sl.sleep_assessment.sleep_quality_score], ["Recovery", sl.sleep_assessment.sleep_recovery_score], ["Deep sleep", sl.sleep_assessment.deep_sleep_score], ["REM sleep", sl.sleep_assessment.rem_sleep_score], ["Awakenings", sl.sleep_assessment.awakenings_count]]) : ""}
      </div>`);
    if (sl.hrv && sl.hrv.length > 3) {
      const c2 = card("HRV overnight", `<span><b>${Math.round(sl.avg_hrv)}</b> ms avg</span>${hs?.last_night_5_min_high ? `<span><b>${hs.last_night_5_min_high}</b> ms 5-min high</span>` : ""}`, [["hrv", "HRV details"]]);
      const t = document.createElement("div"); c2.append(t);
      plots.push(new uPlot({
        width: W(), height: 150, legend: { show: false }, cursor: { points: { size: 6, fill: "#2fbf71" }, drag: { x: false, y: false } },
        scales: { x: { time: false } }, axes: [xAxis, yAxis()],
        series: [{}, { stroke: "#2fbf71", width: 1.5, fill: "#2fbf7122", points: { show: false } }],
        hooks: { setCursor: hover(c2, (u, i) => `${clock(u.data[0][i])} · <b>${u.data[1][i]}</b> ms`) },
      }, [sl.hrv.map((p) => p[0]), sl.hrv.map((p) => p[1])], t));
    }
  }
  if (hs && hs.baseline_balanced_lower != null) {
    const lo = hs.baseline_low_upper, bl = hs.baseline_balanced_lower, bu = hs.baseline_balanced_upper;
    const max = Math.max(bu * 1.25, hs.last_night_average || 0, hs.weekly_average || 0), min = Math.min(lo * 0.75, hs.last_night_average || 999);
    const pos = (v) => ((v - min) / (max - min)) * 100;
    box.insertAdjacentHTML("beforeend", `<section class="chart-card"><header><h4>HRV status</h4><div class="vals"><span style="color:${HRV_COL[st]}"><b style="color:inherit">${st && st !== "none" ? st[0].toUpperCase() + st.slice(1) : "Building baseline"}</b></span></div></header>
      ${st === "none" ? `<div class="zone-note">The watch needs about three weeks of nightly readings before it gives an HRV status.</div>` : ""}
      <div class="gauge"><i style="left:0;width:${pos(lo)}%;background:#ef444455"></i><i style="left:${pos(lo)}%;width:${pos(bl) - pos(lo)}%;background:#f5a52455"></i><i style="left:${pos(bl)}%;width:${pos(bu) - pos(bl)}%;background:#2fbf7155"></i><i style="left:${pos(bu)}%;right:0;background:#f5a52455"></i>
        ${hs.weekly_average ? `<b class="mark" style="left:${pos(hs.weekly_average)}%" title="7-day average"></b>` : ""}${hs.last_night_average ? `<b class="mark night" style="left:${pos(hs.last_night_average)}%" title="Last night"></b>` : ""}</div>
      <div class="dots-legend"><span><i style="background:var(--text)"></i>7-day avg ${hs.weekly_average ?? "–"} ms</span><span><i style="background:#2fbf71"></i>last night ${hs.last_night_average ?? "–"} ms</span><span>baseline ${bl}–${bu} ms</span></div></section>`);
  }
  const ro = new ResizeObserver(() => plots.forEach((p) => p.setSize({ width: W(), height: p.height })));
  ro.observe(box); tabCleanup.push(() => ro.disconnect());

  // trends
  const days = trend.days;
  // one clear card per metric: the latest value, how it compares with your average, and a line over 4 weeks
  const MIN_DAYS = 5;
  const short = (iso) => new Date(iso + "T12:00").toLocaleDateString("en-GB", { day: "numeric", month: "short" });
  const thin = [];
  const tb = (title, key, get, fmt, color, opts = {}) => {
    const vals = days.map(get);
    const pts = vals.map((v, i) => [i, v]).filter((p) => p[1] != null);
    if (pts.length < MIN_DAYS) { if (pts.length) thin.push(`${title} (${pts.length} day${pts.length === 1 ? "" : "s"})`); return ""; }
    const col = typeof color === "function" ? color(pts[pts.length - 1][1]) : color;
    const nums = pts.map((p) => p[1]);
    const avg = nums.reduce((a, b) => a + b, 0) / nums.length;
    const last = pts[pts.length - 1];
    let lo = opts.min != null ? Math.min(opts.min, ...nums) : Math.min(...nums), hi = opts.max != null ? Math.max(opts.max, ...nums) : Math.max(...nums);
    if (opts.min == null || opts.max == null) { const padv = (hi - lo || 1) * 0.15; lo = opts.min ?? lo - padv; hi = opts.max ?? hi + padv; }
    const Wd = 320, Ht = 96, n = days.length;
    const x = (i) => 6 + (i / (n - 1)) * (Wd - 12), y = (v) => 6 + (1 - (v - lo) / (hi - lo || 1)) * (Ht - 12);
    const path = pts.map((p, k) => `${k ? "L" : "M"}${x(p[0]).toFixed(1)} ${y(p[1]).toFixed(1)}`).join("");
    const diff = last[1] - avg;
    const lastDay = days[last[0]].day;
    const better = opts.lowerBetter ? diff < 0 : diff > 0;
    const note = Math.abs(diff) < (opts.same ?? avg * 0.03) ? "about your average" : `${String(fmt(Math.abs(diff))).replace(/^-/, "").replace(/^0h 0?/, "")} ${diff > 0 ? "above" : "below"} average`;
    return `<a class="trend tr2" href="/health?day=${lastDay}" data-link>
      <header><span>${title}</span><small>${lastDay === trend.days[trend.days.length - 1].day ? "latest" : short(lastDay)}</small></header>
      <div class="trv"><b>${fmt(last[1])}</b><em class="${opts.neutral ? "" : better ? "good" : "bad"}">${note}</em></div>
      <svg viewBox="0 0 ${Wd} ${Ht}" preserveAspectRatio="none" aria-hidden="true">
        <line x1="0" x2="${Wd}" y1="${y(avg).toFixed(1)}" y2="${y(avg).toFixed(1)}" stroke="var(--muted)" stroke-dasharray="3 4" stroke-width="1" vector-effect="non-scaling-stroke"/>
        <path d="${path}" fill="none" style="stroke:${col}" stroke-width="2" stroke-linejoin="round" stroke-linecap="round" vector-effect="non-scaling-stroke"/>
        ${pts.map((p) => `<circle cx="${x(p[0]).toFixed(1)}" cy="${y(p[1]).toFixed(1)}" r="${p === last ? 4 : 2.2}" style="fill:${p === last ? col : "var(--surface)"};stroke:${col}" stroke-width="1.5" vector-effect="non-scaling-stroke"/>`).join("")}
      </svg>
      <div class="trx"><span>${short(days[0].day)}</span><span>avg ${fmt(avg)} · ${pts.length} days</span><span>${short(days[n - 1].day)}</span></div></a>`;
  };
  if ($("#trends")) $("#trends").innerHTML = [
    tb("Sleep", "sleep", (x) => x.sleep?.asleep ?? null, hm, "#3d8bfd", { same: 15 * 60 }),
    tb("Sleep score", "score", (x) => x.sleep?.score ?? null, (v) => Math.round(v), "#2fbf71", { same: 3 }),
    tb("Resting heart rate", "rhr", (x) => x.rhr, (v) => Math.round(v) + " bpm", "#ff4d4f", { lowerBetter: true, same: 1.5 }),
    tb("HRV", "hrv", (x) => x.hrv_status?.last_night_average ?? x.sleep?.avg_hrv ?? null, (v) => Math.round(v) + " ms", "#2fbf71", { same: 3 }),
    tb("Stress", "stress", (x) => x.stress_avg ?? null, (v) => Math.round(v), "#f5a524", { lowerBetter: true, same: 3 }),
    tb("Energy high", "bb", (x) => x.bb_high ?? null, (v) => Math.round(v), BB_COL, { same: 5 }),
    tb("Steps", "steps", (x) => x.steps, (v) => Math.round(v).toLocaleString("en-GB"), "#9aa3b2", { same: 500 }),
  ].join("") + (thin.length ? `<p class="muted small trthin">Not enough data yet for ${thin.join(", ")}: a trend appears after ${MIN_DAYS} days.</p>` : "");
}


/* Morning brief: last night, how recovered you are, and what that means for today. */
function morningReport(d, T) {
  const sl = d.sleep, R = T.readiness, rec = T.recovery, hs = d.hrv_status;
  const st = hrvStatus(hs);
  const left = rec?.hours_left || 0;
  const score = R?.score;
  let advice, col;
  if (score == null && !sl) return "";
  if (left > 24 || (score != null && score < 25)) { advice = "Take it easy today: a walk or mobility work."; col = "#f97316"; }
  else if (left > 6 || (score != null && score < 50)) { advice = "Keep it light: an easy session, nothing hard."; col = "#f5a524"; }
  else if (score != null && score < 75) { advice = "Good for normal training."; col = "#3d8bfd"; }
  else { advice = "You are well recovered: a good day for a hard session."; col = "#2fbf71"; }
  const wk = T.weeks?.[T.weeks.length - 1];
  const items = [
    sl ? `<div><span>Sleep</span><b>${hm(sl.asleep)}</b><small>${sl.score != null ? `score ${sl.score}` : ""}${d.sleep_need ? ` · need ${hm(d.sleep_need)}` : ""}</small></div>` : "",
    hs?.last_night_average ? `<div><span>HRV</span><b>${hs.last_night_average} ms</b><small>${st && st !== "none" ? st : "building baseline"}</small></div>` : "",
    sl?.bb_end != null ? `<div><span>Energy</span><b>${Math.round(sl.bb_end)}</b><small>when you woke up</small></div>` : "",
    score != null ? `<div><span>Readiness</span><b style="color:${READY_COL[R.level]}">${score}</b><small>${R.level}</small></div>` : "",
    rec ? `<div><span>Recovery</span><b>${left > 0 ? Math.ceil(left) + " h" : "Done"}</b><small>${left > 0 ? "left" : "fully recovered"}</small></div>` : "",
    wk ? `<div><span>This week</span><b>${wk.intensity}</b><small>of 150 intensity min</small></div>` : "",
  ].join("");
  const hour = new Date().getHours();
  const hello = hour < 12 ? "Good morning" : hour < 18 ? "Good afternoon" : "Good evening";
  return `<section class="morning" style="--mc:${col}"><header><h2>${hello}</h2><p>${advice}</p></header><div class="mgrid">${items}</div></section>`;
}


/* Sleep stages through the night, drawn like the other charts: a line per stage with a soft fill
   below it (Deep at the bottom, Awake at the top). Tap a stage to read it. */
function hypnoSvg(sl) {
  const W = 340, H = 150, L = 38, B = 18, T = 4, ph = H - B - T;
  const lv = { deep: 1, light: 2, unmeasurable: 2, rem: 3, awake: 4 };
  const names = { 1: "Deep", 2: "Light", 3: "REM", 4: "Awake" };
  const tot = sl.end - sl.start || 1;
  const x = (t) => L + ((t - sl.start) / tot) * (W - L - 2);
  const y = (l) => T + ph - (l / 4) * ph;
  let g = "";
  for (let l = 1; l <= 4; l++) g += `<line x1="${L}" x2="${W}" y1="${y(l).toFixed(1)}" y2="${y(l).toFixed(1)}" stroke="var(--line-2)" stroke-dasharray="2 3"/><text x="${L - 6}" y="${(y(l) + 3.5).toFixed(1)}" text-anchor="end">${names[l]}</text>`;
  g += `<line x1="${L}" x2="${W}" y1="${y(0)}" y2="${y(0)}" stroke="var(--line-2)"/>`;
  const defs = `<defs>${Object.entries(STAGE_COL).map(([k, c]) => `<linearGradient id="hyp-${k}" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="${c}" stop-opacity=".42"/><stop offset="1" stop-color="${c}" stop-opacity=".04"/></linearGradient>`).join("")}</defs>`;
  let steps = "", prev = null;
  const segs = sl.segments.map((s, i) => {
    const k = STAGE_COL[s[2]] ? s[2] : "light", l = lv[s[2]] || 2, x0 = x(s[0]), x1 = Math.max(x0 + 0.8, x(s[1])), yl = y(l);
    if (prev && Math.abs(prev.x - x0) < 1.5) steps += `<line x1="${x0.toFixed(1)}" x2="${x0.toFixed(1)}" y1="${prev.y.toFixed(1)}" y2="${yl.toFixed(1)}" stroke="var(--line-2)" stroke-width="1"/>`;
    prev = { x: x1, y: yl };
    return `<g class="hseg" data-i="${i}"><rect x="${x0.toFixed(1)}" y="${yl.toFixed(1)}" width="${(x1 - x0).toFixed(2)}" height="${(y(0) - yl).toFixed(1)}" fill="url(#hyp-${k})"/>`
      + `<line x1="${x0.toFixed(1)}" x2="${x1.toFixed(1)}" y1="${yl.toFixed(1)}" y2="${yl.toFixed(1)}" stroke="${STAGE_COL[k]}" stroke-width="2" stroke-linecap="round"/></g>`;
  }).join("");
  const span = tot > 6 * 3600 ? 7200 : 3600, ticks = [`<text x="${L}" y="${H - 4}">${clock(sl.start)}</text>`];
  for (let t = Math.ceil((sl.start + 2400) / span) * span; t < sl.end - 2400; t += span) ticks.push(`<text x="${x(t).toFixed(1)}" y="${H - 4}" text-anchor="middle">${clock(t)}</text>`);
  ticks.push(`<text x="${W}" y="${H - 4}" text-anchor="end">${clock(sl.end)}</text>`);
  setTimeout(() => document.querySelectorAll(".hyp .hseg").forEach((r) => r.addEventListener("click", () => {
    const s = sl.segments[+r.dataset.i], card = r.closest(".chart-card");
    document.querySelectorAll(".hyp .hseg").forEach((o) => o.setAttribute("opacity", o === r ? 1 : 0.45));
    if (card) card.querySelector(".hover").innerHTML = `${names[lv[s[2]] || 2]} · <b>${clock(s[0])}–${clock(s[1])}</b> · ${hm(s[1] - s[0])}`;
  })), 0);
  return `<svg viewBox="0 0 ${W} ${H}" class="wcs">${defs}${g}${steps}${segs}${ticks.join("")}</svg>`;
}
