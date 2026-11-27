"""Training metrics a Garmin Venu 3 does not compute itself (or only in Garmin's cloud).

Everything here is computed locally from your own FIT files. Methods, so you can judge them:

- Load per activity: Banister TRIMP from the heart-rate stream (minutes × HRR × weighting
  factor). Garmin uses Firstbeat EPOC, which needs their proprietary model; TRIMP is the
  open, well-studied equivalent and lands on a similar scale.
- Acute / chronic load: exponentially weighted daily load (7 and 28 days), like Garmin's
  "acute load" and "load ratio". Fitness / fatigue / form: the classic Banister/Coggan
  performance-management model (42 / 7 days).
- VO2 max: the watch's own value when it measured one; otherwise an estimate from steady
  running (ACSM running equation + heart-rate reserve, Swain 1997), calibrated against the
  watch's values when both exist.
- Fitness age: the age at which the average person of your sex (50th percentile of the
  Cooper Institute table Garmin uses for its VO2 max rating) has your VO2 max; 20 at best.
- Race predictions: Daniels/Gilbert VDOT equations, from VO2 max and from your actual
  best efforts.
- Intensity minutes: ≥40 % of heart-rate reserve = moderate, ≥60 % = vigorous (ACSM),
  vigorous counts double (WHO / Garmin).
"""
from __future__ import annotations

import bisect
import datetime as dt
import math
import statistics

# ------------------------------------------------------------------ profile helpers


def age_at(profile: dict, when: dt.date) -> float | None:
    y = profile.get("birth_year")
    if not y:
        return None
    born = dt.date(int(y), int(profile.get("birth_month") or 7), int(profile.get("birth_day") or 1))
    return (when - born).days / 365.25


def hr_reserve(profile: dict) -> tuple[float, float]:
    rest = profile.get("rest_hr") or 55
    mx = profile.get("max_hr") or (208 - 0.7 * (age_at(profile, dt.date.today()) or 30))  # Tanaka
    return float(rest), float(mx)


# ------------------------------------------------------------------ per activity


def activity_metrics(summary: dict, streams: dict, profile: dict) -> dict:
    """Load, load split by HR zone, intensity minutes and a VO2 max estimate for one activity."""
    rest, mx = hr_reserve(profile)
    female = profile.get("sex") == "female"
    a, b = (0.86, 1.67) if female else (0.64, 1.92)
    t, hr = streams.get("t") or [], streams.get("hr") or []
    out = {}
    if t and hr and any(hr):
        bounds = summary.get("hr_zones") or [round(mx * p) for p in (0.5, 0.6, 0.7, 0.8, 0.9, 1.0)]
        edges = list(bounds[1:5])  # lower edges of zones 2..5
        zones = [0.0] * 5
        trimp = mod = vig = 0.0
        for i in range(1, len(t)):
            h, d = hr[i], t[i] - t[i - 1]
            if not h or not (0 < d <= 10):
                continue
            x = max(0.0, min(1.0, (h - rest) / (mx - rest)))
            v = d / 60 * x * a * math.exp(b * x)
            trimp += v
            zones[bisect.bisect_right(edges, h)] += v
            if x >= 0.6:
                vig += d / 60
            elif x >= 0.4:
                mod += d / 60
        out.update(load=round(trimp, 1), load_zones=[round(z, 1) for z in zones],
                   im_moderate=round(mod), im_vigorous=round(vig))
    elif summary.get("timer_time"):
        # no heart rate: rough guess from duration and how hard the watch rated it
        te = summary.get("aerobic_te") or 2.0
        out["load"] = round(summary["timer_time"] / 60 * 0.35 * te, 1)
        out["load_zones"] = [out["load"] * 0.6, out["load"] * 0.4, 0, 0, 0]
    if summary.get("sport") == "running":
        out["vo2_est"] = vo2_from_run(streams, rest, mx)
    return out


