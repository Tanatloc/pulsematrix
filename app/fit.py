"""Read Garmin FIT files into plain Python structures.

fitdecode knows the public FIT profile. Garmin watches also write many
undocumented fields (sweat loss, body battery, primary benefit, sleep score,
HRV status...). Those come out of fitdecode as ``unknown_<n>``; we name and
scale them with ``garmin_profile.json`` (taken from Gadgetbridge's FIT
profile, AGPL-3.0).
"""
from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

import fitdecode

_PROFILE = json.loads((Path(__file__).parent / "garmin_profile.json").read_text())
FIT_EPOCH = dt.datetime(1989, 12, 31, tzinfo=dt.timezone.utc)


def _scaled(value, spec):
    if value is None:
        return None
    scale = spec.get("scale")
    offset = spec.get("offset")
    if isinstance(value, (int, float)) and (scale or offset):
        return value / (scale or 1) - (offset or 0)
    return value


def read_messages(path) -> list[tuple[str, dict]]:
    """Return [(message_name, {field: value})] for every data message."""
    out = []
    with fitdecode.FitReader(
        str(path),
        check_crc=fitdecode.CrcCheck.DISABLED,
        error_handling=fitdecode.ErrorHandling.WARN,
    ) as reader:
        for frame in reader:
            if not isinstance(frame, fitdecode.FitDataMessage):
                continue
            prof = _PROFILE.get(str(frame.global_mesg_num))
            name = frame.name
            if name.startswith("unknown_") and prof:
                name = prof["name"]
            fields = {}
            for f in frame.fields:
                fname = f.name
                value = f.value
                if fname.startswith("unknown_") and prof:
                    spec = prof["fields"].get(str(f.def_num))
                    if spec:
                        fname = spec["n"]
                        value = _scaled(f.raw_value, spec)
                if value is None:
                    continue
                if isinstance(value, tuple) and all(v is None for v in value):
                    continue
                fields[fname] = value
            out.append((name, fields))
    return out


# ---------------------------------------------------------------- helpers
SEMI = 180 / 2**31


def _deg(v):
    return None if v is None else round(v * SEMI, 6)


def _ts(v):
    if isinstance(v, dt.datetime):
        return v.timestamp()
    if isinstance(v, (int, float)):  # raw FIT timestamp
        return (FIT_EPOCH + dt.timedelta(seconds=v)).timestamp()
    return None


def _first(d, *keys):
    for k in keys:
        if d.get(k) is not None:
            return d[k]
    return None


PRIMARY_BENEFIT = {0: None, 1: "Recovery", 2: "Base", 3: "Tempo", 4: "Threshold",
                   5: "VO2 Max", 6: "Anaerobic", 7: "Sprint"}


def _benefit(v):
    if isinstance(v, int):
        return PRIMARY_BENEFIT.get(v)
    return v


