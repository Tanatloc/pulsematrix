"""Stress and Energy estimates for watches that do not measure them (from heart rate, steps and sleep).

A watch computes stress from beat-to-beat heart-rate variability; most watches without a stress
reading still log heart rate per minute. Sitting still with a heart rate well above your resting
rate is mostly stress, so:

  stress = 1.69 × (heart rate − resting HR) + 2.9      awake and still
  stress = 0.91 × (heart rate − resting HR) + 7.5      asleep
  (no stress value while moving, like the watches do)

Energy follows the same idea as the big brands: it charges while you sleep and rest calmly, and
drains with stress and exercise (one step per minute, between 5 and 100):

  asleep:              + (0.375 − 0.0005 × stress) × (1 − energy / 105)
  awake, stress < 25:  + 0.0239 × (1 − energy / 105) − 0.0179
  awake, stress ≥ 25:  − 0.0179 − 0.0019 × (stress − 25)
  moving:              − 0.0179 − 0.4026 × heart-rate reserve used

All numbers were fitted on 150 days of a Garmin Venu 3 against its own stress and Body Battery and
checked on days the fit had not seen: daily average stress within 3.4 points (same category on 3 of
4 days); Energy within 9 points per minute on average (the morning peak tends to be ~12 lower, since
a real HRV reading during sleep is not available). They are shown as estimates.
Only used for days without the watch's own values; a watch that measures them is never overridden.
"""
from __future__ import annotations

import datetime as dt
import json
import logging

log = logging.getLogger("pulse.estimate")

STEP = 180  # store a value every 3 minutes, like the watches
P = dict(cs=0.375, sp=0.0005, rc=0.0239, d0=0.0179, ds=0.0019, da=0.4026)


def _stress(hr, rest, asleep):
    v = 0.91 * (hr - rest) + 7.5 if asleep else 1.69 * (hr - rest) + 2.9
    return max(0.0, min(100.0, v))


def update(store, tz) -> int:
    """(Re)compute the estimates for recent days that lack the watch's own values. Returns rows written."""
    db = store.db
    last_hr = db.execute("SELECT MAX(ts) FROM sample WHERE kind='hr'").fetchone()[0]
    if not last_hr:
        return 0
    native = {k: db.execute("SELECT 1 FROM sample WHERE kind=? AND ts>? LIMIT 1", (k, last_hr - 86400)).fetchone() is not None
              for k in ("stress", "bb")}
    if all(native.values()):
        return 0  # the watch measures both itself
    last_est = db.execute("SELECT MAX(ts) FROM sample WHERE kind IN ('stress_est','bb_est')").fetchone()[0]
    first_hr = db.execute("SELECT MIN(ts) FROM sample WHERE kind='hr'").fetchone()[0]
    start = max(first_hr, (last_est or 0) - 2 * 86400) if last_est else first_hr
    start -= start % 60
    prof = store.profile()
    max_hr = prof.get("max_hr") or (220 - (dt.date.today().year - prof["birth_year"]) if prof.get("birth_year") else 190)

    hr = {t // 60: v for t, v in db.execute("SELECT ts, value FROM sample WHERE kind='hr' AND ts>=?", (start - 900,))}
    asleep = set()
    sl = db.execute("SELECT ts, value FROM sample WHERE kind='sleep' AND ts>=? ORDER BY ts", (start - 86400,)).fetchall()
    for (t0, _), (t1, lv) in zip(sl, sl[1:]):
        if t1 - t0 <= 3600 and lv in (2, 3, 4):
            asleep.update(range(t0 // 60 + 1, t1 // 60 + 1))
    spm: dict[int, float] = {}
    prev: dict[str, tuple] = {}
    for at, ts, s in db.execute("SELECT atype, ts, steps FROM steps WHERE ts>=? ORDER BY atype, ts", (start - 86400,)):
        p = prev.get(at)
        if p and s >= p[1] and 0 < ts - p[0] <= 3600:
            n = max(1, (ts - p[0]) // 60)
            for m in range(p[0] // 60 + 1, p[0] // 60 + 1 + n):
                spm[m] = spm.get(m, 0) + (s - p[1]) / n
        prev[at] = (ts, s)
    rhr = {}
    for ts, data in db.execute("SELECT ts, data FROM health_rec WHERE kind='rhr' AND ts>=?", (start - 30 * 86400,)):
        rhr[dt.datetime.fromtimestamp(ts, tz).date()] = json.loads(data).get("bpm")
    rest_default = prof.get("rest_hr") or 55

    def rest_for(day):
        return rhr.get(day) or rhr.get(day - dt.timedelta(days=1)) or rest_default

    # days on which the watch has its own values stay untouched
    own = {k: {dt.datetime.fromtimestamp(t, tz).date() for (t,) in db.execute(
        "SELECT ts FROM sample WHERE kind=? AND ts>=? AND ts % 3600 < 180", (k, start))} for k in ("stress", "bb")}

    r0 = db.execute("SELECT value FROM sample WHERE kind='bb_est' AND ts<=? ORDER BY ts DESC LIMIT 1", (start,)).fetchone()
    energy = r0[0] if r0 else 50.0
    rows = []
    last_v, last_m = None, -99
    for m in range(start // 60, last_hr // 60 + 1):
        if m in hr:
            last_v, last_m = hr[m], m
        h = last_v if m - last_m <= 15 else None
        if h is None:
            continue
        day = dt.datetime.fromtimestamp(m * 60, tz).date()
        rest = rest_for(day)
        sleeping = m in asleep
        moving = sum(spm.get(x, 0) for x in range(m - 3, m + 1)) >= 20
        s = _stress(h, rest, sleeping)
        if sleeping:
            d = (P["cs"] - P["sp"] * s) * (1 - energy / 105)
        elif moving:
            d = -P["d0"] - P["da"] * max(0.0, (h - rest) / max(1, max_hr - rest))
        elif s < 25:
            d = P["rc"] * (1 - energy / 105) - P["d0"]
        else:
            d = -P["d0"] - P["ds"] * (s - 25)
        energy = max(5.0, min(100.0, energy + d))
        if (m * 60) % STEP == 0:
            if not native["stress"] and day not in own["stress"] and not moving:
                rows.append(("stress_est", m * 60, round(s)))
            if not native["bb"] and day not in own["bb"]:
                rows.append(("bb_est", m * 60, round(energy)))
    db.execute("DELETE FROM sample WHERE kind IN ('stress_est','bb_est') AND ts>=?", (start,))
    db.executemany("INSERT OR REPLACE INTO sample (kind, ts, value) VALUES (?,?,?)", rows)
    db.commit()
    log.info("estimates: %d values from %s", len(rows), dt.datetime.fromtimestamp(start, tz))
    return len(rows)
