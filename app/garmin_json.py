"""The JSON part of Garmin's "Export your data" zip: nightly sleep and Garmin's own daily summaries.

Only used for history: days that already have data from the watch's FIT files keep that data.
- DI_CONNECT/DI-Connect-Wellness/*_sleepData.json      -> health_rec 'sleep_summary' (same shape as the FIT one)
- DI_CONNECT/DI-Connect-Aggregator/UDSFile_*.json       -> table 'daily' (steps, resting HR, kcal, stress, body battery)
"""
from __future__ import annotations

import datetime as dt
import json
import re

SLEEP_RE = re.compile(r"sleepdata\.json$", re.I)
UDS_RE = re.compile(r"udsfile_.*\.json$", re.I)


def wanted(name: str) -> bool:
    n = name.rsplit("/", 1)[-1]
    return bool(SLEEP_RE.search(n) or UDS_RE.search(n))


def _gmt(v):
    """'2024-12-25T23:12:00.0' (GMT) or epoch ms -> epoch seconds."""
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return int(v / 1000 if v > 1e11 else v)
    s = str(v).split(".")[0].rstrip("Z")
    try:
        return int(dt.datetime.fromisoformat(s).replace(tzinfo=dt.timezone.utc).timestamp())
    except ValueError:
        return None


def _day(v):
    if isinstance(v, dict):
        v = v.get("date")
    if not v:
        return None
    s = str(v)
    if re.match(r"\d{4}-\d{2}-\d{2}", s):
        return s[:10]
    for fmt in ("%b %d, %Y %I:%M:%S %p", "%b %d, %Y"):
        try:
            return dt.datetime.strptime(s, fmt).date().isoformat()
        except ValueError:
            pass
    return None


def _rows(data):
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        for v in data.values():
            if isinstance(v, list):
                return v
    return []


def import_json(store, name: str, raw: bytes) -> dict:
    try:
        data = json.loads(raw)
    except ValueError:
        return {"sleep": 0, "days": 0, "error": f"{name}: not JSON"}
    base = name.rsplit("/", 1)[-1]
    if SLEEP_RE.search(base):
        return {"sleep": _sleep(store, _rows(data)), "days": 0}
    if UDS_RE.search(base):
        return {"sleep": 0, "days": _uds(store, _rows(data))}
    return {"sleep": 0, "days": 0}


def _sleep(store, rows) -> int:
    db, n = store.db, 0
    for r in rows:
        start, end = _gmt(r.get("sleepStartTimestampGMT")), _gmt(r.get("sleepEndTimestampGMT"))
        deep, light, rem = (r.get(k) for k in ("deepSleepSeconds", "lightSleepSeconds", "remSleepSeconds"))
        if not start or not end or end <= start or not any((deep, light, rem)):
            continue
        # a FIT summary of the same night wins
        if db.execute("SELECT 1 FROM health_rec WHERE kind='sleep_summary' AND ts BETWEEN ? AND ?",
                      (end - 3 * 3600, end + 3 * 3600)).fetchone():
            continue
        ss = r.get("sleepScores") if isinstance(r.get("sleepScores"), dict) else {}
        score = ss.get("overallScore")
        if not isinstance(score, (int, float)):
            score = (ss.get("overall") or {}).get("value") if isinstance(ss.get("overall"), dict) else None
        d = {"deep_duration": (deep or 0) / 60, "light_duration": (light or 0) / 60, "rem_duration": (rem or 0) / 60,
             "awake_duration": (r.get("awakeSleepSeconds") or 0) / 60,
             "unmeasurable_duration": (r.get("unmeasurableSeconds") or 0) / 60,
             "sleep_start_timestamp_utc": start, "sleep_end_timestamp_utc": end, "sleep_score": score,
             "avg_resp": r.get("averageRespiration"), "avg_sleep_stress": r.get("avgSleepStress"), "source": "garmin_export"}
        db.execute("INSERT OR REPLACE INTO health_rec VALUES ('sleep_summary',?,?)", (end, json.dumps(d)))
        n += 1
    db.commit()
    return n


def _stat(lst, key, typ, field):
    for x in lst or []:
        if x.get(key) == typ:
            return x.get(field)
    return None


def _uds(store, rows) -> int:
    db, n = store.db, 0
    for r in rows:
        day = _day(r.get("calendarDate"))
        if not day:
            continue
        stress = _stat((r.get("allDayStress") or {}).get("aggregatorList"), "type", "TOTAL", "averageStressLevel")
        bbl = (r.get("bodyBattery") or {}).get("bodyBatteryStatList")
        d = {"steps": r.get("totalSteps"), "rhr": r.get("restingHeartRate") or r.get("currentDayRestingHeartRate"),
             "stress_avg": stress if stress is not None and stress >= 0 else None,
             "bb_high": _stat(bbl, "bodyBatteryStatType", "HIGHEST", "statsValue"),
             "bb_low": _stat(bbl, "bodyBatteryStatType", "LOWEST", "statsValue"),
             "bb_last": _stat(bbl, "bodyBatteryStatType", "MOSTRECENT", "statsValue")
             or _stat(bbl, "bodyBatteryStatType", "ENDOFDAY", "statsValue")}
        if r.get("totalKilocalories"):
            d["calories"] = {"complete": True, "total": round(r["totalKilocalories"]), "active": round(r.get("activeKilocalories") or 0),
                             "resting": round(r.get("bmrKilocalories") or 0) or None}
        mod, vig = r.get("moderateIntensityMinutes"), r.get("vigorousIntensityMinutes")
        if mod or vig:
            d["intensity"] = {"moderate": mod or 0, "vigorous": vig or 0, "total": (mod or 0) + 2 * (vig or 0)}
        d = {k: v for k, v in d.items() if v is not None}
        if len(d) <= 1 and not d.get("steps"):
            continue
        db.execute("INSERT OR REPLACE INTO daily VALUES (?,?)", (day, json.dumps(d)))
        n += 1
    db.commit()
    return n
