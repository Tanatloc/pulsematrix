import statistics as st, datetime as dt, collections
from prep import load, TZ
D = load("pulse.db", 150)
hrl = D["hr"]; hr = {t // 60: v for t, v in hrl}
def smooth(m, w=5):
    v = [hr[x] for x in range(m - w + 1, m + 1) if x in hr]
    return st.fmean(v) if v else None
def corr(a, b):
    ma, mb = st.fmean(a), st.fmean(b)
    return sum((x-ma)*(y-mb) for x,y in zip(a,b)) / (sum((x-ma)**2 for x in a)*sum((y-mb)**2 for y in b))**.5
variants = {
 "raw":      lambda h, r, sl: (0.91*(h-r)+7.5) if sl else (1.69*(h-r)+2.9),
}
# fit variant with smoothed HR and per-day awake baseline (10th pct of still awake HR)
day_base = collections.defaultdict(list)
for t, v in hrl:
    m = t // 60
    if m not in D["asleep"] and sum(D["spm"].get(x, 0) for x in range(m-3, m+1)) < 20:
        day_base[dt.datetime.fromtimestamp(t, TZ).date()].append(v)
base = {k: sorted(v)[len(v)//10] for k, v in day_base.items() if len(v) > 60}
res = collections.defaultdict(lambda: collections.defaultdict(list))
for t, v in D["stress"]:
    if v < 0: continue
    m = t // 60; day = dt.datetime.fromtimestamp(t, TZ).date()
    h = smooth(m); r = D["rhr"].get(day) or D["rhr"].get(day - dt.timedelta(days=1))
    if h is None or not r: continue
    sl = m in D["asleep"]; act = sum(D["spm"].get(x, 0) for x in range(m-3, m+1)) >= 20
    if act: continue
    b = base.get(day, r + 10)
    res["garmin"][day].append(v)
    res["raw"][day].append(max(0, min(100, variants["raw"](h, r, sl))))
    res["base"][day].append(max(0, min(100, (0.9*(h-r)+7.5) if sl else (2.0*(h-b)+22))))
days = sorted(d for d in res["garmin"] if len(res["garmin"][d]) > 300)
g = [st.fmean(res["garmin"][d]) for d in days]
for k in ("raw", "base"):
    p = [st.fmean(res[k][d]) for d in days]
    cat = lambda x: 0 if x <= 25 else 1 if x <= 50 else 2 if x <= 75 else 3
    print(f"{k:5} days {len(days)} | daily avg MAE {st.fmean(abs(a-b) for a,b in zip(p,g)):.1f} | corr {corr(p,g):.2f} | same category {sum(cat(a)==cat(b) for a,b in zip(p,g))/len(days):.0%}")
print("Garmin daily avg range", round(min(g)), "-", round(max(g)), "mean", round(st.fmean(g)))