def vo2_from_run(st: dict, rest: float, mx: float) -> float | None:
    """VO2 max from steady running: ACSM VO2 cost of the pace, divided by the HR-reserve fraction."""
    t, hr, sp, alt = (st.get(k) or [] for k in ("t", "hr", "speed", "alt"))
    if not t or not hr or not sp:
        return None
    # Garmin records every second; other watches (Huawei: every 5 s) need the same rules in time, not in samples
    step = statistics.median(b - a for a, b in zip(t, t[1:])) if len(t) > 1 else 1
    sparse = step > 1.5
    if (len(t) < 600 and not sparse) or (sparse and t[-1] - t[0] < 600):
        return None
    need = max(8, int(40 / step)) if sparse else 30
    ests = []
    i = 0
    n = len(t)
    while i < n:
        if t[i] - t[0] < 480:  # heart rate lags the first minutes
            i += 1
            continue
        j = bisect.bisect_left(t, t[i] + 60, i)
        if j >= n:
            break
        seg_sp = [v for v in sp[i:j] if v]
        seg_hr = [v for v in hr[i:j] if v]
        if len(seg_sp) > need and len(seg_hr) > need:
            m = statistics.fmean(seg_sp)
            cv = statistics.pstdev(seg_sp) / m if m else 1
            h = statistics.fmean(seg_hr)
            x = (h - rest) / (mx - rest)
            if m > 1.8 and cv < 0.08 and 0.5 <= x <= 0.92:
                grade = 0.0
                if alt and alt[i] is not None and alt[j] is not None:
                    dist = m * (t[j] - t[i])
                    grade = max(-0.1, min(0.15, (alt[j] - alt[i]) / dist)) if dist else 0
                vm = m * 60
                vo2 = 3.5 + 0.2 * vm + 0.9 * vm * max(grade, 0)
                ests.append(3.5 + (vo2 - 3.5) / x)
        i = j
    if len(ests) < 5:
        return None
    return round(statistics.median(ests), 1)


# ------------------------------------------------------------------ VO2 max / fitness age

# Garmin's VO2 max rating table (Cooper Institute): per age band, the lower edges of
# Superior (top 5 %), Excellent (top 20 %), Good (top 40 %) and Fair (top 60 %).
VO2_TABLE = {
    "male": [(29, 55.4, 51.1, 45.4, 41.7), (39, 54.0, 48.3, 44.0, 40.5), (49, 52.5, 46.4, 42.4, 38.5),
             (59, 48.9, 43.4, 39.2, 35.6), (69, 45.7, 39.5, 35.5, 32.3), (200, 42.1, 36.7, 32.3, 29.4)],
    "female": [(29, 49.6, 43.9, 39.5, 36.1), (39, 47.4, 42.4, 37.8, 34.4), (49, 45.3, 39.7, 36.3, 33.0),
               (59, 41.1, 36.7, 33.0, 30.1), (69, 37.8, 33.0, 30.0, 27.5), (200, 36.7, 30.9, 28.1, 25.9)],
}


def _norm_points(sex):
    # the average person (50th percentile) sits halfway between the Fair and Good edges
    rows = VO2_TABLE.get(sex, VO2_TABLE["male"])
    return [(25 + 10 * k, (r[3] + r[4]) / 2) for k, r in enumerate(rows)]


def norm_vo2(age: float, sex: str) -> float:
    pts = _norm_points(sex)
    if age <= pts[0][0]:
        (a0, v0), (a1, v1) = pts[0], pts[1]
    elif age >= pts[-1][0]:
        (a0, v0), (a1, v1) = pts[-2], pts[-1]
    else:
        k = next(i for i in range(len(pts) - 1) if pts[i][0] <= age <= pts[i + 1][0])
        (a0, v0), (a1, v1) = pts[k], pts[k + 1]
    return v0 + (v1 - v0) * (age - a0) / (a1 - a0)


def vo2_rating(vo2: float, age: float | None, sex: str) -> dict:
    row = next(r for r in VO2_TABLE.get(sex, VO2_TABLE["male"]) if (age or 30) <= r[0])
    for name, edge in zip(["Superior", "Excellent", "Good", "Fair"], row[1:]):
        if vo2 >= edge:
            return {"rating": name, "edges": row[1:]}
    return {"rating": "Poor", "edges": row[1:]}


def fitness_age(vo2: float, sex: str) -> float:
    """Age at which the average person of your sex has your VO2 max (20 … 90)."""
    lo, hi = 20.0, 90.0
    if vo2 >= norm_vo2(lo, sex):
        return lo
    if vo2 <= norm_vo2(hi, sex):
        return hi
    for _ in range(40):
        mid = (lo + hi) / 2
        if norm_vo2(mid, sex) > vo2:
            lo = mid
        else:
            hi = mid
    return round((lo + hi) / 2, 1)


# ------------------------------------------------------------------ race predictions (Daniels)


def _vo2_cost(v):  # v in m/min
    return -4.60 + 0.182258 * v + 0.000104 * v * v


def _frac(tmin):
    return 0.8 + 0.1894393 * math.exp(-0.012778 * tmin) + 0.2989558 * math.exp(-0.1932605 * tmin)


def vdot_from_effort(metres: float, seconds: float) -> float:
    tmin = seconds / 60
    return _vo2_cost(metres / tmin) / _frac(tmin)


