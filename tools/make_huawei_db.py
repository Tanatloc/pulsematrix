"""Simulated Huawei Watch Fit 4 data, stored exactly the way Gadgetbridge stores it.

Starts from a real (empty) Gadgetbridge database, so the tables match the app 1:1, and fills a week:
minute data (steps, kcal, metres, heart rate as signed byte, SpO2 at night, resting HR), TruSleep stages
and nightly stats (score, HRV + baseline, breathing, SpO2), stress every 30 min, HRV at night,
one outdoor run with 5-second samples and one strength session.

Usage: python3 make_huawei_db.py <real Gadgetbridge db> <out zip>
"""
import datetime as dt
import math
import random
import shutil
import sqlite3
import struct
import sys
import zipfile
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Europe/Brussels")
random.seed(4)
src, out_zip = sys.argv[1], sys.argv[2]
db_path = out_zip + ".db"
shutil.copy(src, db_path)
con = sqlite3.connect(db_path)
con.execute("INSERT INTO USER (_id, NAME, BIRTHDAY, GENDER) VALUES (1, 'sim', 0, 0) ON CONFLICT DO NOTHING")
con.execute("INSERT INTO DEVICE (_id, NAME, MANUFACTURER, IDENTIFIER, TYPE, TYPE_NAME, MODEL, ALIAS, PARENT_FOLDER) "
            "VALUES (42, 'HUAWEI WATCH FIT 4-3F2', 'Huawei', 'C4:11:AB:00:3F:21', 0, 'HUAWEIWATCHFIT4PRO', NULL, NULL, NULL)")
DEV = 42


def s8(v):  # how Gadgetbridge ends up storing a byte value above 127
    return v - 256 if v > 127 else v


def local(d, h, m=0):
    return int(dt.datetime.combine(d, dt.time(h, m), TZ).timestamp())


today = dt.datetime.now(TZ).date()
days = [today - dt.timedelta(days=i) for i in range(6, -1, -1)]
now = int(dt.datetime.now(TZ).timestamp())
act, stages, stats, stress, hrv = [], [], [], [], []