# ---------------------------------------------------------------- activity
def parse_activity(path) -> dict | None:
    msgs = read_messages(path)
    by = {}
    for name, f in msgs:
        by.setdefault(name, []).append(f)

    file_id = (by.get("file_id") or [{}])[0]
    if file_id.get("type") not in (None, "activity") or not by.get("session"):
        return None

    sess = by["session"][0]
    sport = str(sess.get("sport", "generic"))
    sub_sport = str(sess.get("sub_sport", "generic"))
    is_run = sport in ("running", "walking", "hiking")

    # ---- records -> column streams
    cols = {k: [] for k in ("t", "lat", "lon", "alt", "hr", "cad", "speed", "dist",
                            "power", "vo", "vr", "gct", "stride", "temp", "resp")}
    t0 = None
    for r in by.get("record", []):
        ts = _ts(r.get("timestamp"))
        if ts is None:
            continue
        if t0 is None:
            t0 = ts
        cad = r.get("cadence")
        if cad is not None and is_run:
            cad = (cad + (r.get("fractional_cadence") or 0)) * 2  # strides -> steps
        cols["t"].append(round(ts - t0, 1))
        cols["lat"].append(_deg(r.get("position_lat")))
        cols["lon"].append(_deg(r.get("position_long")))
        cols["alt"].append(_first(r, "enhanced_altitude", "altitude"))
        cols["hr"].append(r.get("heart_rate"))
        cols["cad"].append(cad)
        cols["speed"].append(_first(r, "enhanced_speed", "speed"))
        cols["dist"].append(r.get("distance"))
        cols["power"].append(r.get("power"))
        vo = r.get("vertical_oscillation")
        cols["vo"].append(None if vo is None else vo / 10)  # mm -> cm
        cols["vr"].append(r.get("vertical_ratio"))
        cols["gct"].append(r.get("stance_time"))
        sl = r.get("step_length")
        cols["stride"].append(None if sl is None else sl / 1000)  # mm -> m
        cols["temp"].append(r.get("temperature"))
        cols["resp"].append(_first(r, "enhanced_respiration_rate", "respiration_rate"))
    # drop empty streams
    streams = {k: v for k, v in cols.items() if any(x is not None for x in v)}

    # ---- laps
    laps = []
    for lp in by.get("lap", []):
        laps.append({
            "start": _ts(lp.get("start_time")),
            "time": lp.get("total_timer_time"),
            "elapsed": lp.get("total_elapsed_time"),
            "dist": lp.get("total_distance"),
            "speed": _first(lp, "enhanced_avg_speed", "avg_speed"),
            "max_speed": _first(lp, "enhanced_max_speed", "max_speed"),
            "hr": lp.get("avg_heart_rate"),
            "max_hr": lp.get("max_heart_rate"),
            "cad": _run_cad(lp, "avg") if is_run else lp.get("avg_cadence"),
            "power": lp.get("avg_power"),
            "ascent": lp.get("total_ascent"),
            "descent": lp.get("total_descent"),
            "gct": lp.get("avg_stance_time"),
            "vo": _div(lp.get("avg_vertical_oscillation"), 10),
            "stride": _div(lp.get("avg_step_length"), 1000),
            "calories": lp.get("total_calories"),
        })

    # ---- heart-rate / power zone boundaries the watch used
    # Garmin's "high boundary" arrays are really the lower edge of zones 1..5
    # (verified on a Venu 3 against Connect). time_in_* is [below z1, z1..z5].
    hr_zones = power_zones = hr_zone_time = power_zone_time = None
    for z in by.get("time_in_zone", []):
        if z.get("reference_mesg") in ("session", 18):
            hr_zones = z.get("hr_zone_high_boundary") or hr_zones
            power_zones = z.get("power_zone_high_boundary") or power_zones
            hr_zone_time = z.get("time_in_hr_zone") or hr_zone_time
            power_zone_time = z.get("time_in_power_zone") or power_zone_time
            break
    zones_target = (by.get("zones_target") or [{}])[0]
    user = (by.get("user_profile") or [{}])[0]
    phys = (by.get("physiological_metrics") or [{}])[-1]
    um = (by.get("user_metrics") or [{}])[0]

    device = None
    for d in by.get("device_info", []):
        if d.get("device_index") in (0, "creator") or d.get("source_type") == "local":
            device = {
                "product": str(_first(d, "garmin_product", "product") or ""),
                "software": d.get("software_version"),
            }
            break

    begin_bb = sess.get("beginning_body_battery")
    end_bb = sess.get("ending_body_battery")
    start_ts = _ts(sess.get("start_time"))

    summary = {
        "sport": sport,
        "sub_sport": sub_sport,
        "name": sess.get("sport_profile_name"),
        "start": start_ts,
        "tz_offset": _tz_offset(by),
        "distance": sess.get("total_distance"),
        "timer_time": sess.get("total_timer_time"),
        "elapsed_time": sess.get("total_elapsed_time"),
        "moving_time": sess.get("total_moving_time"),
        "avg_speed": _first(sess, "enhanced_avg_speed", "avg_speed"),
        "max_speed": _first(sess, "enhanced_max_speed", "max_speed"),
        "avg_hr": sess.get("avg_heart_rate"),
        "max_hr": sess.get("max_heart_rate"),
        "avg_cad": _run_cad(sess, "avg") if is_run else sess.get("avg_cadence"),
        "max_cad": _run_cad(sess, "max") if is_run else sess.get("max_cadence"),
        "avg_power": sess.get("avg_power"),
        "max_power": sess.get("max_power"),
        "np": sess.get("normalized_power"),
        "ascent": sess.get("total_ascent"),
        "descent": sess.get("total_descent"),
        "min_alt": _first(sess, "enhanced_min_altitude", "min_altitude"),
        "max_alt": _first(sess, "enhanced_max_altitude", "max_altitude"),
        "calories": sess.get("total_calories"),
        "resting_calories": sess.get("metabolic_calories"),
        "sweat_loss": sess.get("estimated_sweat_loss"),
        "aerobic_te": _first(sess, "total_training_effect") or phys.get("aerobic_effect") or None,
        "anaerobic_te": _first(sess, "total_anaerobic_training_effect") or phys.get("anaerobic_effect") or None,
        "training_load": sess.get("training_load_peak"),
        "primary_benefit": _benefit(_first(sess, "primary_benefit") or phys.get("primary_benefit")),
        "bb_start": begin_bb,
        "bb_end": end_bb,
        "bb_impact": (end_bb - begin_bb) if begin_bb is not None and end_bb is not None else None,
        "avg_vo": _div(sess.get("avg_vertical_oscillation"), 10),
        "avg_vr": sess.get("avg_vertical_ratio"),
        "avg_gct": sess.get("avg_stance_time"),
        "avg_gct_balance": sess.get("avg_stance_time_balance"),
        "avg_stride": _div(sess.get("avg_step_length"), 1000),
        "avg_resp": _first(sess, "enhanced_avg_respiration_rate", "avg_respiration_rate"),
        "avg_temp": sess.get("avg_temperature"),
        "steps": (sess.get("total_strides") * 2) if is_run and sess.get("total_strides") else None,
        # met_max is stored with scale 65536/3.5, so the scaled value is already ml/kg/min
        "vo2max": phys.get("met_max") and round(phys["met_max"], 1),
        "recovery_time": phys.get("recovery_time"),
        "lactate_hr": phys.get("lactate_threshold_heart_rate"),
        "intensity_moderate": sess.get("moderate_activity_minutes"),
        "intensity_vigorous": sess.get("vigorous_activity_minutes"),
        "start_lat": _deg(sess.get("start_position_lat")),
        "start_lon": _deg(sess.get("start_position_long")),
        "hr_zones": list(hr_zones) if hr_zones else None,
        "hr_zone_time": [round(v or 0) for v in hr_zone_time] if hr_zone_time else None,
        "power_zone_time": [round(v or 0) for v in power_zone_time] if power_zone_time else None,
        "power_zones": list(power_zones) if power_zones else None,
        "max_hr_setting": _first(zones_target, "max_heart_rate") or None,
        "threshold_hr": zones_target.get("threshold_heart_rate") or None,
        "ftp": zones_target.get("functional_threshold_power") or None,
        "resting_hr": user.get("resting_heart_rate") or None,
        "weight": user.get("weight"),
        "device": device,
        "watch_best": [{"distance": b.get("distance") or None, "time": b.get("time")}
                       for b in by.get("best_effort", []) if b.get("time")] or None,
        # who you are, as the watch knows it (used to prefill the profile)
        "profile": {k: v for k, v in {
            "sex": {1: "male", 0: "female", "male": "male", "female": "female"}.get(user.get("gender")),
            "birth_year": int(user["year_of_birth"]) if user.get("year_of_birth") else None,
            "birth_month": user.get("birth_month"), "birth_day": user.get("birth_day"),
            "height": user.get("height") or um.get("height"),
            "weight": user.get("weight") or um.get("weight"),
            "max_hr": um.get("max_hr") or (_first(zones_target, "max_heart_rate") or None),
        }.items() if v} or None,
    }
    _fill_from_streams(summary, laps, streams, t0)
    return {"summary": summary, "laps": laps, "streams": streams, "sets": parse_sets(by)}


