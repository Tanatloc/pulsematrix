"""Strength training from Hevy (https://hevy.com).

Two ways in:
- the official Hevy API (needs Hevy Pro; key from hevy.com → Settings → Developer),
  synced in the background — only workouts and the exercise list are read, nothing is sent;
- the CSV export from the Hevy app (Profile → Settings → Export & import data), for free accounts.

Hevy workouts are matched to strength activities from the watch by time, so a workout
gets both its sets (Hevy) and its heart rate / calories (watch).
"""
from __future__ import annotations

import csv
import datetime as dt
import hashlib
import io
import json
import logging
import re
import time
import urllib.parse
import urllib.request

log = logging.getLogger("pulse.hevy")
API = "https://api.hevyapp.com/v1"

# fallback when the exercise list is not synced (CSV import): keyword → muscle group
KEYWORDS = [
    ("bench", "chest"), ("chest", "chest"), ("fly", "chest"), ("push up", "chest"), ("dip", "triceps"),
    ("squat", "quadriceps"), ("leg press", "quadriceps"), ("leg extension", "quadriceps"), ("lunge", "quadriceps"),
    ("deadlift", "hamstrings"), ("leg curl", "hamstrings"), ("romanian", "hamstrings"), ("hip thrust", "glutes"),
    ("glute", "glutes"), ("calf", "calves"), ("pull up", "lats"), ("chin up", "lats"), ("lat pulldown", "lats"),
    ("pulldown", "lats"), ("row", "upper_back"), ("face pull", "shoulders"), ("shrug", "traps"),
    ("overhead press", "shoulders"), ("shoulder press", "shoulders"), ("lateral raise", "shoulders"),
    ("rear delt", "shoulders"), ("military", "shoulders"), ("arnold", "shoulders"), ("curl", "biceps"),
    ("tricep", "triceps"), ("skull", "triceps"), ("pushdown", "triceps"), ("crunch", "abdominals"),
    ("plank", "abdominals"), ("leg raise", "abdominals"), ("ab ", "abdominals"), ("back extension", "lower_back"),
    ("forearm", "forearms"), ("wrist", "forearms"), ("pushup", "chest"), ("push-up", "chest"),
    ("stair", "cardio"), ("treadmill", "cardio"), ("elliptical", "cardio"), ("cycling", "cardio"),
    ("bike", "cardio"), ("rowing machine", "cardio"), ("jump rope", "cardio"), ("walking", "cardio"),
]


# ------------------------------------------------------------------ API


