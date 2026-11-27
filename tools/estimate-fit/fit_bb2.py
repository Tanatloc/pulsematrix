import statistics as st, datetime as dt, collections, random
from prep import load, TZ
D = load("pulse.db", 150)
hr = {t // 60: v for t, v in D["hr"]}; bb = {t // 60: v for t, v in D["bb"]}
def rest_for(day): return D["rhr"].get(day) or D["rhr"].get(day - dt.timedelta(days=1)) or 55
m0, m1 = D["start"] // 60, D["end"] // 60
# per-minute state, gaps filled with the last known heart rate (up to 15 min)
F = []; last = None; lastm = -99
for m in range(m0, m1):
    if m in hr: last, lastm = hr[m], m
    h = last if m - lastm <= 15 else None
    sl = m in D["asleep"]
    if h is None: F.append(None); continue
    r = rest_for(dt.datetime.fromtimestamp(m * 60, TZ).date())
    act = sum(D["spm"].get(x, 0) for x in range(m - 3, m + 1)) >= 20
    s = max(0, min(100, (0.91*(h-r)+7.5) if sl else (1.69*(h-r)+2.9)))
    F.append((sl, s, act, max(0, (h - r) / (195 - r))))
split = m0 + 100 * 1440
def run(p, lo, hi):
    cs, sp, rc, d0, ds, da = p
    E = 50.0; err = 0; n = 0
    for i, f in enumerate(F):
        m = m0 + i
        if f:
            sl, s, act, hrr = f
            if sl: dE = (cs - sp * s) * (1 - E / 105)
            elif act: dE = -d0 - da * hrr
            elif s < 25: dE = rc * (1 - E / 105) - d0
            else: dE = -d0 - ds * (s - 25)
            E = max(5, min(100, E + dE))
        if lo <= m < hi and m in bb and m - m0 > 2 * 1440:
            err += abs(E - bb[m]); n += 1
    return err / n
p = [0.25, 0.005, 0.05, 0.03, 0.004, 0.3]
best = run(p, m0, split); step = [x * 0.5 for x in p]
for it in range(6):
    for i in range(len(p)):
        for sgn in (1, -1):
            q = p[:]; q[i] = max(0, q[i] + sgn * step[i]); e = run(q, m0, split)
            if e < best: best, p = e, q
    step = [x * 0.6 for x in step]
print("params", [round(x, 4) for x in p], "train MAE", round(best, 1), "test MAE", round(run(p, split, m1), 1))
# daily high/low on test days
E = 50.0; sim = {}
cs, sp, rc, d0, ds, da = p
for i, f in enumerate(F):
    m = m0 + i
    if f:
        sl, s, act, hrr = f
        dE = (cs - sp*s)*(1-E/105) if sl else (-d0 - da*hrr) if act else (rc*(1-E/105) - d0) if s < 25 else (-d0 - ds*(s-25))
        E = max(5, min(100, E + dE))
    sim[m] = E
byday = collections.defaultdict(list)
for m in bb:
    if split <= m < m1 and m in sim: byday[dt.datetime.fromtimestamp(m*60, TZ).date()].append((sim[m], bb[m]))
hi = [(max(a for a,_ in v), max(b for _,b in v)) for v in byday.values() if len(v) > 600]
lo = [(min(a for a,_ in v), min(b for _,b in v)) for v in byday.values() if len(v) > 600]
print("test days", len(hi), "| high MAE", round(st.fmean(abs(a-b) for a,b in hi),1), "| low MAE", round(st.fmean(abs(a-b) for a,b in lo),1))
print("Garmin high/low", round(st.fmean(b for _,b in hi)), round(st.fmean(b for _,b in lo)), "| est", round(st.fmean(a for a,_ in hi)), round(st.fmean(a for a,_ in lo)))
