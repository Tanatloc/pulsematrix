"""Shared: load per-minute features from a Pulse DB (last N days)."""
import sqlite3, bisect, json, datetime as dt
from zoneinfo import ZoneInfo
TZ = ZoneInfo("Europe/Brussels")

def load(path, days=150):
    d = sqlite3.connect(path)
    end = d.execute("select max(ts) from sample where kind='hr'").fetchone()[0]
    a = end - days * 86400
    ser = lambda k: d.execute("select ts,value from sample where kind=? and ts>=? order by ts", (k, a)).fetchall()
    hr, stress, bb, sleep = ser("hr"), ser("stress"), ser("bb"), ser("sleep")
    # asleep minutes: sleep level at ts covers (prev, ts]
    asleep = set()
    for (t0, _), (t1, lv) in zip(sleep, sleep[1:]):
        if t1 - t0 <= 3600 and lv in (2, 3, 4):
            for m in range(t0 // 60 + 1, t1 // 60 + 1):
                asleep.add(m)
    # steps per minute from cumulative rows
    spm = {}
    rows = d.execute("select atype,ts,steps from steps where ts>=? order by atype,ts", (a - 86400,)).fetchall()
    prev = {}
    for at, ts, s in rows:
        p = prev.get(at)
        if p and s >= p[1] and ts - p[0] <= 3600 and dt.datetime.fromtimestamp(ts, TZ).date() == dt.datetime.fromtimestamp(p[0], TZ).date():
            n = max(1, (ts - p[0]) // 60)
            for m in range(p[0] // 60 + 1, p[0] // 60 + 1 + n):
                spm[m] = spm.get(m, 0) + (s - p[1]) / n
        prev[at] = (ts, s)
    rhr = {}
    for ts, data in d.execute("select ts,data from health_rec where kind='rhr' and ts>=?", (a - 86400 * 30,)):
        rhr[dt.datetime.fromtimestamp(ts, TZ).date()] = json.loads(data)["bpm"]
    return dict(hr=hr, stress=stress, bb=bb, asleep=asleep, spm=spm, rhr=rhr, start=a, end=end)
