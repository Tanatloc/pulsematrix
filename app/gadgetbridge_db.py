"""Watches that do not write FIT files (Huawei, and later other brands): read them from Gadgetbridge's database.

Every Gadgetbridge export zip carries its database (database/Gadgetbridge). Garmin data still comes from
the FIT files in the same zip; this module only reads the brands whose data lives in the database itself,
and turns it into the same shapes the FIT readers produce, so every page in Pulse works the same.

Field meanings follow Gadgetbridge's own Huawei code (AGPL-3.0):
- HUAWEI_ACTIVITY_SAMPLE: one row per minute (TIMESTAMP .. OTHER_TIMESTAMP, seconds) with steps, kcal,
  metres, SpO2 and heart rate; -1 = not measured. Heart rate is stored as a signed byte (150 -> -106).
  Rows from the sleep sources (0x0a TruSleep, 0x0d) carry a sleep kind instead of steps.
- HUAWEI_SLEEP_STAGE_SAMPLE: one row per minute of sleep (ms), stage 1 light, 2 REM, 3 deep, 4 awake, 5 nap.
- HUAWEI_SLEEP_STATS_SAMPLE: one row per night (ms): score, bed/wake times, HRV, breathing, SpO2, baselines.
- HUAWEI_STRESS_SAMPLE: stress 1..99 at TIMESTAMP (end of the measurement, ms).
- HUAWEI_HRV_VALUE_SAMPLE: HRV in ms during the night.
- HUAWEI_WORKOUT_SUMMARY_SAMPLE / _DATA_SAMPLE: workouts (seconds) and their 5-second samples
  (speed in 0.1 m/s; heart rate signed byte).
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import logging
import math
import sqlite3
import struct

log = logging.getLogger("pulse.gadgetbridge_db")

# Huawei workout types (HuaweiWorkoutGbParser.HuaweiActivityType) -> Pulse / FIT sport names
HUAWEI_SPORT = {
    1: ("running", "generic"), 2: ("walking", "generic"), 3: ("cycling", "generic"), 4: ("hiking", "generic"),
    5: ("running", "treadmill"), 6: ("swimming", "lap_swimming"), 7: ("cycling", "indoor_cycling"),
    8: ("swimming", "open_water"), 11: ("running", "trail"), 13: ("walking", "indoor_walking"), 14: ("hiking", "generic"),
    21: ("training", "generic"), 134: ("fitness_equipment", "elliptical"), 135: ("rowing", "indoor_rowing"),
    136: ("fitness_equipment", "stair_climbing"), 137: ("training", "yoga"), 138: ("training", "pilates"),
    139: ("training", "cardio_training"), 140: ("training", "strength_training"), 141: ("cycling", "spin"),
    143: ("hiit", "generic"), 145: ("training", "cardio_training"), 146: ("training", "strength_training"),
    157: ("training", "strength_training"),
}
SLEEP_LEVEL = {1: 2, 2: 4, 3: 3, 4: 1, 5: 2}  # Huawei stage -> Pulse level (awake 1, light 2, deep 3, rem 4)
OVERLAP = 2 * 86400  # re-read the last two days: watches deliver some data late


def wanted(name: str) -> bool:
    return name.lower().replace("\\", "/").endswith("database/gadgetbridge")


def _sec(v):
    """Gadgetbridge mixes seconds and milliseconds between tables: normalise to seconds."""
    if v is None:
        return None
    v = int(v)
    return v // 1000 if v > 10_000_000_000 else v


def _u8(v):
    return None if v is None or v == -1 else (int(v) & 0xFF)


def _tables(con):
    return {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def import_db(store, path, tz, read_file=None) -> dict:
    """Read the Huawei data from a Gadgetbridge database file into Pulse. Returns counts.

    read_file(relative path) -> bytes | None gives access to the other files in the same export
    (Huawei GPS routes are separate files next to the database)."""
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    out = {"devices": 0, "samples": 0, "sleep_nights": 0, "workouts": 0}
    try:
        if "DEVICE" not in _tables(con):
            return out
        devices = [d for d in con.execute("SELECT * FROM DEVICE")
                   if (d["MANUFACTURER"] or "").lower() in ("huawei", "honor")
                   or (d["TYPE_NAME"] or "").upper().startswith(("HUAWEI", "HONOR"))]
        if not devices:
            return out
        state = store.settings().get("gb_db_import") or {}
        for d in devices:
            key = d["IDENTIFIER"] or str(d["_id"])
            since = max(0, int(state.get(key, 0)) - OVERLAP)
            n = _import_huawei(store, con, d, since, tz, read_file)
            for k in ("samples", "sleep_nights", "workouts"):
                out[k] += n[k]
            if n["last"]:
                state[key] = max(int(state.get(key, 0)), n["last"])
            out["devices"] += 1
            info = store.settings().get("devices") or {}
            info[key] = {"name": d["ALIAS"] or d["NAME"], "type": d["TYPE_NAME"], "brand": "huawei"}
            store.set_setting("devices", info)
        store.set_setting("gb_db_import", state)
        store.db.commit()
    finally:
        con.close()
    return out


def _import_huawei(store, con, dev, since, tz, read_file=None) -> dict:
    did = dev["_id"]
    tables = _tables(con)
    h = {"samples": [], "steps": [], "cal": [], "rhr": [], "sleep_assessment": [], "sleep_summary": [],
         "daily_sleep": [], "hrv_summary": [], "training_readiness": [], "sleep_need": [], "rmr": None, "tz_offset": None}
    add = h["samples"].append
    last = 0

    # ---- minute data: heart rate, SpO2, resting HR, steps and kcal (cumulative per local day, like Garmin)
    if "HUAWEI_ACTIVITY_SAMPLE" in tables:
        day_from = _local_midnight(since, tz)
        rows = con.execute("SELECT TIMESTAMP, OTHER_TIMESTAMP, STEPS, CALORIES, SPO, HEART_RATE, RESTING_HEART_RATE "
                           "FROM HUAWEI_ACTIVITY_SAMPLE WHERE DEVICE_ID=? AND TIMESTAMP>=? AND STEPS!=-1 "
                           "ORDER BY TIMESTAMP", (did, day_from)).fetchall()
        cur_day, steps, kcal, rhr_day = None, 0, 0, {}
        for r in rows:
            ts = _sec(r["TIMESTAMP"])
            if r["OTHER_TIMESTAMP"] is not None and _sec(r["OTHER_TIMESTAMP"]) < ts:
                continue  # the end marker of an interval, not a measurement
            day = dt.datetime.fromtimestamp(ts, tz).date()
            if day != cur_day:
                cur_day, steps, kcal = day, 0, 0
            end = ts + 60
            if (r["STEPS"] or 0) > 0:
                steps += r["STEPS"]
                h["steps"].append((end, "huawei", steps))
            if (r["CALORIES"] or 0) > 0:
                kcal += r["CALORIES"]
                h["cal"].append((end, "huawei", kcal))
            hr = _u8(r["HEART_RATE"])
            if hr and 25 <= hr <= 230:
                add(("hr", ts, hr))
            spo = _u8(r["SPO"])
            if spo and 70 <= spo <= 100:
                add(("spo2", ts, spo))
            rhr = _u8(r["RESTING_HEART_RATE"])
            if rhr and 25 <= rhr <= 120:
                rhr_day[day] = (ts, rhr)
            last = max(last, ts)
        h["rhr"] = sorted(rhr_day.values())

    # ---- sleep stages: Pulse reads a level as "the stage that ended at this moment"
    if "HUAWEI_SLEEP_STAGE_SAMPLE" in tables:
        rows = con.execute("SELECT TIMESTAMP, STAGE FROM HUAWEI_SLEEP_STAGE_SAMPLE WHERE DEVICE_ID=? AND TIMESTAMP>=? "
                           "ORDER BY TIMESTAMP", (did, since * 1000)).fetchall()
        prev_end = None
        for r in rows:
            ts, lvl = _sec(r["TIMESTAMP"]), SLEEP_LEVEL.get(r["STAGE"])
            if lvl is None:
                continue
            if prev_end is None or ts > prev_end:
                add(("sleep", ts, lvl))  # start of a block (its own duration is not counted)
            add(("sleep", ts + 60, lvl))
            prev_end = ts + 60
            last = max(last, ts)

    # ---- one summary per night: score, HRV with its baseline, breathing, SpO2
    if "HUAWEI_SLEEP_STATS_SAMPLE" in tables:
        nights = con.execute("SELECT * FROM HUAWEI_SLEEP_STATS_SAMPLE WHERE DEVICE_ID=? ORDER BY TIMESTAMP",
                             (did,)).fetchall()
        hrv_hist = []
        for r in nights:
            wake = _sec(r["WAKEUP_TIME"]) or _sec(r["RISING_TIME"]) or _sec(r["TIMESTAMP"])
            if r["AVG_HRV"] and r["AVG_HRV"] > 0:
                hrv_hist.append((wake, r["AVG_HRV"]))
            if wake < since:
                continue
            fall = _sec(r["TIMESTAMP"])
            if r["SLEEP_SCORE"] and r["SLEEP_SCORE"] > 0:
                h["sleep_assessment"].append((wake, {"overall_sleep_score": r["SLEEP_SCORE"], "source": "huawei",
                                                     "efficiency": r["SLEEP_EFFICIENCY"] or None,
                                                     "awakenings_count": r["WAKE_COUNT"] if r["WAKE_COUNT"] is not None and r["WAKE_COUNT"] >= 0 else None}))
            if r["AVG_HRV"] and r["AVG_HRV"] > 0:
                week = [v for t, v in hrv_hist if wake - 7 * 86400 < t <= wake]
                lo, hi = r["MIN_HRV_BASELINE"], r["MAX_HRV_BASELINE"]
                h["hrv_summary"].append((wake, {
                    "last_night_average": r["AVG_HRV"],
                    "weekly_average": round(sum(week) / len(week)) if week else None,
                    "baseline_balanced_lower": lo if lo and lo > 0 else None,
                    "baseline_balanced_upper": hi if hi and hi > 0 else None,
                    "source": "huawei"}))
            if r["AVG_BREATH_RATE"] and r["AVG_BREATH_RATE"] > 0 and fall:
                add(("resp", (fall + wake) // 2, r["AVG_BREATH_RATE"]))
            if r["AVG_OXYGEN_SATURATION"] and 70 <= r["AVG_OXYGEN_SATURATION"] <= 100 and fall:
                add(("spo2", (fall + wake) // 2, r["AVG_OXYGEN_SATURATION"]))
            last = max(last, wake)
        h["_nights"] = sum(1 for r in nights if (_sec(r["WAKEUP_TIME"]) or 0) >= since)

    # ---- stress and HRV during the day / night
    if "HUAWEI_STRESS_SAMPLE" in tables:
        for r in con.execute("SELECT TIMESTAMP, STRESS FROM HUAWEI_STRESS_SAMPLE WHERE DEVICE_ID=? AND TIMESTAMP>=?",
                             (did, since * 1000)):
            if r["STRESS"] and 0 < r["STRESS"] < 100:
                add(("stress", _sec(r["TIMESTAMP"]), r["STRESS"]))
    if "HUAWEI_HRV_VALUE_SAMPLE" in tables:
        for r in con.execute("SELECT TIMESTAMP, VALUE FROM HUAWEI_HRV_VALUE_SAMPLE WHERE DEVICE_ID=? AND TIMESTAMP>=?",
                             (did, since * 1000)):
            if r["VALUE"] and 0 < r["VALUE"] < 300:
                add(("hrv", _sec(r["TIMESTAMP"]), r["VALUE"]))

    nights = h.pop("_nights", 0)
    store._store_health(h)

    # ---- workouts
    workouts = 0
    if "HUAWEI_WORKOUT_SUMMARY_SAMPLE" in tables:
        for w in con.execute("SELECT * FROM HUAWEI_WORKOUT_SUMMARY_SAMPLE WHERE DEVICE_ID=? AND START_TIMESTAMP>=?",
                             (did, since)).fetchall():
            data = con.execute("SELECT * FROM HUAWEI_WORKOUT_DATA_SAMPLE WHERE WORKOUT_ID=? ORDER BY TIMESTAMP",
                               (w["WORKOUT_ID"],)).fetchall() if "HUAWEI_WORKOUT_DATA_SAMPLE" in tables else []
            gps = _gps_for(w, read_file)
            act = _workout(w, data, gps)
            if act:
                sid = hashlib.sha1(f"huawei:{dev['IDENTIFIER']}:{w['START_TIMESTAMP']}".encode()).hexdigest()
                store.store_activity(sid, act, "huawei")
                workouts += 1
                last = max(last, _sec(w["END_TIMESTAMP"]) or 0)
    return {"samples": len(h["samples"]), "sleep_nights": nights, "workouts": workouts, "last": last}


def _workout(w, data, gps=None) -> dict | None:
    start = _sec(w["START_TIMESTAMP"])
    if not start:
        return None
    sport, sub = HUAWEI_SPORT.get(_u8(w["TYPE"]) or 0, ("generic", "generic"))
    is_run = sport in ("running", "walking", "hiking")
    cols = {k: [] for k in ("t", "hr", "speed", "cad", "alt", "stride", "gct", "power")}
    for r in data:
        ts = _sec(r["TIMESTAMP"])
        if ts is None:
            continue
        cols["t"].append(ts - start)
        hr = _u8(r["HEART_RATE"])
        cols["hr"].append(hr if hr and 25 <= hr <= 240 else None)
        sp = r["SPEED"]
        cols["speed"].append(sp / 10 if sp is not None and sp >= 0 else None)
        cad = r["CADENCE"] if r["CADENCE"] not in (None, -1) and r["CADENCE"] > 0 else _u8(r["STEP_RATE"]) or None
        if not is_run and r["RIDE_CADENCE"] not in (None, -1):
            cad = _u8(r["RIDE_CADENCE"]) or None
        cols["cad"].append(cad)
        alt = r["ALTITUDE"]
        cols["alt"].append(alt / 10 if alt not in (None, -1) else None)
        sl = r["STEP_LENGTH"]
        cols["stride"].append(sl / 100 if sl not in (None, -1) and sl > 0 else None)
        gct = r["GROUND_CONTACT_TIME"]
        cols["gct"].append(gct if gct not in (None, -1) and gct > 0 else None)
        pw = r["CYCLING_POWER"]
        cols["power"].append(pw if pw not in (None, -1) and pw > 0 else None)
    streams = {k: v for k, v in cols.items() if any(x is not None for x in v)}
    if "t" in cols and cols["t"]:
        streams["t"] = cols["t"]
    if gps:
        if not cols["t"]:  # a watch that sent a route but no 5-second samples
            cols["t"] = [p[0] - start for p in gps]
            for k in cols:
                if k != "t":
                    cols[k] = [None] * len(cols["t"])
        lat, lon, j = [], [], 0
        for tt in cols["t"]:
            ts = start + tt
            while j + 1 < len(gps) and gps[j + 1][0] <= ts:
                j += 1
            ok = abs(gps[j][0] - ts) <= 30
            lat.append(round(gps[j][1], 6) if ok else None)
            lon.append(round(gps[j][2], 6) if ok else None)
        cols["lat"], cols["lon"] = lat, lon
        streams = {k: v for k, v in cols.items() if any(x is not None for x in v)}
        streams["t"] = cols["t"]
    hrs = [v for v in cols["hr"] if v]
    dist = w["DISTANCE"] if w["DISTANCE"] and w["DISTANCE"] > 0 else None
    dur = w["DURATION"] if w["DURATION"] and w["DURATION"] > 0 else (_sec(w["END_TIMESTAMP"]) or start) - start
    # cumulative distance from speed, so pace / best efforts / splits work like on a Garmin
    if streams.get("speed") and dist:
        d, acc = [], 0.0
        for i, s in enumerate(cols["speed"]):
            dt_ = cols["t"][i] - cols["t"][i - 1] if i else 0
            acc += (s or 0) * dt_
            d.append(acc)
        scale = dist / acc if acc else 1
        streams["dist"] = [round(x * scale, 1) for x in d]
    summary = {
        "sport": sport, "sub_sport": sub, "name": None, "start": start, "tz_offset": None,
        "distance": dist, "timer_time": dur, "elapsed_time": (_sec(w["END_TIMESTAMP"]) or start + dur) - start,
        "moving_time": None, "avg_speed": dist / dur if dist and dur else None, "max_speed": None,
        "avg_hr": round(sum(hrs) / len(hrs)) if hrs else None, "max_hr": max(hrs) if hrs else None,
        "avg_cad": None, "max_cad": None, "avg_power": None, "max_power": None, "np": None,
        "ascent": w["ELEVATION_GAIN"] / 10 if w["ELEVATION_GAIN"] not in (None, -1) else None,
        "descent": w["ELEVATION_LOSS"] / 10 if w["ELEVATION_LOSS"] not in (None, -1) else None,
        "min_alt": None, "max_alt": None,
        "calories": w["CALORIES"] / 1000 if w["CALORIES"] and w["CALORIES"] > 10000 else w["CALORIES"],
        "aerobic_te": w["WORKOUT_AEROBIC_EFFECT"] / 10 if w["WORKOUT_AEROBIC_EFFECT"] and w["WORKOUT_AEROBIC_EFFECT"] > 0 else None,
        "anaerobic_te": w["WORKOUT_ANAEROBIC_EFFECT"] / 10 if w["WORKOUT_ANAEROBIC_EFFECT"] and w["WORKOUT_ANAEROBIC_EFFECT"] > 0 else None,
        "training_load": w["WORKOUT_LOAD"] if w["WORKOUT_LOAD"] and w["WORKOUT_LOAD"] > 0 else None,
        # minutes, like Garmin (Gadgetbridge shows it as RECOVERY_TIME / 60 hours)
        "recovery_time": w["RECOVERY_TIME"] if w["RECOVERY_TIME"] and w["RECOVERY_TIME"] > 0 else None,
        "steps": w["STEP_COUNT"] if is_run and w["STEP_COUNT"] and w["STEP_COUNT"] > 0 else None,
        "device": {"product": "huawei", "software": None},
        # the watch's own VO2 max for this workout, stored like Garmin's met_max (x 65536 / 3.5)
        "vo2max": round(w["MAX_MET"] * 3.5 / 65536, 1) if w["MAX_MET"] and 10 * 65536 / 3.5 < w["MAX_MET"] < 95 * 65536 / 3.5 else None,
    }
    if hrs and cols["cad"]:
        cads = [c for c in cols["cad"] if c]
        if cads:
            summary["avg_cad"] = round(sum(cads) / len(cads))
    from .fit import _fill_from_streams
    _fill_from_streams(summary, [], streams, start)
    return {"summary": summary, "laps": [], "streams": streams}


def _local_midnight(ts, tz):
    d = dt.datetime.fromtimestamp(ts, tz).date()
    return int(dt.datetime.combine(d, dt.time(), tz).timestamp())


def _gps_for(w, read_file):
    """The route of one workout, from Gadgetbridge's raw GPS file in the same export."""
    loc = w["RAW_GPS_FILE_LOCATION"] if "RAW_GPS_FILE_LOCATION" in w.keys() else None
    if not loc or not read_file:
        return None
    # stored as an absolute phone path (/storage/emulated/0/Android/data/<app>/files/<device>/raw/GPS/x_gps.bin);
    # the export zip holds everything below .../files/ under "files/"
    rel = loc.replace("\\", "/").split("/files/", 1)[-1].lstrip("/")
    if ".." in rel.split("/"):
        return None
    data = read_file("files/" + rel)
    if not data:
        return None
    try:
        return parse_huawei_gps(data)
    except (struct.error, ValueError) as e:
        log.warning("unreadable Huawei GPS file %s: %s", rel, e)
        return None


