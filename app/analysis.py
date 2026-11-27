"""Things Garmin computes in its cloud, done locally instead."""
from __future__ import annotations

import bisect
import math

BEST_EFFORTS = [  # (key, label, metres)
    ("400m", "400 m", 400), ("1k", "1 km", 1000), ("1mi", "1 mile", 1609.344),
    ("5k", "5 km", 5000), ("10k", "10 km", 10000), ("15k", "15 km", 15000),
    ("hm", "Half marathon", 21097.5), ("m", "Marathon", 42195),
]


def best_efforts(streams: dict) -> dict:
    """Fastest time over each standard distance (sliding window on the distance stream)."""
    t, d = streams.get("t"), streams.get("dist")
    if not t or not d:
        return {}
    pts = [(ti, di) for ti, di in zip(t, d) if di is not None]
    if len(pts) < 2:
        return {}
    ts = [p[0] for p in pts]
    ds = [p[1] for p in pts]
    out = {}
    for key, _label, metres in BEST_EFFORTS:
        if ds[-1] - ds[0] < metres:
            continue
        best = math.inf
        j = 0
        for i in range(len(ds)):
            target = ds[i] + metres
            j = max(j, i)
            j = bisect.bisect_left(ds, target, j)
            if j >= len(ds):
                break
            # interpolate the moment the target distance was reached
            d0, d1 = ds[j - 1], ds[j]
            frac = 0 if d1 == d0 else (target - d0) / (d1 - d0)
            tend = ts[j - 1] + frac * (ts[j] - ts[j - 1])
            best = min(best, tend - ts[i])
        if best < math.inf:
            out[key] = round(best, 1)
    return out


def run_walk(streams: dict, sport: str) -> dict | None:
    """Split moving time into run / walk / idle from cadence and speed."""
    if sport not in ("running",):
        return None
    t = streams.get("t") or []
    cad = streams.get("cad") or [None] * len(t)
    spd = streams.get("speed") or [None] * len(t)
    states = []
    totals = {"run": 0.0, "walk": 0.0, "idle": 0.0}
    for i in range(len(t)):
        c, s = cad[i], spd[i]
        if (s is not None and s < 0.4) or (c is not None and c < 40):
            st = "idle"
        elif c is not None and c >= 135:
            st = "run"
        elif s is not None and s >= 2.2 and c is None:
            st = "run"
        else:
            st = "walk"
        states.append(st)
        if i:
            dtv = t[i] - t[i - 1]
            if 0 < dtv <= 10:  # ignore pauses
                totals[st] += dtv
    # compress into segments for the chart
    segs = []
    for i, st in enumerate(states):
        if segs and segs[-1][2] == st:
            segs[-1][1] = t[i]
        else:
            segs.append([t[i], t[i], st])
    return {"totals": {k: round(v) for k, v in totals.items()}, "segments": segs}


def time_in_zones(values, t, bounds):
    """bounds = lower edges of zones 2..n (zone 1 = everything below bounds[0])."""
    if not values or not bounds:
        return None
    zones = [0.0] * (len(bounds) + 1)
    for i in range(1, len(t)):
        v = values[i]
        dtv = t[i] - t[i - 1]
        if v is None or not (0 < dtv <= 10):
            continue
        z = bisect.bisect_right(bounds, v)
        zones[z] += dtv
    return [round(z) for z in zones]


def hr_zone_bounds(summary: dict) -> list[float] | None:
    """Lower edges of zones 1..5 (+ max HR), as the watch stores them; else % of max HR."""
    hz = summary.get("hr_zones")
    if hz and len(hz) >= 5:
        return list(hz)
    mx = summary.get("max_hr_setting") or 190
    return [round(mx * p) for p in (0.5, 0.6, 0.7, 0.8, 0.9, 1.0)]


def power_zone_bounds(critical_power: float | None) -> list[float] | None:
    """Running power zones relative to critical power (Stryd-style).

    Garmin's default power zones are cycling-like and put almost every run in
    zone 5. These are based on your own critical power instead.
    """
    if not critical_power:
        return None
    cp = critical_power
    return [round(cp * p) for p in (0.80, 0.90, 1.00, 1.15)]  # lower edges of zones 2..5


POWER_ZONE_NAMES = ["Easy", "Moderate", "Threshold", "Interval", "Repetition"]
HR_ZONE_NAMES = ["Warm Up", "Easy", "Aerobic", "Threshold", "Maximum"]


def best_power(streams: dict, seconds: int) -> float | None:
    """Highest average power over a window of `seconds` (for critical power)."""
    t, p = streams.get("t"), streams.get("power")
    if not t or not p:
        return None
    # cumulative energy (J), pauses (gaps > 10 s) count as zero
    energy = [0.0]
    for i in range(1, len(t)):
        dtv = t[i] - t[i - 1]
        e = (p[i] or 0) * dtv if 0 < dtv <= 10 else 0
        energy.append(energy[-1] + e)
    best = None
    j = 0
    for i in range(len(t)):
        j = max(j, i)
        while j < len(t) and t[j] - t[i] < seconds:
            j += 1
        if j >= len(t):
            break
        avg = (energy[j] - energy[i]) / (t[j] - t[i])
        best = avg if best is None else max(best, avg)
    return round(best) if best else None


def downsample(streams: dict, max_points: int = 1800) -> dict:
    n = len(streams.get("t", []))
    if n <= max_points:
        return streams
    step = n / max_points
    idx = [int(i * step) for i in range(max_points)] + [n - 1]
    return {k: [v[i] for i in idx] for k, v in streams.items()}
