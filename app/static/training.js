/* PulseMatrix: training — status, readiness, VO2 max, fitness age, load, recovery, race predictions. */
"use strict";

const STATUS_COL = { Productive: "#2fbf71", Peaking: "#a855f7", Maintaining: "#3d8bfd", Recovery: "#22b8f0",
  Unproductive: "#f5a524", Overreaching: "#ef4444", Detraining: "#9aa3b2", "No status": "#5c6270" };
const LOAD_COL = { Low: "#3d8bfd", Optimal: "#2fbf71", High: "#f5a524", "Very high": "#ef4444", "No data": "#5c6270" };
const RATING_COL = { Superior: "#a855f7", Excellent: "#2fbf71", Good: "#3d8bfd", Fair: "#f5a524", Poor: "#ef4444" };
const READY_COL = { Prime: "#a855f7", High: "#2fbf71", Moderate: "#3d8bfd", Low: "#f5a524", Poor: "#ef4444" };
const FOCUS = [["low", "Low aerobic", "#3d8bfd"], ["high", "High aerobic", "#f5a524"], ["anaerobic", "Anaerobic", "#c05df0"]];
const PART_LABEL = { sleep: "Last night's sleep", recovery: "Recovery time", hrv: "HRV status", load: "Acute load", sleep_history: "Sleep, last 3 nights", stress: "Stress yesterday" };

const fmtRace = (s) => (s == null ? "–" : fmtDur(s));
const paceOf = (s, m) => (s == null ? "" : fmtDur(Math.round(s / (m / 1000))) + " /km");
const dayTs = (d) => new Date(d + "T12:00:00").getTime() / 1000;
const shortDay = (ts) => new Date(ts * 1000).toLocaleDateString("en-GB", { day: "numeric", month: "short" });

function miniChart(box, title, vals, data, opts, plots) {
  const c = document.createElement("section");
  c.className = "chart-card";
  c.innerHTML = `<header><h4>${title}</h4><div class="vals">${vals}<span class="hover"></span></div></header>`;
  box.append(c);
  const t = document.createElement("div"); c.append(t);
  const W = () => box.clientWidth - 20;
  const u = new uPlot({
    width: W(), height: opts.height || 180, legend: { show: false },
    cursor: { points: { size: 6 }, drag: { x: false, y: false } },
    scales: { x: { time: false, ...(opts.x || {}) }, y: opts.y || {} },
    axes: [
      { stroke: cv("--muted"), grid: { show: false }, ticks: { stroke: cv("--grid") }, values: (u, ts) => ts.map(shortDay), font: "11px system-ui", space: 70 },
      { stroke: cv("--muted"), grid: { stroke: cv("--grid") }, ticks: { show: false }, size: 40, font: "11px system-ui" },
    ],
    series: [{}, ...opts.series],
    hooks: {
      setCursor: [(u) => { const i = u.cursor.idx; c.querySelector(".hover").innerHTML = i == null ? "" : opts.hover(u, i); }],
      ...(opts.hooks || {}),
    },
  }, data, t);
  plots.push(u);
  if (opts.legend) c.insertAdjacentHTML("beforeend", `<div class="dots-legend">${opts.legend}</div>`);
  return c;
}