def parse_huawei_gps(data: bytes) -> list[tuple[int, float, float, float | None]]:
    """Huawei's workout GPS file -> [(unix ts, lat, lon, alt)]. Port of Gadgetbridge's HuaweiGpsParser."""
    if len(data) < 70:
        return []
    ftype = data[0x20]
    alt_ok = (ftype & 0x03) == 0x03
    if alt_ok:
        ts, lon0, lat0, alt = struct.unpack_from("<iddd", data, 0x21)
        pos = 70
    else:
        ts, lon0, lat0 = struct.unpack_from("<idd", data, 0x21)
        alt, pos = None, 62
    rad = 0.017453292519943
    lat0, lon0 = lat0 * rad, lon0 * rad
    lat, lon, t = lat0, lon0, ts
    size = 19 if alt_ok else 15
    out = []
    while len(data) - pos > size:
        dt_, _, dlon, dlat, _, _, pause = struct.unpack_from("<hhffbbb", data, pos)
        pos += 15
        t += dt_
        lat += dlat
        lon += dlon
        if alt_ok:
            alt = struct.unpack_from("<h", data, pos)[0]
            pos += 4
        la = (lat / 6378245.0 + lat0) / rad
        lo = (lon / 6378245.0 / math.cos(lat0) + lon0) / rad
        if pause != 1 and -90 <= la <= 90 and -180 <= lo <= 180:
            out.append((t, la, lo, alt))
    return out