for di, d in enumerate(days):
    # ---- night before d: bed ~23:30, wake ~07:10
    bed = local(d - dt.timedelta(days=1), 23, random.randint(10, 50))
    fall = bed + random.randint(6, 18) * 60
    wake = local(d, 7, random.randint(0, 25))
    if wake > now:
        wake = None
    if wake:
        t, cyc = fall, 0
        while t < wake:
            # ~90 min cycles: light -> deep -> light -> REM, a short awake now and then
            pos = ((t - fall) // 60) % 90
            stage = 1 if pos < 25 else 3 if pos < 50 and cyc < 3 else 1 if pos < 70 else 2
            if random.random() < 0.004:
                stage = 4
            stages.append((t * 1000, stage))
            if pos == 89:
                cyc += 1
            t += 60
        avg_hrv = random.randint(42, 61)
        stats.append(dict(TIMESTAMP=fall * 1000, SLEEP_SCORE=random.randint(68, 91), BED_TIME=bed * 1000,
                          RISING_TIME=(wake + 300) * 1000, WAKEUP_TIME=wake * 1000, SLEEP_DATA_QUALITY=1,
                          DEEP_PART=random.randint(18, 27), SNORE_FREQ=0, SLEEP_LATENCY=(fall - bed) // 60,
                          SLEEP_EFFICIENCY=random.randint(88, 96), MIN_HEART_RATE=46, MAX_HEART_RATE=71,
                          MIN_OXYGEN_SATURATION=93.0, MAX_OXYGEN_SATURATION=99.0, MIN_BREATH_RATE=12.0,
                          MAX_BREATH_RATE=17.0, HRV_DAY_TO_BASELINE=0, MAX_HRV_BASELINE=62, MIN_HRV_BASELINE=41,
                          AVG_HRV=avg_hrv, BREATH_RATE_DAY_TO_BASELINE=0, MAX_BREATH_RATE_BASELINE=16,
                          MIN_BREATH_RATE_BASELINE=13, AVG_BREATH_RATE=14, OXYGEN_SATURATION_DAY_TO_BASELINE=0,
                          MAX_OXYGEN_SATURATION_BASELINE=99, MIN_OXYGEN_SATURATION_BASELINE=94,
                          AVG_OXYGEN_SATURATION=97, HEART_RATE_DAY_TO_BASELINE=0, MAX_HEART_RATE_BASELINE=58,
                          MIN_HEART_RATE_BASELINE=48, AVG_HEART_RATE=53, RDI=0, WAKE_COUNT=random.randint(0, 3),
                          TURN_OVER_COUNT=random.randint(10, 30), PREPARE_SLEEP_TIME=0, WAKE_UP_FEELING=0, SLEEP_VERSION=3))
        for t in range(fall, wake, 300):
            hrv.append((t * 1000, (t + 300) * 1000, max(20, int(random.gauss(avg_hrv, 8)))))

    # ---- the whole day d, per minute
    start = local(d, 0)
    end = min(local(d, 23, 59), now)
    rest = random.randint(49, 55)
    for t in range(start, end, 60):
        h = dt.datetime.fromtimestamp(t, TZ).hour + dt.datetime.fromtimestamp(t, TZ).minute / 60
        asleep = h < 7.2 or h > 23.5
        walking = not asleep and random.random() < (0.10 if 8 <= h <= 20 else 0.02)
        steps = random.randint(60, 115) if walking else 0
        hr = (random.randint(rest - 4, rest + 6) if asleep else
              random.randint(95, 118) if walking else random.randint(62, 84))
        spo = random.randint(95, 99) if asleep and t % 3600 < 60 else -1
        act.append((t, DEV, 1, t + 60, 0x0B, -1, 1, steps, round(steps * 0.045) if steps else 0,
                    round(steps * 0.74) if steps else 0, spo, s8(hr), rest if t % 86400 == 3 * 3600 else -1))
        if not asleep and t % 1800 == 0:
            v = max(5, min(90, int(random.gauss(32 + 10 * math.sin(h / 4), 12))))
            stress.append(((t + 60) * 1000, v, 1 if v < 30 else 2 if v < 60 else 3, t * 1000))

con.executemany("INSERT OR REPLACE INTO HUAWEI_ACTIVITY_SAMPLE (TIMESTAMP, DEVICE_ID, USER_ID, OTHER_TIMESTAMP, SOURCE, RAW_KIND, "
                "RAW_INTENSITY, STEPS, CALORIES, DISTANCE, SPO, HEART_RATE, RESTING_HEART_RATE) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", act)
con.executemany("INSERT INTO HUAWEI_SLEEP_STAGE_SAMPLE (TIMESTAMP, DEVICE_ID, USER_ID, STAGE) VALUES (?,?,?,?)",
                [(t, DEV, 1, s) for t, s in stages])
for s in stats:
    cols = ["DEVICE_ID", "USER_ID", *s]
    con.execute(f"INSERT INTO HUAWEI_SLEEP_STATS_SAMPLE ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})",
                [DEV, 1, *s.values()])
con.executemany("INSERT INTO HUAWEI_STRESS_SAMPLE (TIMESTAMP, DEVICE_ID, USER_ID, STRESS, LEVEL, START_TIME) VALUES (?,?,?,?,?,?)",
                [(t, DEV, 1, v, lv, st) for t, v, lv, st in stress])
con.executemany("INSERT INTO HUAWEI_HRV_VALUE_SAMPLE (TIMESTAMP, DEVICE_ID, USER_ID, LAST_TIMESTAMP, VALUE) VALUES (?,?,?,?,?)",
                [(t, DEV, 1, lt, v) for t, lt, v in hrv])


def workout(wid, typ, start, dur, dist, kcal, samples, gps_path=None):
    cols = [r[1] for r in con.execute("pragma table_info(HUAWEI_WORKOUT_SUMMARY_SAMPLE)")]
    row = {c: 0 for c in cols}
    row.update(WORKOUT_ID=wid, DEVICE_ID=DEV, USER_ID=1, WORKOUT_NUMBER=wid, STATUS=1, START_TIMESTAMP=start,
               END_TIMESTAMP=start + dur, CALORIES=kcal, DISTANCE=dist, STEP_COUNT=int(dist * 1.35) if dist else 0,
               TOTAL_TIME=dur * 1000, DURATION=dur, TYPE=s8(typ), RAW_DATA=None, GPX_FILE_LOCATION=None,
               ELEVATION_GAIN=180, ELEVATION_LOSS=175, WORKOUT_LOAD=96 if dist else 61, WORKOUT_AEROBIC_EFFECT=31 if dist else 24,
               WORKOUT_ANAEROBIC_EFFECT=12, RECOVERY_TIME=1080 if dist else 600, MAX_HEART_RATE_PEAK=s8(178),
               MIN_HEART_RATE_PEAK=s8(96), NEW_STEPS=0,
               MAX_MET=int(49.5 * 65536 / 3.5) if dist else 0, RAW_GPS_FILE_LOCATION=gps_path)
    for c in ("MAX_ALTITUDE", "MIN_ALTITUDE"):
        if c in row:
            row[c] = None
    con.execute(f"INSERT INTO HUAWEI_WORKOUT_SUMMARY_SAMPLE ({','.join(row)}) VALUES ({','.join('?' * len(row))})", list(row.values()))
    dcols = [r[1] for r in con.execute("pragma table_info(HUAWEI_WORKOUT_DATA_SAMPLE)")]
    for smp in samples:
        r = {c: -1 for c in dcols}
        r.update(WORKOUT_ID=wid, DATA_ERROR_HEX=None, AP=0.0, VO=0.0, GTB=0.0, VR=0.0, **smp)
        con.execute(f"INSERT INTO HUAWEI_WORKOUT_DATA_SAMPLE ({','.join(r)}) VALUES ({','.join('?' * len(r))})", list(r.values()))


def huawei_gps(start, pts):
    """Huawei's workout GPS file (what Gadgetbridge saves in raw/GPS/): header + deltas in metres."""
    rad = 0.017453292519943
    lat0, lon0 = pts[0][1], pts[0][2]
    b = bytearray(0x20) + bytes([0x03]) + struct.pack("<iddd", start, lon0, lat0, pts[0][3])
    b += bytes(70 - len(b))
    plat, plon, pt = lat0 * rad, lon0 * rad, start  # the parser's running values
    for t, la, lo, alt in pts:
        tlat = (la * rad - lat0 * rad) * 6378245.0 + lat0 * rad  # inverse of the parser's formula
        tlon = (lo * rad - lon0 * rad) * 6378245.0 * math.cos(lat0 * rad) + lon0 * rad
        b += struct.pack("<hhffbbb", t - pt, 0, tlon - plon, tlat - plat, 5, 30, 0) + struct.pack("<hh", int(alt), 0)
        plat, plon, pt = tlat, tlon, t
    return bytes(b + bytes(19))  # the parser stops one record early


# a 5.2 km run three days ago at 18:10, samples every 5 s
run_start = local(days[-4], 18, 10)
run = []
for i in range(0, 1680, 5):
    warm = min(1, i / 300)
    sp = 31 + int(3 * math.sin(i / 200)) + random.randint(-1, 1)  # 0.1 m/s -> ~3.1 m/s = 5:23 /km
    run.append(dict(TIMESTAMP=run_start + i, HEART_RATE=s8(int(118 + 42 * warm + random.randint(-3, 3))), SPEED=sp,
                    STEP_RATE=s8(162 + random.randint(-3, 3)), CADENCE=162 + random.randint(-3, 3),
                    STEP_LENGTH=112 + random.randint(-4, 4), GROUND_CONTACT_TIME=255 + random.randint(-10, 10),
                    ALTITUDE=int(10 * (24 + 6 * math.sin(i / 300)))))
# route: an oval loop (simulated, in a park), one point every 5 s along the distance run
CLAT, CLON, A, B = 51.0375, 3.7225, 1050.0, 560.0
perim = math.pi * (3 * (A + B) - math.sqrt((3 * A + B) * (A + 3 * B)))
gps_pts, d = [], 0.0
for smp in run:
    th = 2 * math.pi * (d / perim)
    gps_pts.append((smp["TIMESTAMP"], CLAT + B * math.sin(th) / 111320,
                    CLON + A * math.cos(th) / (111320 * math.cos(math.radians(CLAT))), smp["ALTITUDE"] / 10))
    d += smp["SPEED"] / 10 * 5 * 5210 / 5250
GPS_REL = "C4_11_AB_00_3F_21/raw/GPS/%d_0_1_gps.bin" % (run_start * 1000)
gps_bin = huawei_gps(run_start, gps_pts)
workout(1, 1, run_start, 1680, 5210, 412, run, "/storage/emulated/0/Android/data/eu.macromatrix.pulse/files/" + GPS_REL)
# strength training yesterday at 19:00, 52 min (type 140 = stored as a signed byte)
st_start = local(days[-2], 19, 0)
workout(2, 140, st_start, 3120, 0, 286,
        [dict(TIMESTAMP=st_start + i, HEART_RATE=s8(int(96 + 40 * abs(math.sin(i / 90))))) for i in range(0, 3120, 5)])
con.commit()
con.close()

with zipfile.ZipFile(out_zip, "w", zipfile.ZIP_DEFLATED) as z:
    z.write(db_path, "database/Gadgetbridge")
    z.writestr("files/" + GPS_REL, gps_bin)
    z.writestr("gadgetbridge.json", '{"simulated": "Huawei Watch Fit 4"}')
print(f"{out_zip}: {len(act)} minutes, {len(stages)} sleep minutes, {len(stats)} nights, {len(stress)} stress, {len(hrv)} hrv, 2 workouts")