def _avg(vals):
    vals = [v for v in vals if v is not None]
    return sum(vals) / len(vals) if vals else None


def _max(vals):
    vals = [v for v in vals if v is not None]
    return max(vals) if vals else None


def _fill_from_streams(s, laps, st, t0):
    """Fill gaps the session/lap messages left, from per-second records."""
    def col(k):
        return st.get(k) or []

    def moving(k):  # ignore standing still for averages like power / dynamics
        sp = col("speed")
        return [v for i, v in enumerate(col(k)) if not sp or (sp[i] or 0) > 0.5]

    fills = {
        "avg_power": lambda: _round(_avg(moving("power"))),
        "max_power": lambda: _max(col("power")),
        "max_cad": lambda: _round(_max(col("cad"))),
        "avg_vo": lambda: _avg(moving("vo")),
        "avg_vr": lambda: _avg(moving("vr")),
        "avg_gct": lambda: _avg(moving("gct")),
        "avg_stride": lambda: _avg(moving("stride")),
        "min_alt": lambda: _min(col("alt")),
        "max_alt": lambda: _max(col("alt")),
        "max_speed": lambda: _max(col("speed")),
        "avg_temp": lambda: _avg(col("temp")),
        "start_lat": lambda: next((v for v in col("lat") if v is not None), None),
        "start_lon": lambda: next((v for v in col("lon") if v is not None), None),
    }
    for k, fn in fills.items():
        if s.get(k) is None:
            s[k] = fn()
    if s.get("moving_time") is None and col("speed"):
        t, sp = col("t"), col("speed")
        s["moving_time"] = round(sum(t[i] - t[i - 1] for i in range(1, len(t))
                                     if (sp[i] or 0) > 0.5 and 0 < t[i] - t[i - 1] <= 10), 1)

    if not t0 or not col("t"):
        return
    t = col("t")
    for lp in laps:
        if lp["start"] is None or lp["elapsed"] is None:
            continue
        a, b = lp["start"] - t0, lp["start"] - t0 + lp["elapsed"]
        idx = [i for i, ti in enumerate(t) if a <= ti <= b]
        if not idx:
            continue
        for key, stream, agg in (("power", "power", _avg), ("cad", "cad", _avg), ("gct", "gct", _avg),
                                 ("vo", "vo", _avg), ("stride", "stride", _avg), ("max_hr", "hr", _max),
                                 ("max_speed", "speed", _max)):
            if lp.get(key) is None and st.get(stream):
                v = agg([st[stream][i] for i in idx])
                lp[key] = _round(v) if key in ("power", "cad", "max_hr") else v
        if lp.get("ascent") is None and st.get("alt"):
            alts = [st["alt"][i] for i in idx if st["alt"][i] is not None]
            up = down = 0.0
            for x, y in zip(alts, alts[1:]):
                if y > x:
                    up += y - x
                else:
                    down += x - y
            lp["ascent"], lp["descent"] = round(up), round(down)


