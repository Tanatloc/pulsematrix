"""Records and milestones: your bests across every sport and health metric, plus round-number milestones."""
from __future__ import annotations

import datetime as dt
import json

from . import hevy
from .store import TZ, _local_day

COUNT_STEPS = (50, 100, 250, 500, 750, 1000, 1500, 2000, 3000)
DIST_STEPS = {"running": (50, 100, 250, 500, 1000, 2000), "walking": (100, 250, 500, 1000, 2000, 5000),
              "cycling": (100, 500, 1000, 2500, 5000, 10000), "swimming": (5, 10, 25, 50, 100)}
SPORT_NAME = {"running": "Run", "walking": "Walk", "hiking": "Hike", "cycling": "Ride", "swimming": "Swim"}


def _iso(ts):
    return _local_day(ts).isoformat()


def build(store) -> dict:
    db = store.db
    now = dt.datetime.now(TZ).timestamp()
    recent = now - 7 * 86400
    items = store._activity_items()  # watch activities + Hevy-only workouts, newest first
    acts = [a for a in items if a.get("start")]

    # ---- longest per sport
    sports = []
    for sport, name in SPORT_NAME.items():
        r = db.execute("SELECT id, start, distance, timer_time FROM activity WHERE sport=? AND distance>0 "
                       "ORDER BY distance DESC LIMIT 1", (sport,)).fetchone()
        t = db.execute("SELECT id, start, distance, timer_time FROM activity WHERE sport=? AND timer_time>0 "
                       "ORDER BY timer_time DESC LIMIT 1", (sport,)).fetchone()
        tot = db.execute("SELECT COUNT(*), SUM(distance), SUM(timer_time) FROM activity WHERE sport=?", (sport,)).fetchone()
        if not tot[0]:
            continue
        sports.append({"sport": sport, "name": name, "count": tot[0], "distance": tot[1] or 0, "time": tot[2] or 0,
                       "longest": dict(r) if r else None, "duration": dict(t) if t else None})

    # ---- strength (Hevy): heaviest and best estimated 1RM for the exercises you do most
    strength = []
    if store.settings().get("hevy_api_key") or db.execute("SELECT 1 FROM hevy_workout LIMIT 1").fetchone():
        S = hevy.strength_overview(store, TZ)
        for e in sorted(S.get("exercises", []), key=lambda e: -e.get("count", 0))[:12]:
            hist = [h for h in e.get("history") or [] if h.get("e1rm")]
            if not hist:
                continue
            best = max(hist, key=lambda h: h["e1rm"])
            heavy = max((h for h in e.get("history") or [] if (h.get("top") or {}).get("weight")),
                        key=lambda h: h["top"]["weight"], default=None)
            strength.append({"title": e["title"], "count": e.get("count"), "e1rm": best["e1rm"], "e1rm_t": best["t"],
                             "weight": heavy and heavy["top"]["weight"], "reps": heavy and heavy["top"]["reps"],
                             "weight_t": heavy and heavy["t"], "new": best["t"] >= recent})

    # ---- health bests (local day ≈ UTC + 1 h; close enough for a daily record)
    health = []
    r = db.execute("SELECT d, SUM(m) s FROM (SELECT date(ts + 3599, 'unixepoch') d, atype, MAX(steps) m FROM steps "
                   "GROUP BY d, atype) GROUP BY d ORDER BY s DESC LIMIT 1").fetchone()
    g = db.execute("SELECT day, json_extract(data, '$.steps') s FROM daily WHERE s IS NOT NULL ORDER BY s DESC LIMIT 1").fetchone()
    best_steps = max([x for x in (r and (r[0], r[1]), g and (g[0], g[1])) if x], key=lambda x: x[1], default=None)
    if best_steps:
        health.append({"key": "steps", "label": "Most steps in a day", "value": f"{int(best_steps[1]):,}", "day": best_steps[0]})
    r = db.execute("SELECT ts, json_extract(data, '$.overall_sleep_score') v FROM health_rec WHERE kind='sleep_assessment' "
                   "AND v IS NOT NULL AND ts > 0 ORDER BY v DESC, ts DESC LIMIT 1").fetchone()
    if r:
        health.append({"key": "sleep", "label": "Best sleep score", "value": str(int(r[1])), "day": _iso(r[0])})
    r = db.execute("SELECT ts, json_extract(data, '$.bpm') v FROM health_rec WHERE kind='rhr' AND v >= 30 "
                   "ORDER BY v ASC, ts DESC LIMIT 1").fetchone()
    if r:
        health.append({"key": "rhr", "label": "Lowest resting heart rate", "value": f"{int(r[1])} bpm", "day": _iso(r[0])})
    T = store.training()
    pts = [p for p in ((T.get("vo2max") or {}).get("points") or []) if p.get("watch") or p.get("estimate")]
    if pts:
        p = max(pts, key=lambda p: p.get("watch") or p.get("estimate"))
        health.append({"key": "vo2", "label": "Highest VO2 max", "value": str(p.get("watch") or p.get("estimate")),
                       "day": p.get("day") or (p.get("t") and _iso(p["t"]))})

    # ---- consistency: longest streak of training days, busiest week
    days = sorted({_local_day(a["start"]) for a in acts})
    best_streak, run, run_end, best_end = 0, 0, None, None
    for i, d in enumerate(days):
        run = run + 1 if i and (d - days[i - 1]).days == 1 else 1
        if run >= best_streak:
            best_streak, best_end = run, d
    weeks = {}
    for a in acts:
        d = _local_day(a["start"])
        k = (d - dt.timedelta(days=d.weekday())).isoformat()
        weeks[k] = weeks.get(k, 0) + 1
    busiest = max(weeks.items(), key=lambda kv: (kv[1], kv[0]), default=None)
    consistency = [
        {"key": "streak", "label": "Longest training streak", "value": f"{best_streak} days",
         "day": best_end and best_end.isoformat()},
        {"key": "week", "label": "Most sessions in a week", "value": str(busiest[1]) if busiest else "–",
         "day": busiest and busiest[0], "week": True},
        {"key": "active", "label": "Training days", "value": f"{len(days):,}", "day": days and days[0].isoformat(), "since": True},
    ]

    # ---- milestones: the round numbers you passed, and the next one
    milestones = []
    chrono = sorted(acts, key=lambda a: a["start"])
    for n in COUNT_STEPS:
        if len(chrono) >= n:
            milestones.append({"label": f"{n:,} workouts", "day": _iso(chrono[n - 1]["start"]), "done": True})
        else:
            milestones.append({"label": f"{n:,} workouts", "done": False, "progress": len(chrono) / n,
                               "left": f"{n - len(chrono)} to go"})
            break
    for sport, steps in DIST_STEPS.items():
        rows = db.execute("SELECT start, distance FROM activity WHERE sport=? AND distance>0 ORDER BY start", (sport,)).fetchall()
        tot, i = 0.0, 0
        for st in steps:
            while i < len(rows) and tot < st * 1000:
                tot += rows[i][1]
                i += 1
            if tot >= st * 1000:
                milestones.append({"label": f"{st:,} km {SPORT_NAME[sport].lower()}", "day": _iso(rows[i - 1][0]), "done": True})
            else:
                if rows:
                    milestones.append({"label": f"{st:,} km {SPORT_NAME[sport].lower()}", "done": False,
                                       "progress": tot / (st * 1000), "left": f"{(st * 1000 - tot) / 1000:.0f} km to go"})
                break
    if strength:
        vol = sum(json.loads(r[0]).get("volume") or 0 for r in db.execute("SELECT data FROM hevy_workout"))
        for t in (100, 250, 500, 1000, 2500, 5000):
            if vol >= t * 1000:
                milestones.append({"label": f"{t:,} t lifted", "done": True})
            else:
                milestones.append({"label": f"{t:,} t lifted", "done": False, "progress": vol / (t * 1000),
                                   "left": f"{(t * 1000 - vol) / 1000:.0f} t to go"})
                break
    done = sorted([m for m in milestones if m["done"] and m.get("day")], key=lambda m: m["day"], reverse=True)
    todo = sorted([m for m in milestones if not m["done"]], key=lambda m: -m["progress"])
    for m in done:
        m["new"] = m["day"] >= _iso(recent)
    return {"sports": sports, "running": store.records("running"), "strength": strength, "health": health,
            "consistency": consistency, "milestones": {"done": done[:10], "next": todo[:4]},
            "fresh": [s for s in strength if s["new"]][:3] + [m for m in done if m.get("new")][:2]}
