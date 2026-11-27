"""Health Connect (Android): what other apps on the phone store there, sent along by the PulseMatrix app.

The app reads, with your permission, food (MyFitnessPal, Cronometer, Yazio, ...), weight and body fat
(smart scales, Withings, ...) and workouts from other apps (Strava, Samsung Health, ...). It never
reads what PulseMatrix / Gadgetbridge wrote there itself, so the watch's own data is not counted twice.

Every upload carries the last few weeks in full (`pulsematrix-healthconnect.json`):

  {"version": 1, "from": <ms>, "to": <ms>,
   "nutrition": [{"id", "start", "end", "kcal", "protein", "carbs", "fat", "origin"}],
   "weight":    [{"id", "time", "kg", "origin"}],
   "body_fat":  [{"id", "time", "percent", "origin"}],
   "exercise":  [{"id", "start", "end", "sport", "title", "origin", "distance", "kcal", "hr": [[ms, bpm], ...]}]}

Everything from Health Connect inside that window is replaced, so something deleted in the other app
disappears here too. Food and body measurements are stored next to MacroMatrix's (ids start with "hc-").
"""
from __future__ import annotations

import datetime as dt
import json
import logging

log = logging.getLogger("pulse.healthconnect")

FILENAME = "pulsematrix-healthconnect.json"
SOURCE = "healthconnect"
# what the app sends -> PulseMatrix sport, sub sport
SPORTS = {
    "running": ("running", "generic"), "treadmill": ("running", "treadmill"), "walking": ("walking", "generic"),
    "hiking": ("hiking", "generic"), "cycling": ("cycling", "generic"), "indoor_cycling": ("cycling", "indoor_cycling"),
    "swimming": ("swimming", "lap_swimming"), "open_water": ("swimming", "open_water"),
    "strength": ("training", "strength_training"), "hiit": ("training", "cardio_training"),
    "yoga": ("training", "yoga"), "rowing": ("rowing", "generic"), "elliptical": ("fitness_equipment", "elliptical"),
}


def wanted(name: str) -> bool:
    return name.rsplit("/", 1)[-1].lower() == FILENAME


def _day(ms, tz) -> str:
    return dt.datetime.fromtimestamp(ms / 1000, tz).date().isoformat()


def _overlaps_other(db, start, end) -> bool:
    """A workout the watch (or Hevy, Strava) already has: keep that one."""
    r = db.execute("SELECT 1 FROM activity WHERE source != ? AND start < ? AND start + COALESCE(timer_time, 0) > ? LIMIT 1",
                   (SOURCE, end - 120, start + 120)).fetchone()
    if r:
        return True
    return db.execute("SELECT 1 FROM hevy_workout WHERE start < ? AND end > ? LIMIT 1", (end - 120, start + 120)).fetchone() is not None


def _activity(e) -> dict:
    start, end = e["start"] // 1000, e["end"] // 1000
    sport, sub = SPORTS.get(e.get("sport") or "", ("generic", "generic"))
    hr = [(t // 1000 - start, b) for t, b in (e.get("hr") or []) if start * 1000 <= t <= end * 1000 and 25 <= b <= 240]
    streams = {"t": [t for t, _ in hr], "hr": [b for _, b in hr]} if hr else {}
    hrs = [b for _, b in hr]
    dist = e.get("distance") or None
    dur = max(1, end - start)
    summary = {
        "sport": sport, "sub_sport": sub, "name": e.get("title") or None, "start": start, "tz_offset": None,
        "distance": dist, "timer_time": dur, "elapsed_time": dur, "moving_time": None,
        "avg_speed": dist / dur if dist else None, "max_speed": None,
        "avg_hr": round(sum(hrs) / len(hrs)) if hrs else None, "max_hr": max(hrs) if hrs else None,
        "avg_cad": None, "max_cad": None, "avg_power": None, "max_power": None, "np": None,
        "ascent": None, "descent": None, "min_alt": None, "max_alt": None,
        "calories": round(e["kcal"]) if e.get("kcal") else None,
        "device": {"product": "healthconnect", "software": e.get("origin")},
    }
    return {"summary": summary, "laps": [], "streams": streams}


def import_json(store, data: bytes, tz) -> dict:
    d = json.loads(data)
    if d.get("version") != 1:
        raise ValueError("unknown Health Connect file version")
    db = store.db
    frm, to = int(d["from"]), int(d["to"])
    day0 = _day(frm, tz)
    out = {"food": 0, "body": 0, "workouts": 0}

    # food: one row per entry, replaced for the whole window
    db.execute("DELETE FROM mm_diary WHERE id LIKE 'hc-%' AND day >= ?", (day0,))
    rows = [("hc-" + n["id"], _day(n["start"], tz), n.get("kcal") or 0, n.get("protein") or 0, n.get("carbs") or 0,
             n.get("fat") or 0, 0) for n in d.get("nutrition") or [] if n.get("id") and n["start"] >= frm]
    db.executemany("INSERT OR REPLACE INTO mm_diary VALUES (?,?,?,?,?,?,?)", rows)
    out["food"] = len(rows)

    # weight and body fat
    db.execute("DELETE FROM mm_bio WHERE id LIKE 'hc-%' AND day >= ?", (day0,))
    rows = [("hc-" + w["id"], _day(w["time"], tz), "weight", round(w["kg"], 2), 0)
            for w in d.get("weight") or [] if w.get("id") and w["time"] >= frm and 20 <= (w.get("kg") or 0) <= 400]
    rows += [("hc-" + b["id"], _day(b["time"], tz), "body_fat", round(b["percent"], 1), 0)
             for b in d.get("body_fat") or [] if b.get("id") and b["time"] >= frm and 1 <= (b.get("percent") or 0) <= 70]
    db.executemany("INSERT OR REPLACE INTO mm_bio VALUES (?,?,?,?,?)", rows)
    out["body"] = len(rows)

    # workouts from other apps
    keep = set()
    for e in d.get("exercise") or []:
        if not e.get("id") or e["start"] < frm or e["end"] <= e["start"]:
            continue
        aid = "hc-" + e["id"]
        if _overlaps_other(db, e["start"] // 1000, e["end"] // 1000):
            continue
        keep.add(aid)
        if db.execute("SELECT 1 FROM activity WHERE id=?", (aid,)).fetchone():
            continue
        try:
            store.store_activity(aid, _activity(e), SOURCE)
            out["workouts"] += 1
        except Exception:
            log.exception("health connect workout %s", aid)
    gone = [r[0] for r in db.execute("SELECT id FROM activity WHERE source=? AND start >= ? AND start < ?",
                                     (SOURCE, frm // 1000, to // 1000)) if r[0] not in keep]
    for aid in gone:
        store.delete_activity(aid)
    db.commit()
    store.set_setting("hc_last", {"at": int(dt.datetime.now().timestamp()), **out})
    log.info("health connect: %s (%d removed)", out, len(gone))
    return out


def forget(store):
    db = store.db
    db.execute("DELETE FROM mm_diary WHERE id LIKE 'hc-%'")
    db.execute("DELETE FROM mm_bio WHERE id LIKE 'hc-%'")
    for (aid,) in db.execute("SELECT id FROM activity WHERE source=?", (SOURCE,)).fetchall():
        store.delete_activity(aid)
    db.commit()
    store.set_setting("hc_last", None)