def _round(v):
    return None if v is None else round(v)


def _min(vals):
    vals = [v for v in vals if v is not None]
    return min(vals) if vals else None


def _run_cad(d, kind):
    base = d.get(f"{kind}_running_cadence") or d.get(f"{kind}_cadence")
    if base is None:
        return None
    return round((base + (d.get(f"{kind}_fractional_cadence") or 0)) * 2)


def _div(v, n):
    return None if v is None else v / n


def _tz_offset(by):
    a = (by.get("activity") or [{}])[0]
    ts, local = a.get("timestamp"), a.get("local_timestamp")
    if isinstance(ts, dt.datetime) and local is not None:
        lt = local if isinstance(local, (int, float)) else None
        if lt is not None:
            return round((FIT_EPOCH.timestamp() + lt - ts.timestamp()) / 900) * 900
        if isinstance(local, dt.datetime):
            return round((local.replace(tzinfo=dt.timezone.utc) - ts).total_seconds() / 900) * 900
    return None


def file_type(path) -> str | None:
    with fitdecode.FitReader(str(path), check_crc=fitdecode.CrcCheck.DISABLED) as reader:
        for frame in reader:
            if isinstance(frame, fitdecode.FitDataMessage) and frame.name == "file_id":
                return str(frame.get_value("type", fallback=None))
    return None


# ------------------------------------------------------------------ strength sets logged on the watch

def _exercise_name(cat, sub) -> str | None:
    """FIT exercise category + subtype -> readable name ("bench_press", 1 -> "Barbell Bench Press")."""
    from fitdecode import profile
    if not isinstance(cat, str):
        return None
    name = None
    ft = profile.FIELD_TYPES.get(f"{cat}_exercise_name")
    if ft is not None and ft.enum and isinstance(sub, int):
        name = ft.enum.get(sub)
    return (name or cat).replace("_", " ").title()


def parse_sets(by: dict) -> list[dict]:
    """Sets a Garmin logged during strength training (lap button per set, or reps counted by the watch).

    A watch that only recorded the session (one set without reps or exercise) gives nothing:
    that is a strength activity logged elsewhere (e.g. in Hevy)."""
    out = []
    for st in by.get("set", []):
        if str(st.get("set_type")) != "active":
            continue
        cats = st.get("category")
        subs = st.get("category_subtype")
        cat = cats[0] if isinstance(cats, (list, tuple)) and cats else cats
        sub = subs[0] if isinstance(subs, (list, tuple)) and subs else subs
        if cat in (None, "unknown", 65534):
            cat = None
        reps = st.get("repetitions")
        w = st.get("weight")
        if not reps and cat is None:
            continue
        out.append({"start": _ts(st.get("start_time")), "duration": st.get("duration"),
                    "reps": int(reps) if reps else None,
                    "weight_kg": round(float(w), 2) if w else None,
                    "title": _exercise_name(cat, sub) if cat else "Exercise"})
    return out
