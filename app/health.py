"""Daily health data from Garmin FIT files (monitoring, sleep, HRV, metrics).

The watch writes these as separate files (GARMIN/Monitor, Sleep, HRVStatus,
Metrics...). Gadgetbridge fetches the same files over Bluetooth.

Logic follows Gadgetbridge's FitImporter (AGPL-3.0):
- monitoring records often only carry a 16-bit timestamp relative to the last full one;
- steps ("cycles") are cumulative per activity type and reset every day, so the
  daily total is the sum over types of the last value seen;
- stress and Body Battery share the stress_level message (negative stress = no reading).
"""
from __future__ import annotations

import datetime as dt

from .fit import FIT_EPOCH, read_messages

FIT_EPOCH_TS = FIT_EPOCH.timestamp()


def _ts(v):
    if isinstance(v, dt.datetime):
        return int(v.timestamp())
    if isinstance(v, (int, float)) and v > 0:
        # raw FIT seconds (undocumented DateTime fields come out raw)
        return int(FIT_EPOCH_TS + v) if v < 2_000_000_000 - FIT_EPOCH_TS else int(v)
    return None


def parse_health(path) -> dict:
    """Return {"samples": [(kind, ts, value)], "steps": [(ts, activity_type, steps)],
    "sleep": [...], "hrv_summary": [...], "rhr": [(ts, bpm)]}."""
    out = {"samples": [], "steps": [], "sleep_assessment": [], "sleep_summary": [],
           "daily_sleep": [], "hrv_summary": [], "rhr": [], "training_readiness": [], "sleep_need": [],
           "cal": [], "rmr": None, "tz_offset": None}
    last_mon_ts = None
    last_sleep_ts = None
    add = out["samples"].append

    for name, f in read_messages(path):
        ts = _ts(f.get("timestamp"))

        if name == "monitoring_info":
            local = f.get("local_timestamp")
            if ts and local is not None:
                lt = local if isinstance(local, (int, float)) else (
                    local.replace(tzinfo=dt.timezone.utc).timestamp() - FIT_EPOCH_TS if isinstance(local, dt.datetime) else None)
                if lt is not None:
                    out["tz_offset"] = round((FIT_EPOCH_TS + lt - ts) / 900) * 900
            if ts:
                last_mon_ts = ts
            if f.get("resting_metabolic_rate"):
                out["rmr"] = f["resting_metabolic_rate"]
                out["rmr_at"] = ts

        elif name == "monitoring":
            t16 = f.get("timestamp_16")
            if ts is None and t16 is not None and last_mon_ts is not None:
                ref = int(last_mon_ts - FIT_EPOCH_TS)
                diff = (int(t16) & 0xFFFF) - (ref & 0xFFFF)
                if diff < -32768:
                    diff += 65536
                elif diff > 32768:
                    diff -= 65536
                ts = last_mon_ts + diff
            elif ts is None:
                ts = last_mon_ts
            if ts is None:
                continue
            last_mon_ts = ts
            hr = f.get("heart_rate")
            if hr:
                add(("hr", ts, hr))
            atype = f.get("activity_type")
            if atype is None and f.get("current_activity_type_intensity") is not None:
                atype = int(f["current_activity_type_intensity"]) & 0x1F
            steps = f.get("steps")
            if steps is None and f.get("cycles") is not None:
                steps = f["cycles"] * 2
            if steps is not None:
                out["steps"].append((ts, str(atype), round(steps)))
            if f.get("active_calories") is not None:
                # cumulative active kcal per activity type since local midnight, like steps
                out["cal"].append((ts, str(atype), round(f["active_calories"])))
            for k in ("moderate_activity_minutes", "vigorous_activity_minutes"):
                if f.get(k):
                    add(("im_" + k.split("_")[0], ts, f[k]))

        elif name == "monitoring_hr_data":
            bpm = f.get("current_day_resting_heart_rate") or f.get("resting_heart_rate")
            if ts and bpm:
                out["rhr"].append((ts, bpm))

        elif name == "stress_level":
            t = _ts(f.get("stress_level_time")) or ts
            if t is None:
                continue
            s = f.get("stress_level_value")
            if s is not None and s >= 0:
                add(("stress", t, s))
            bb = f.get("body_energy")
            if bb is not None and 0 <= bb <= 100:
                add(("bb", t, bb))

        elif name == "sleep_level" and ts:
            lvl = f.get("sleep_level")
            if isinstance(lvl, str):
                lvl = {"unmeasurable": 0, "awake": 1, "light": 2, "deep": 3, "rem": 4}.get(lvl.lower())
            if lvl is not None:
                add(("sleep", ts, int(lvl)))
                last_sleep_ts = ts

        elif name == "sleep_assessment":
            if f.get("overall_sleep_score") is not None:
                # no timestamp of its own: it belongs to the sleep in the same file
                out["sleep_assessment"].append((ts or last_sleep_ts, _clean(f)))

        elif name == "sleep_summary":
            c = _clean(f)
            out["sleep_summary"].append((ts or c.get("sleep_end_timestamp_utc"), c))

        elif name == "daily_sleep":
            c = _clean(f)
            out["daily_sleep"].append((c.get("sleep_end_time") or ts, c))

        elif name == "hrv_status_summary" and ts:
            out["hrv_summary"].append((ts, _clean(f)))

        elif name == "hrv_value" and ts and f.get("value"):
            add(("hrv", ts, round(f["value"], 1)))

        elif name == "respiration_rate" and ts:
            r = f.get("respiration_rate")
            if r and r > 0:
                add(("resp", ts, round(r, 1)))

        elif name == "spo2_data" and ts:
            v = f.get("reading_spo2")
            if v and v > 0:
                add(("spo2", ts, v))

        elif name == "sleep_demand" and ts and f.get("demand"):
            # minutes of sleep the watch thinks you need tonight (base need + extra after hard days)
            out["sleep_need"].append((ts, {"need": f["demand"], "base": f.get("normal")}))

        elif name == "training_readiness" and ts:
            out["training_readiness"].append((ts, _clean(f)))

    # sleep_assessment can come before the sleep levels in the file
    out["sleep_assessment"] = [(ts or last_sleep_ts, d) for ts, d in out["sleep_assessment"]]
    return out


_TIME_KEYS = {"timestamp", "sleep_start_time", "sleep_end_time", "sleep_start_timestamp_utc",
              "sleep_end_timestamp_utc", "start_time", "end_time", "update_timestamp", "recording_timestamp"}


def _clean(f: dict) -> dict:
    out = {}
    for k, v in f.items():
        if k.startswith(("unk", "unknown")) or k.endswith("_local") or k == "local_timestamp":
            continue
        if k in _TIME_KEYS:
            v = _ts(v)
        elif isinstance(v, dt.datetime):
            v = v.timestamp()
        elif isinstance(v, (tuple, list)):
            continue
        elif hasattr(v, "name"):
            v = str(v)
        out[k] = v
    return out


def is_health(result: dict) -> bool:
    return any(result[k] for k in ("samples", "steps", "sleep_assessment", "sleep_summary",
                                   "daily_sleep", "hrv_summary", "rhr", "training_readiness", "sleep_need", "cal"))
