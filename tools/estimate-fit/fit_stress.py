import sys, statistics as st, datetime as dt
from prep import load, TZ
D = load("pulse.db", 150)
hr = {t // 60: v for t, v in D["hr"]}
rows = []
for t, v in D["stress"]:
    m = t // 60
    h = hr.get(m) or hr.get(m - 1) or hr.get(m + 1)
    if h is None or v < 0: continue
    day = dt.datetime.fromtimestamp(t, TZ).date()
    r = D["rhr"].get(day) or D["rhr"].get(day - dt.timedelta(days=1))
    if not r: continue
    act = sum(D["spm"].get(x, 0) for x in range(m - 3, m + 1))
    rows.append((t, v, h, r, m in D["asleep"], act))
print(len(rows), "paired minutes")
import random; random.seed(1)
def fit(sel):
    xs = [h - r for _, _, h, r, *_ in sel]; ys = [v for _, v, *_ in sel]
    mx, my = st.fmean(xs), st.fmean(ys)
    b = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / sum((x - mx) ** 2 for x in xs)
    return b, my - b * mx
awake = [r for r in rows if not r[4] and r[5] < 20]
sleep = [r for r in rows if r[4]]
print("awake-still", len(awake), "asleep", len(sleep), "active", len(rows) - len(awake) - len(sleep))
for name, sel in (("awake", awake), ("sleep", sleep)):
    b, c = fit(sel); print(name, "slope", round(b, 2), "intercept", round(c, 1))
    pred = [max(0, min(100, b * (h - r) + c)) for _, _, h, r, *_ in sel]
    print("  MAE per minute", round(st.fmean(abs(p - v) for p, (_, v, *_) in zip(pred, sel)), 1), "| Garmin mean", round(st.fmean(v for _, v, *_ in sel), 1))