async function showTraining() {
  const T = await api("/api/training");
  document.title = "Training · PulseMatrix";
  const st = T.status, L = T.load, V = T.vo2max, FA = T.fitness_age, R = T.recovery, RD = T.readiness;
  const trendTxt = V.trend == null ? "" : V.trend > 0.2 ? `<span class="up">▲ ${V.trend}</span>` : V.trend < -0.2 ? `<span class="down">▼ ${Math.abs(V.trend)}</span>` : "steady";
  const rating = FA?.rating?.rating;
  view.innerHTML = `
    <div class="pagehead"><h1>Training</h1><a class="btn" href="/records" data-link>Records</a></div>
    <div class="hgrid">
      <div class="hcard"><span class="lbl">Training status</span>
        <b style="color:${STATUS_COL[st.name]}">${esc(st.name)}</b><small>${esc(st.text)}</small></div>
      <div class="hcard"><span class="lbl">Readiness</span>
        ${RD.score != null ? `<b style="color:${READY_COL[RD.level]}">${RD.score}</b><small>${RD.level}</small>`
          : `<b>–</b><small>Needs last night's sleep or HRV from the watch.</small>`}</div>
      <div class="hcard"><span class="lbl">VO2 max</span>
        <b>${V.value ?? "–"}</b><small>${V.value ? `${rating ? `<span style="color:${RATING_COL[rating]}">${rating}</span> · ` : ""}${V.source === "watch" ? "from watch" : "PulseMatrix estimate"} ${trendTxt}` : "Run outdoors with GPS to get one."}</small></div>
      <div class="hcard"><span class="lbl">Fitness age</span>
        <b>${FA ? Math.round(FA.value) : "–"}</b><small>${FA?.age ? `you are ${Math.floor(FA.age)}` : FA ? "add your birth date in Settings" : "needs VO2 max"}</small></div>
      <div class="hcard"><span class="lbl">Recovery</span>
        <b>${R ? (R.hours_left > 0 ? Math.ceil(R.hours_left) + "<small> h</small>" : "Ready") : "–"}</b><small>${R ? (R.hours_left > 0 ? `of ${Math.round(R.hours_total)} h after your last activity` : `recovered from your last activity`) : "no activities yet"}</small></div>
      <div class="hcard"><span class="lbl">Acute load</span>
        <b style="color:${LOAD_COL[L.status]}">${L.acute}</b><small>${L.status}${L.ratio != null ? ` · ratio ${L.ratio}` : ""} · optimal ${L.optimal[0]}–${L.optimal[1]}</small></div>
    </div>
    <div id="tcharts"></div>
    <div id="tblocks"></div>
    <details class="method"><summary>How PulseMatrix calculates this</summary>
      <p>Many watches measure VO2 max, recovery time and training impact themselves; when yours does, PulseMatrix uses those values as they are. Training load, training status, readiness, fitness age and race predictions are computed from your own data, so they work with any watch:</p>
      <ul>
        <li><b>Load</b>: heart-rate based TRIMP (Banister) per activity, from minutes × heart-rate reserve. Many watches use Firstbeat's EPOC, which is proprietary; TRIMP is the open equivalent.</li>
        <li><b>Strength workouts from Hevy</b>: session-RPE (Foster): minutes × how hard the session was. The session effort is your average set RPE minus 2 (a set at RPE 8 makes a session that feels like 6 out of 10); without RPE PulseMatrix assumes 5 (“hard”). Scaled so an easy hour of running scores the same as with heart rate. If the watch also recorded the workout, the higher of the two counts. Log RPE in Hevy to make it more accurate. Strength is not part of the load focus, which is about aerobic intensity.</li>
        <li><b>Acute / chronic load</b>: your daily load averaged over 7 and 28 days. A ratio of 0.8–1.3 is the sweet spot; above 1.5 the injury risk climbs.</li>
        <li><b>Fitness, fatigue, form</b>: the Banister model (42 and 7 days). Positive form = fresh, very negative = tired.</li>
        <li><b>VO2 max</b>: the watch's value. Runs without one get an estimate from steady running (pace cost vs heart-rate reserve), calibrated to your watch's values (×${V.calibration}, based on ${V.calibrated_on} run${V.calibrated_on === 1 ? "" : "s"}).</li>
        <li><b>Fitness age</b>: the age at which the average ${T.profile.sex === "female" ? "woman" : "man"} has your VO2 max , using the Cooper Institute VO2 max table (the average sits between Fair and Good). It never goes below 20.</li>
        <li><b>Readiness</b>: sleep score, recovery time, HRV against your baseline, acute load, sleep history and stress, weighted the way sports watches usually do.</li>
        <li><b>Race predictions</b>: Daniels' VDOT formulas, from your VO2 max (what you could run when fully trained for the distance) and from your fastest recorded efforts.</li>
      </ul></details>`;

  const box = $("#tcharts");
  const plots = [];
  tabCleanup.push(() => plots.forEach((p) => p.destroy()));
  const ro = new ResizeObserver(() => plots.forEach((p) => p.setSize({ width: box.clientWidth - 20, height: p.height })));
  ro.observe(box); tabCleanup.push(() => ro.disconnect());

  // load: daily bars + acute + chronic
  const S = L.series;
  const xs = S.map((d) => dayTs(d.day));
  if (S.some((d) => d.load > 0)) {
    miniChart(box, "Training load", `<span><b>${L.acute}</b> acute</span><span><b>${L.chronic}</b> chronic</span>`,
      [xs, S.map((d) => d.load || null), S.map((d) => d.strength || null), S.map((d) => d.acute), S.map((d) => d.chronic)], {
        series: [
          { stroke: "#ff3b5c", fill: "#ff3b5c88", paths: uPlot.paths.bars({ size: [0.6, 8] }), points: { show: false } },
          { stroke: "#c05df0", fill: "#c05df0cc", paths: uPlot.paths.bars({ size: [0.6, 8] }), points: { show: false } },
          { stroke: "#f5a524", width: 2, points: { show: false } },
          { stroke: "#3d8bfd", width: 2, dash: [5, 4], points: { show: false } },
        ],
        hover: (u, i) => `${shortDay(u.data[0][i])} · load <b>${r0(u.data[1][i] || 0)}</b>${u.data[2][i] ? ` (strength ${r0(u.data[2][i])})` : ""} · acute <b>${u.data[3][i]}</b>`,
        legend: `<span><i style="background:#ff3b5c"></i>Daily load</span><span><i style="background:#c05df0"></i>of which strength (Hevy)</span><span><i style="background:#f5a524"></i>Acute (7 d)</span><span><i style="background:#3d8bfd"></i>Chronic (28 d)</span>`,
      }, plots);
    miniChart(box, "Fitness & form", `<span><b>${L.fitness}</b> fitness</span><span><b>${L.form > 0 ? "+" : ""}${L.form}</b> form</span>`,
      [xs, S.map((d) => d.fitness), S.map((d) => d.fatigue), S.map((d) => d.form)], {
        height: 170,
        series: [
          { stroke: "#3d8bfd", width: 2, fill: "#3d8bfd22", points: { show: false } },
          { stroke: "#f97316", width: 1.5, points: { show: false } },
          { stroke: "#2fbf71", width: 2, points: { show: false } },
        ],
        hover: (u, i) => `${shortDay(u.data[0][i])} · fitness <b>${u.data[1][i]}</b> · fatigue <b>${u.data[2][i]}</b> · form <b>${u.data[3][i]}</b>`,
        legend: `<span><i style="background:#3d8bfd"></i>Fitness (42 d)</span><span><i style="background:#f97316"></i>Fatigue (7 d)</span><span><i style="background:#2fbf71"></i>Form</span>`,
      }, plots);
  }
  // VO2 max over time
  const P = V.points;
  if (P.length) {
    const vx = P.map((p) => p.t);
    const all = P.flatMap((p) => [p.watch, p.estimate]).filter((v) => v != null);
    const c = miniChart(box, "VO2 max", `<span><b>${V.value ?? "–"}</b> now</span>`,
      [vx, P.map((p) => p.watch), P.map((p) => p.estimate)], {
        height: 170, y: { range: [Math.floor(Math.min(...all) - 3), Math.ceil(Math.max(...all) + 3)] },
        x: vx.length === 1 ? { range: [vx[0] - 30 * 86400, vx[0] + 30 * 86400] } : undefined,
        series: [
          { stroke: "#2fbf71", width: 2, spanGaps: true, points: { show: true, size: 7, fill: "#2fbf71" } },
          { stroke: "#9aa3b2", width: 0, points: { show: true, size: 6, fill: "#9aa3b255" } },
        ],
        hover: (u, i) => `${shortDay(u.data[0][i])} · ${u.data[1][i] != null ? `watch <b>${u.data[1][i]}</b>` : ""}${u.data[2][i] != null ? ` · estimate <b>${u.data[2][i]}</b>` : ""}`,
        legend: `<span><i style="background:#2fbf71"></i>Watch</span><span><i style="background:#9aa3b2"></i>PulseMatrix estimate</span>`,
      }, plots);
    if (P.length === 1) c.insertAdjacentHTML("beforeend", `<div class="zone-note">One measurement so far — the trend fills in as you run.</div>`);
  }

  // blocks: readiness, focus, fitness age, races, weeks
  const blocks = [];
  if (RD.parts) {
    blocks.push(`<section class="section"><h3>Readiness factors</h3>${Object.entries(RD.parts).map(([k, v]) => `
      <div class="factor"><span>${PART_LABEL[k]}</span><div class="fbar">${v == null ? "" : `<i style="width:${v}%;" class="${v >= 50 ? "m-good" : v >= 25 ? "m-low" : "m-bad"}"></i>`}</div><b>${v == null ? "<small class=muted>–</small>" : v}</b></div>`).join("")}</section>`);
  }
  const F = T.focus;
  if (F.share) {
    blocks.push(`<section class="section"><h3>Load focus <small class="muted">last 4 weeks</small></h3>
      <p class="focus-fb">${esc(F.feedback)}</p>
      ${FOCUS.map(([k, label, col]) => { const [a, b] = F.target[k]; return `
        <div class="factor"><span>${label}</span><div class="fbar"><em style="left:${a * 100}%;width:${(b - a) * 100}%"></em><i style="width:${F.share[k] * 100}%" class="${F.share[k] >= a && F.share[k] <= b ? "m-good" : F.share[k] < a ? "m-bad" : "m-low"}"></i></div><b>${Math.round(F.share[k] * 100)}%</b></div>`; }).join("")}
      <p class="muted small">Shaded = healthy range. Most of your training should be easy (low aerobic); a little hard work goes a long way.</p></section>`);
  }
  if (FA) {
    const edges = FA.rating.edges;
    blocks.push(`<section class="section"><h3>Fitness age</h3>
      <div class="fa"><b>${Math.round(FA.value)}</b><span>${FA.age ? (FA.value < FA.age - 0.5 ? `${Math.round(FA.age - FA.value)} year${Math.round(FA.age - FA.value) === 1 ? "" : "s"} younger than you are` : FA.value > FA.age + 0.5 ? `${Math.round(FA.value - FA.age)} year${Math.round(FA.value - FA.age) === 1 ? "" : "s"} older than you are` : "the same as your age") : ""}</span></div>
      <div class="vo2scale">${["Poor", "Fair", "Good", "Excellent", "Superior"].map((n) => `<i class="${n === FA.rating.rating ? "on" : ""}" style="--c:${RATING_COL[n]}">${n}</i>`).join("")}</div>
      <p class="muted small">VO2 max for your age: Fair from ${edges[3]}, Good ${edges[2]}, Excellent ${edges[1]}, Superior ${edges[0]}.</p>
      <h4>What lowers it</h4>
      ${FA.factors.map((f) => `<div class="row"><span>${f.ok ? "✓" : "○"} ${esc(f.label)}</span><span>${f.value ?? "–"} <small class="muted">target ${esc(f.target)}</small></span></div>`).join("")}</section>`);
  }
  if (T.races.some((r) => r.from_vo2 || r.from_efforts)) {
    const B = T.race_basis;
    blocks.push(`<section class="section"><h3>Race predictions</h3>
      <table class="races"><tr><th></th><th>From VO2 max</th><th>From your efforts</th></tr>
      ${T.races.map((r) => `<tr><td>${r.label}</td><td><b>${fmtRace(r.from_vo2)}</b><small>${paceOf(r.from_vo2, r.metres)}</small></td><td><b>${fmtRace(r.from_efforts)}</b><small>${paceOf(r.from_efforts, r.metres)}</small></td></tr>`).join("")}</table>
      <p class="muted small">“From VO2 max” is what your engine allows once you are trained for the distance. “From your efforts” is based on your fastest ${B ? `${(B.metres / 1000).toFixed(1)} km (${fmtDur(B.time)}, <a href="/activity/${B.id}" data-link>${shortDay(B.start)}</a>)` : "recorded effort"} in the last 4 months — run a hard effort to make it sharper.</p></section>`);
  }
  const W = T.weeks;
  const maxI = Math.max(150, ...W.map((w) => w.intensity));
  blocks.push(`<section class="section"><h3>Active minutes <small class="muted">goal 150 / week</small></h3>
    <div class="wbars">${W.map((w) => `<div title="week of ${w.week}: ${w.moderate} moderate + ${w.vigorous} vigorous"><i style="height:${(w.intensity / maxI) * 100}%;" class="${w.intensity >= 150 ? "m-good" : "m-low"}"></i><span>${w.intensity}</span></div>`).join("")}<em style="bottom:${(150 / maxI) * 100}%"></em></div>
    <p class="muted small">From heart rate during activities: moderate ≥ 40 % of heart-rate reserve, vigorous ≥ 60 % (counts double).</p></section>`);
  $("#tblocks").innerHTML = `<div class="tgrid">${blocks.join("")}</div>`;
}