def predict_time(vdot: float, metres: float) -> float:
    lo, hi = 60.0, 60 * 60 * 12.0
    for _ in range(60):
        mid = (lo + hi) / 2
        if vdot_from_effort(metres, mid) > vdot:
            lo = mid
        else:
            hi = mid
    return round((lo + hi) / 2)


RACES = [("5k", "5K", 5000), ("10k", "10K", 10000), ("hm", "Half marathon", 21097.5), ("m", "Marathon", 42195)]


# ------------------------------------------------------------------ load model


def ewma(values: list[float], tau: float) -> list[float]:
    k = 1 - math.exp(-1 / tau)
    out, cur = [], 0.0
    for v in values:
        cur += k * (v - cur)
        out.append(cur)
    return out


def load_status(ratio: float | None) -> str:
    if ratio is None:
        return "No data"
    return ("Low" if ratio < 0.8 else "Optimal" if ratio <= 1.3 else "High" if ratio <= 1.5 else "Very high")


FOCUS_TARGET = {"low": (0.50, 0.80), "high": (0.15, 0.40), "anaerobic": (0.03, 0.15)}


def load_focus(zone_loads: list[float]) -> dict:
    low, high, ana = zone_loads[0] + zone_loads[1], zone_loads[2] + zone_loads[3], zone_loads[4]
    tot = low + high + ana
    if tot <= 0:
        return {"low": 0, "high": 0, "anaerobic": 0, "feedback": "No training yet"}
    share = {"low": low / tot, "high": high / tot, "anaerobic": ana / tot}
    short = [k for k, (a, _) in FOCUS_TARGET.items() if share[k] < a]
    over = [k for k, (_, b) in FOCUS_TARGET.items() if share[k] > b]
    names = {"low": "low aerobic", "high": "high aerobic", "anaerobic": "anaerobic"}
    if short:
        fb = f"{names[short[0]].capitalize()} shortage"
    elif over:
        fb = f"{names[over[0]].capitalize()} focus"
    else:
        fb = "Balanced"
    return {"low": round(low), "high": round(high), "anaerobic": round(ana), "feedback": fb,
            "share": {k: round(v, 3) for k, v in share.items()}, "target": FOCUS_TARGET}


def training_status(vo2_trend: float | None, ratio: float | None, acute: float, chronic: float,
                    days_with_data: int, sessions_28: int = 99) -> tuple[str, str]:
    """Garmin's categories, from the VO2 max trend and the load ratio.

    Like Garmin, only give a verdict when the data supports it: load-only statuses
    (overreaching, detraining, recovery) need a few weeks of training; the ones about
    fitness (productive, maintaining, unproductive, peaking) also need a VO2 max trend.
    """
    if days_with_data < 21 or chronic <= 0 or sessions_28 < 4:
        return "No status", "Needs about three weeks of training (at least 4 sessions in the last 4 weeks)."
    if ratio is not None and ratio > 1.5:
        return "Overreaching", "Your recent load is far above what you are used to. Plan easy days."
    if ratio is not None and ratio < 0.5:
        return "Detraining", "You have trained much less than usual for a while; fitness starts to drop."
    up = vo2_trend is not None and vo2_trend >= 0.5
    down = vo2_trend is not None and vo2_trend <= -0.5
    if ratio is not None and ratio < 0.8:
        if up:
            return "Peaking", "Load is lower while fitness is up: ideal right before a race."
        return "Recovery", "Lighter load lets your body recover."
    if vo2_trend is None:
        return "No status", ("Your load is in balance, but PulseMatrix needs VO2 max readings from a few runs "
                             "(outdoors, with GPS) over 3–6 weeks to tell whether your fitness is improving.")
    if up:
        return "Productive", "Your load is moving your fitness in the right direction."
    if down:
        return "Unproductive", "Load is fine but fitness is going down: check sleep, stress and recovery."
    return "Maintaining", "Your current load keeps your fitness level. Add load to improve."


def readiness(parts: dict) -> dict:
    """0–100 from sleep, recovery, HRV, load and stress (Garmin's training readiness factors)."""
    weights = {"sleep": 0.25, "recovery": 0.25, "hrv": 0.20, "load": 0.15, "sleep_history": 0.10, "stress": 0.05}
    got = {k: v for k, v in parts.items() if v is not None}
    # without last night's sleep or HRV there is nothing to say about today
    if len(got) < 3 or (got.get("sleep") is None and got.get("hrv") is None):
        return {"score": None, "parts": parts}
    w = sum(weights[k] for k in got)
    score = round(sum(weights[k] * got[k] for k in got) / w)
    level = ("Prime" if score >= 95 else "High" if score >= 75 else "Moderate" if score >= 50
             else "Low" if score >= 25 else "Poor")
    return {"score": score, "level": level, "parts": parts}