def _get(key: str, path: str, **params):
    url = f"{API}{path}?{urllib.parse.urlencode(params)}"
    req = urllib.request.Request(url, headers={"api-key": key, "accept": "application/json",
                                               "User-Agent": "PulseMatrix/1.0"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read())


def _iso(s: str | None) -> float | None:
    if not s:
        return None
    return dt.datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()


def _save_workout(db, w: dict):
    start, end = _iso(w.get("start_time")), _iso(w.get("end_time"))
    # an API copy replaces a CSV copy of the same workout
    db.execute("DELETE FROM hevy_workout WHERE id LIKE 'csv-%' AND ABS(start - ?) < 120", (start,))
    _drop_watch_copy(db, start, end)
    db.execute("INSERT OR REPLACE INTO hevy_workout VALUES (?,?,?,?,?,?)",
               (w["id"], start, end, w.get("title"), json.dumps(w), w.get("updated_at")))


def _drop_watch_copy(db, start, end):
    """A workout logged in Hevy wins over the sets the watch logged during the same session."""
    if start:
        db.execute("DELETE FROM hevy_workout WHERE id LIKE 'watch-%' AND start < ? AND COALESCE(end, start+3600) > ?",
                   ((end or start + 3600) + 600, start - 600))


def save_watch_sets(db, aid: str, summary: dict, sets: list[dict]):
    """Strength sets logged on the watch, stored in the same shape as a Hevy workout,
    so the Strength page, PRs and volume work for people who do not use Hevy."""
    start = summary.get("start")
    if not start:
        return
    end = start + (summary.get("elapsed_time") or summary.get("timer_time") or 0)
    if db.execute("SELECT 1 FROM hevy_workout WHERE id NOT LIKE 'watch-%' AND start < ? AND COALESCE(end, start+3600) > ?",
                  (end + 600, start - 600)).fetchone():
        return  # already logged in Hevy
    iso = lambda t: dt.datetime.fromtimestamp(t, dt.timezone.utc).isoformat()
    exercises = []
    for st in sets:  # consecutive sets of the same exercise form one exercise, as in Hevy
        row = {"index": 0, "type": "normal", "weight_kg": st.get("weight_kg"), "reps": st.get("reps"),
               "duration_seconds": round(st["duration"]) if st.get("duration") and not st.get("reps") else None}
        if exercises and exercises[-1]["title"] == st["title"]:
            row["index"] = len(exercises[-1]["sets"])
            exercises[-1]["sets"].append(row)
        else:
            exercises.append({"index": len(exercises), "title": st["title"], "exercise_template_id": None,
                              "notes": None, "superset_id": None, "sets": [row]})
    wid = "watch-" + aid
    w = {"id": wid, "title": summary.get("name") or "Strength", "description": "Logged on the watch",
         "start_time": iso(start), "end_time": iso(end), "exercises": exercises, "source": "watch"}
    db.execute("INSERT OR REPLACE INTO hevy_workout VALUES (?,?,?,?,?,?)",
               (wid, start, end, w["title"], json.dumps(w), None))


def sync(store, key: str, full: bool = False) -> dict:
    db = store.db
    n_t = 0
    last_t = store.settings().get("hevy_templates_synced") or 0
    if full or time.time() - last_t > 7 * 86400:
        page, pages = 1, 1
        while page <= pages:
            r = _get(key, "/exercise_templates", page=page, pageSize=100)
            pages = r.get("page_count") or 1
            for t in r.get("exercise_templates", []):
                db.execute("INSERT OR REPLACE INTO hevy_template VALUES (?,?,?,?,?)",
                           (t["id"], t.get("title"), t.get("primary_muscle_group"),
                            json.dumps(t.get("secondary_muscle_groups") or []), t.get("equipment")))
                n_t += 1
            page += 1
        store.set_setting("hevy_templates_synced", time.time())

    since = None if full else store.settings().get("hevy_since")
    started = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    added = deleted = 0
    page, pages = 1, 1
    while page <= pages:
        if since:
            r = _get(key, "/workouts/events", page=page, pageSize=10, since=since)
            pages = r.get("page_count") or 1
            for ev in r.get("events", []):
                if ev.get("type") == "deleted":
                    db.execute("DELETE FROM hevy_workout WHERE id=?", (ev.get("id"),))
                    deleted += 1
                elif ev.get("workout"):
                    _save_workout(db, ev["workout"])
                    added += 1
        else:
            r = _get(key, "/workouts", page=page, pageSize=10)
            pages = r.get("page_count") or 1
            for w in r.get("workouts", []):
                _save_workout(db, w)
                added += 1
        page += 1
    db.commit()
    store.set_setting("hevy_since", started)
    store.set_setting("hevy_last_sync", time.time())
    return {"workouts": added, "deleted": deleted, "templates": n_t}


# ------------------------------------------------------------------ CSV


def _csv_time(s: str, tz) -> float | None:
    s = (s or "").strip()
    for fmt in ("%d %b %Y, %H:%M", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%d %B %Y, %H:%M"):
        try:
            return dt.datetime.strptime(s, fmt).replace(tzinfo=tz).timestamp()
        except ValueError:
            pass
    try:
        return _iso(s)
    except ValueError:
        return None


def looks_like_hevy_csv(data: bytes) -> bool:
    head = data[:400].decode("utf-8", "ignore").lower()
    return "exercise_title" in head and "set_index" in head


def import_csv(store, data: bytes, tz) -> dict:
    text = data.decode("utf-8-sig", "replace")
    rows = list(csv.DictReader(io.StringIO(text)))
    workouts: dict[tuple, dict] = {}
    for r in rows:
        k = (r.get("title"), r.get("start_time"))
        w = workouts.get(k)
        if w is None:
            start = _csv_time(r.get("start_time"), tz)
            if start is None:
                continue
            w = workouts[k] = {
                "id": "csv-" + hashlib.sha1(f"{k[0]}|{k[1]}".encode()).hexdigest()[:16],
                "title": r.get("title"), "description": r.get("description") or None,
                "start_time": dt.datetime.fromtimestamp(start, dt.timezone.utc).isoformat(),
                "end_time": (dt.datetime.fromtimestamp(e, dt.timezone.utc).isoformat()
                             if (e := _csv_time(r.get("end_time"), tz)) else None),
                "exercises": [], "source": "csv",
            }
        title = r.get("exercise_title")
        ex = next((e for e in w["exercises"] if e["title"] == title and e.get("_sup") == r.get("superset_id")), None)
        if ex is None or (w["exercises"] and w["exercises"][-1] is not ex):
            ex = {"index": len(w["exercises"]), "title": title, "notes": r.get("exercise_notes") or None,
                  "superset_id": r.get("superset_id") or None, "_sup": r.get("superset_id"), "sets": []}
            w["exercises"].append(ex)

        def num(k, scale=1.0):
            v = (r.get(k) or "").strip()
            try:
                return float(v) * scale if v else None
            except ValueError:
                return None
        weight = num("weight_kg")
        if weight is None and r.get("weight_lbs"):
            weight = num("weight_lbs", 0.45359237)
        dist = num("distance_km", 1000.0)
        if dist is None and r.get("distance_miles"):
            dist = num("distance_miles", 1609.344)
        ex["sets"].append({"index": len(ex["sets"]), "type": r.get("set_type") or "normal", "weight_kg": weight,
                           "reps": int(num("reps")) if num("reps") is not None else None,
                           "distance_meters": dist, "duration_seconds": num("duration_seconds"), "rpe": num("rpe")})
    db = store.db
    added = 0
    for w in workouts.values():
        for e in w["exercises"]:
            e.pop("_sup", None)
        start = _iso(w["start_time"])
        # skip if the API already gave us this workout
        if db.execute("SELECT 1 FROM hevy_workout WHERE id NOT LIKE 'csv-%' AND ABS(start-?) < 120", (start,)).fetchone():
            continue
        _drop_watch_copy(db, start, _iso(w["end_time"]))
        db.execute("INSERT OR REPLACE INTO hevy_workout VALUES (?,?,?,?,?,?)",
                   (w["id"], start, _iso(w["end_time"]), w["title"], json.dumps(w), None))
        added += 1
    db.commit()
    return {"workouts": added}


# ------------------------------------------------------------------ analysis


def e1rm(weight: float | None, reps: int | None, rpe: float | None = None) -> float | None:
    """Estimated one-rep max (Epley), from sets of 1–20 reps (above 12 it is a rougher estimate).

    With RPE, the reps you still had in reserve (10 − RPE) count too: 100 kg × 5 at RPE 7 means
    you could have done 8, so it says more about your strength than 100 kg × 5 to failure.
    """
    if not weight or not reps or reps > 20:
        return None
    rir = max(0.0, min(4.0, 10 - rpe)) if rpe else 0.0
    total = reps + rir
    return weight if total <= 1 else weight * (1 + total / 30)


def _muscles(db):
    out = {}
    for r in db.execute("SELECT id, title, muscle, secondary FROM hevy_template"):
        out[r["id"]] = (r["muscle"], json.loads(r["secondary"] or "[]"))
        out["t:" + (r["title"] or "").lower()] = out[r["id"]]
    return out


def muscle_of(ex: dict, mus: dict) -> tuple[str, list]:
    m = mus.get(ex.get("exercise_template_id") or "") or mus.get("t:" + (ex.get("title") or "").lower())
    if m and m[0]:
        return m
    t = " " + (ex.get("title") or "").lower() + " "
    for kw, g in KEYWORDS:
        if kw in t:
            return g, []
    return "other", []


# session-RPE (Foster 2001): load = minutes × session effort (CR-10). The factor puts it on the same
# scale as the heart-rate load (TRIMP): an easy hour of running ≈ 60 in both (60 min × RPE 3 × 0.33).
SRPE_FACTOR = 0.33
DEFAULT_SESSION_RPE = 5  # "hard" on the CR-10 scale: a normal gym session


def estimated_load(sets: list, duration: float | None) -> dict:
    """Training load of a strength workout from its duration and the RPE you logged per set.

    Hevy's set RPE says how close to failure a set was (10 = failure); the session as a whole
    feels about two points easier, which is what the CR-10 session-RPE scale asks for.
    """
    rpes = [s["rpe"] for s in sets if s.get("rpe") and s.get("type") != "warmup"]
    session = max(2.0, min(9.0, sum(rpes) / len(rpes) - 2)) if rpes else DEFAULT_SESSION_RPE
    work = [s for s in sets if s.get("type") != "warmup"]
    minutes = duration / 60 if duration else len(work) * 2.5
    minutes = min(minutes, 150)
    return {"load": round(SRPE_FACTOR * minutes * session, 1), "session_rpe": round(session, 1),
            "rpe_logged": bool(rpes), "minutes": round(minutes)}


def workout_summary(w: dict, mus: dict) -> dict:
    sets = vol = reps = 0
    per_muscle: dict[str, float] = {}
    exercises = []
    for ex in w.get("exercises", []):
        main, sec = muscle_of(ex, mus)
        work = [s for s in ex.get("sets", []) if s.get("type") != "warmup"]
        # volume counts every set, warm-ups too (as Hevy does); sets, 1RM and load use work sets only
        ex_vol = sum((s.get("weight_kg") or 0) * (s.get("reps") or 0) for s in ex.get("sets", []))
        best = max((e1rm(s.get("weight_kg"), s.get("reps"), s.get("rpe")) or 0 for s in work), default=0)
        sets += len(work)
        vol += ex_vol
        reps += sum(s.get("reps") or 0 for s in work)
        per_muscle[main] = per_muscle.get(main, 0) + len(work)
        for m in sec:
            per_muscle[m] = per_muscle.get(m, 0) + 0.5 * len(work)
        exercises.append({"title": ex.get("title"), "muscle": main, "sets": ex.get("sets", []),
                          "notes": ex.get("notes"), "superset_id": ex.get("superset_id"),
                          "volume": round(ex_vol), "e1rm": round(best, 1) if best else None})
    start, end = _iso(w.get("start_time")), _iso(w.get("end_time"))
    duration = (end - start) if start and end else None
    # forgot to finish the workout in Hevy? Then the clock ran on for hours: use a realistic length instead
    # (3 min per work set; the watch's own duration wins when it recorded the session, see store.training)
    duration_raw, fixed = duration, False
    if duration and duration > max(3600, sets * 300):
        duration, fixed = max(20 * 60, sets * 180), True
    est = estimated_load([st for e in w.get("exercises", []) for st in e.get("sets", [])], duration)
    return {"id": w["id"], "title": w.get("title"), "description": w.get("description"), "start": start,
            "end": end, "duration": duration, "duration_raw": duration_raw, "duration_fixed": fixed,
            "sets": sets, "load_est": est,
            "volume": round(vol), "reps": reps, "muscles": per_muscle, "exercises": exercises}


STRENGTH_SPORTS = ("training", "fitness_equipment", "strength_training")


def match_activity(db, start: float, end: float | None):
    """The watch activity recorded during this Hevy workout, if any."""
    end = end or start + 3600
    r = db.execute(
        "SELECT id, start, timer_time, summary FROM activity WHERE sport IN (?,?,?) AND start < ? AND start + timer_time > ?"
        " ORDER BY ABS(start - ?) LIMIT 1", (*STRENGTH_SPORTS, end + 600, start - 600, start)).fetchone()
    return r


def match_workout(db, start: float, duration: float):
    return db.execute("SELECT * FROM hevy_workout WHERE start < ? AND COALESCE(end, start+3600) > ?"
                      " ORDER BY ABS(start - ?) LIMIT 1", (start + duration + 600, start - 600, start)).fetchone()


def strength_overview(store, tz=dt.timezone.utc) -> dict:
    db = store.db
    mus = _muscles(db)
    rows = db.execute("SELECT data FROM hevy_workout ORDER BY start").fetchall()
    ws = [workout_summary(json.loads(r["data"]), mus) for r in rows]
    now = time.time()
    # per exercise: history of best e1RM / top set, PRs
    ex: dict[str, dict] = {}
    for w in ws:
        for e in w["exercises"]:
            d = ex.setdefault(e["title"], {"title": e["title"], "muscle": e["muscle"], "history": [],
                                           "best_e1rm": None, "best_weight": None, "best_volume": 0, "count": 0})
            work = [s for s in e["sets"] if s.get("type") != "warmup"]
            top = max(work, key=lambda s: ((s.get("weight_kg") or 0), (s.get("reps") or 0)), default=None)
            d["count"] += 1
            d["last"] = w["start"]
            d["history"].append({"t": w["start"], "e1rm": e["e1rm"], "volume": e["volume"],
                                 "top": {"weight": top.get("weight_kg"), "reps": top.get("reps")} if top else None,
                                 "workout": w["id"]})
            if e["e1rm"] and (d["best_e1rm"] is None or e["e1rm"] > d["best_e1rm"]):
                d["best_e1rm"] = e["e1rm"]
            if top and top.get("weight_kg") and (d["best_weight"] is None or top["weight_kg"] > d["best_weight"]):
                d["best_weight"] = top["weight_kg"]
            d["best_volume"] = max(d["best_volume"], e["volume"])
    # sets per muscle, last 7 and 28 days
    def muscle_sets(days):
        out: dict[str, float] = {}
        for w in ws:
            if w["start"] and w["start"] > now - days * 86400:
                for m, n in w["muscles"].items():
                    out[m] = out.get(m, 0) + n
        return {k: round(v, 1) for k, v in sorted(out.items(), key=lambda kv: -kv[1])}
    # weekly totals (12 weeks)
    weeks = []
    today = dt.datetime.now(tz).date()
    monday = today - dt.timedelta(days=today.weekday())
    for i in range(11, -1, -1):
        a = dt.datetime.combine(monday - dt.timedelta(weeks=i), dt.time(), tz).timestamp()
        b = a + 7 * 86400
        sel = [w for w in ws if w["start"] and a <= w["start"] < b]
        weeks.append({"week": (monday - dt.timedelta(weeks=i)).isoformat(), "workouts": len(sel),
                      "sets": sum(w["sets"] for w in sel), "volume": sum(w["volume"] for w in sel),
                      "reps": sum(w["reps"] for w in sel), "time": sum(w["duration"] or 0 for w in sel)})
    recent = []
    for w in reversed(ws[-30:]):
        m = match_activity(db, w["start"], w["end"])
        recent.append({**{k: w[k] for k in ("id", "title", "start", "duration", "sets", "volume", "reps", "muscles")},
                       "exercises": [e["title"] for e in w["exercises"]], "activity": m["id"] if m else None})
    settings = store.settings()
    return {"connected": bool(settings.get("hevy_api_key")), "last_sync": settings.get("hevy_last_sync"),
            "count": len(ws), "weeks": weeks, "muscles_7": muscle_sets(7), "muscles_28": muscle_sets(28),
            "exercises": sorted(ex.values(), key=lambda d: -(d.get("last") or 0)), "recent": recent}


def workout_detail(store, wid: str) -> dict | None:
    db = store.db
    r = db.execute("SELECT data FROM hevy_workout WHERE id=?", (wid,)).fetchone()
    if not r:
        return None
    w = workout_summary(json.loads(r["data"]), _muscles(db))
    # PRs: is this workout the best-ever e1RM for an exercise (up to this date)?
    for e in w["exercises"]:
        if not e["e1rm"]:
            continue
        better = False
        seen = False
        for o in db.execute("SELECT data FROM hevy_workout WHERE start < ?", (w["start"],)):
            for oe in json.loads(o["data"]).get("exercises", []):
                if oe.get("title") == e["title"]:
                    seen = True
                    for s in oe.get("sets", []):
                        v = e1rm(s.get("weight_kg"), s.get("reps"), s.get("rpe"))
                        if v and v >= e["e1rm"]:
                            better = True
        e["pr"] = seen and not better  # the first time is not a record yet
    m = match_activity(db, w["start"], w["end"])
    w["activity"] = m["id"] if m else None
    return w


def safe_key(k: str) -> bool:
    return bool(re.fullmatch(r"[A-Za-z0-9-]{16,80}", k or ""))


def exercise_detail(store, title: str) -> dict | None:
    """Everything about one exercise: per-session bests, all-time records, best weight per rep count."""
    db = store.db
    mus = _muscles(db)
    sessions, muscle = [], None
    for r in db.execute("SELECT id, start, data FROM hevy_workout ORDER BY start"):
        w = json.loads(r["data"])
        for ex in w.get("exercises", []):
            if ex.get("title") != title:
                continue
            muscle = muscle or muscle_of(ex, mus)[0]
            work = [s for s in ex.get("sets", []) if s.get("type") != "warmup"]
            if not work:
                continue
            heavy = max(work, key=lambda s: (s.get("weight_kg") or 0, s.get("reps") or 0))
            best_set = max(work, key=lambda s: (s.get("weight_kg") or 0) * (s.get("reps") or 0))
            e1 = max((e1rm(s.get("weight_kg"), s.get("reps"), s.get("rpe")) or 0 for s in work), default=0)
            prev = sessions[-1] if sessions else None
            sessions.append({
                "t": r["start"], "workout": r["id"], "workout_title": w.get("title"),
                "notes": ex.get("notes"), "sets": ex.get("sets", []),
                "heaviest": heavy.get("weight_kg"), "heaviest_reps": heavy.get("reps"),
                "e1rm": round(e1, 1) if e1 else None,
                "best_set": {"weight": best_set.get("weight_kg"), "reps": best_set.get("reps"),
                             "volume": round((best_set.get("weight_kg") or 0) * (best_set.get("reps") or 0), 1)},
                "volume": round(sum((s.get("weight_kg") or 0) * (s.get("reps") or 0) for s in ex.get("sets", [])), 1),
                "reps": sum(s.get("reps") or 0 for s in work), "sets_n": len(work),
            })
    if not sessions:
        return None
    # records, and when each was set
    def best(key, getter):
        top = max(sessions, key=lambda s: getter(s) or 0)
        return {"value": getter(top), "t": top["t"], "workout": top["workout"]} if getter(top) else None
    records = {
        "heaviest": best("heaviest", lambda s: s["heaviest"]),
        "e1rm": best("e1rm", lambda s: s["e1rm"]),
        "best_set": {**best("best_set", lambda s: s["best_set"]["volume"]),
                     "weight": max(sessions, key=lambda s: s["best_set"]["volume"])["best_set"]["weight"],
                     "reps": max(sessions, key=lambda s: s["best_set"]["volume"])["best_set"]["reps"]}
        if any(s["best_set"]["volume"] for s in sessions) else None,
        "session_volume": best("session_volume", lambda s: s["volume"]),
        "reps": best("reps", lambda s: s["reps"]),
    }
    # heaviest weight for each exact rep count
    rep_rec: dict[int, dict] = {}
    for s in sessions:
        for st in s["sets"]:
            if st.get("type") == "warmup" or not st.get("reps") or not st.get("weight_kg"):
                continue
            n = int(st["reps"])
            cur = rep_rec.get(n)
            if cur is None or st["weight_kg"] > cur["weight"]:
                rep_rec[n] = {"weight": st["weight_kg"], "t": s["t"], "workout": s["workout"], "rpe": st.get("rpe")}
    # PR flags per session (best e1RM / heaviest so far)
    top_e, top_w = 0, 0
    for s in sessions:
        s["pr"] = []
        if s["e1rm"] and s["e1rm"] > top_e:
            if top_e:
                s["pr"].append("1RM")
            top_e = s["e1rm"]
        if s["heaviest"] and s["heaviest"] > top_w:
            if top_w:
                s["pr"].append("Weight")
            top_w = s["heaviest"]
    return {"title": title, "muscle": muscle, "count": len(sessions), "first": sessions[0]["t"],
            "last": sessions[-1]["t"], "sessions": sessions, "records": records,
            "rep_records": [{"reps": k, **v} for k, v in sorted(rep_rec.items())]}
