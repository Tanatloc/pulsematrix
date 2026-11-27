"""Fill a Pulse database with 4 weeks of synthetic health data (UI testing only)."""
import datetime as dt
import json
import math
import random
import sys
from zoneinfo import ZoneInfo

sys.path.insert(0, ".")
from app.store import Store

random.seed(3)
tz = ZoneInfo("Europe/Brussels")
s = Store(sys.argv[1] if len(sys.argv) > 1 else "data")
today = dt.datetime.now(tz).date()
samples, steps, recs = [], [], []
for d in range(28, -1, -1):
    day = today - dt.timedelta(days=d)
    mid = dt.datetime.combine(day, dt.time(), tz)
    bed = mid - dt.timedelta(hours=random.uniform(0.3, 1.8))
    wake = mid + dt.timedelta(hours=random.uniform(6.6, 8.2))
    # sleep stages every 60 s
    t, stage = bed, 1
    while t < wake:
        r = random.random()
        if r < 0.04:
            stage = random.choice([2, 2, 3, 4, 1])
        samples.append(("sleep", int(t.timestamp()), stage if t > bed + dt.timedelta(minutes=12) else 1))
        t += dt.timedelta(seconds=60)
    hrv_night = random.gauss(48, 6)
    for m in range(0, int((wake - bed).total_seconds()), 300):
        samples.append(("hrv", int(bed.timestamp()) + m, round(random.gauss(hrv_night, 7), 1)))
    for m in range(0, int((wake - bed).total_seconds()), 120):
        samples.append(("resp", int(bed.timestamp()) + m, round(random.gauss(14.5, 0.8), 1)))
        if m % 600 == 0:
            samples.append(("spo2", int(bed.timestamp()) + m, random.choice([94, 95, 96, 97, 98])))
    score = int(max(40, min(95, 75 + (wake - bed).total_seconds() / 3600 * 2 - 15 + random.gauss(0, 6))))
    recs.append(("sleep_assessment", int(wake.timestamp()) + 60, {"overall_sleep_score": score, "deep_sleep_score": score - 5,
                 "rem_sleep_score": score + 3, "sleep_duration_score": score, "sleep_quality_score": score - 2,
                 "sleep_recovery_score": score + 1, "awakenings_count": random.randint(1, 6)}))
    recs.append(("hrv_summary", int(wake.timestamp()) + 120, {"weekly_average": 47, "last_night_average": round(hrv_night),
                 "last_night_5_min_high": round(hrv_night + 15), "baseline_low_upper": 38,
                 "baseline_balanced_lower": 41, "baseline_balanced_upper": 56,
                 "status": "balanced" if hrv_night > 41 else "unbalanced"}))
    recs.append(("rhr", int((mid + dt.timedelta(hours=10)).timestamp()), {"bpm": random.randint(52, 58)}))
    # the day: hr per minute, stress/bb every 3 min, cumulative steps
    bb = random.randint(20, 35)
    total = 0
    run = random.random() < 0.3
    for m in range(0, 24 * 60, 1):
        t = mid + dt.timedelta(minutes=m)
        ts = int(t.timestamp())
        asleep = t < wake or t > bed + dt.timedelta(days=1)
        exercise = run and 17 * 60 <= m < 18 * 60
        hr = (54 + random.gauss(0, 2)) if asleep else (135 + random.gauss(0, 6)) if exercise else (72 + 12 * math.sin(m / 90) + random.gauss(0, 5))
        samples.append(("hr", ts, round(hr)))
        if m % 3 == 0:
            stress = random.randint(5, 20) if asleep else (-1 if exercise else max(0, min(99, int(30 + 25 * math.sin(m / 120) + random.gauss(0, 12)))))
            if stress >= 0:
                samples.append(("stress", ts, stress))
            bb += (0.55 if asleep else (-1.2 if exercise else -0.25 * (stress / 30)))
            bb = max(5, min(100, bb))
            samples.append(("bb", ts, round(bb)))
        if not asleep and m % 15 == 0:
            total += int(random.expovariate(1 / 160)) + (1600 if exercise else 0)
            steps.append((ts, "walking", total))
        if exercise and m % 10 == 0:
            samples.append(("im_vigorous", ts, 10))
s.db.executemany("INSERT OR REPLACE INTO sample VALUES (?,?,?)", samples)
s.db.executemany("INSERT OR REPLACE INTO steps VALUES (?,?,?)", steps)
s.db.executemany("INSERT OR REPLACE INTO health_rec VALUES (?,?,?)", [(k, t, json.dumps(v)) for k, t, v in recs])
s.db.commit()
print(len(samples), "samples")
