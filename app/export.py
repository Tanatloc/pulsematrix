"""Export: everything PulseMatrix has from your watch, in open formats, as one zip.

- watch-files/   the original FIT files exactly as the watch made them (activities, health, sleep)
- activities.csv one row per activity
- daily.csv      one row per day: steps, resting HR, stress, Energy, HRV, sleep, …
- samples.csv    every single measurement (heart rate, stress, Energy, SpO2, …) with its time
- strength.csv   logged sets, in Hevy's CSV layout (PulseMatrix, Hevy and other apps can import it)
- pulsematrix.sqlite  a full copy of the database (passwords and connection keys removed)
"""
from __future__ import annotations

import csv
import datetime as dt
import io
import json
import sqlite3
import tempfile
import zipfile
from pathlib import Path

README = """PulseMatrix export · {when}

watch-files/        Original FIT files as your watch made them. Garmin Connect, Strava, Golden
                    Cheetah, Runalyze, intervals.icu and most other apps can read them.
activities.csv      One row per activity.
daily.csv           One row per day (steps, resting heart rate, stress, Energy, HRV, sleep, ...).
samples.csv         Every measurement with its time (UTC): heart rate, stress, Energy, SpO2, ...
strength.csv        Logged sets in Hevy's CSV layout.
pulsematrix.sqlite  Everything above in one SQLite database (passwords and connection keys removed).

Times in the CSV files are local time ({tz}) unless the column name says utc.
"""

SECRET = ("key", "token", "secret", "password", "cookie")


def _flat(d: dict, prefix: str = "") -> dict:
    out = {}
    for k, v in d.items():
        name = f"{prefix}{k}"
        if isinstance(v, dict):
            out.update(_flat(v, name + "_"))
        elif isinstance(v, (list, tuple)):
            continue  # per-minute curves etc. are in samples.csv
        else:
            out[name] = v
    return out


def _csv(rows: list[dict], first: tuple = ()) -> bytes:
    cols = list(first)
    for r in rows:
        for k in r:
            if k not in cols:
                cols.append(k)
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=cols, extrasaction="ignore")
    w.writeheader()
    w.writerows(rows)
    return buf.getvalue().encode()


def build(store, tz) -> Path:
    """Writes the zip to a temporary file and returns its path (the caller deletes it)."""
    local = lambda ts: dt.datetime.fromtimestamp(ts, tz).strftime("%Y-%m-%d %H:%M:%S") if ts else None
    tmp = Path(tempfile.mkstemp(prefix="pulsematrix-export-", suffix=".zip", dir=store.data_dir)[1])
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        z.writestr("README.txt", README.format(when=dt.datetime.now(tz).strftime("%Y-%m-%d %H:%M"), tz=tz))

        # the watch's own files
        kinds = {r["sha1"]: r["kind"] or "" for r in store.db.execute("SELECT sha1, kind FROM seen_file")}
        acts_ids = {r[0] for r in store.db.execute("SELECT id FROM activity")}
        for p in sorted(store.fit_dir.glob("*.fit")):
            folder = "activities" if p.stem in acts_ids or kinds.get(p.stem) == "activity" else "health"
            z.write(p, f"watch-files/{folder}/{p.name}")

        # activities
        acts = []
        for a in store.list_activities(limit=1_000_000):
            row = {"id": a.get("id"), "start": local(a.get("start")), "sport": a.get("sport"), "sub_sport": a.get("sub_sport"),
                   "title": a.get("title") or a.get("name"),
                   "distance_km": round(a["distance"] / 1000, 3) if a.get("distance") else None,
                   "duration_s": a.get("timer_time")}
            row.update({k: v for k, v in a.items() if k not in row and k not in ("distance", "timer_time", "name")
                        and not isinstance(v, (dict, list))})
            acts.append(row)
        z.writestr("activities.csv", _csv(acts, ("id", "start", "sport", "title", "distance_km", "duration_s")))

        # one row per day
        rng = store.health_range() or {}
        days = []
        if rng.get("first"):
            n = (dt.date.today() - dt.date.fromisoformat(rng["first"])).days + 1
            end = dt.date.today()
            while n > 0:  # health_days serves at most a year per call
                chunk = min(n, 366)
                part = store.health_days(chunk, end.isoformat())
                days = part + days
                end -= dt.timedelta(days=chunk)
                n -= chunk
        days = [_flat(d) for d in days if len(d) > 1 and any(v is not None for k, v in d.items() if k != "day")]
        for d in days:  # sleep start/end etc. as readable local times
            for k, v in d.items():
                if k.endswith(("start", "end")) and isinstance(v, (int, float)) and v > 1e9:
                    d[k] = local(v)
        z.writestr("daily.csv", _csv(days, ("day",)))

        # every measurement
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(["kind", "time_utc", "value"])
        for r in store.db.execute("SELECT kind, ts, value FROM sample ORDER BY ts, kind"):
            w.writerow([r[0], dt.datetime.fromtimestamp(r[1], dt.timezone.utc).strftime("%Y-%m-%d %H:%M:%S"), r[2]])
        z.writestr("samples.csv", buf.getvalue())
        del buf

        # strength sets, Hevy layout
        sets = []
        for r in store.db.execute("SELECT start, end, title, data FROM hevy_workout ORDER BY start"):
            wk = json.loads(r["data"])
            for ex in wk.get("exercises", []):
                for s in ex.get("sets", []):
                    sets.append({"title": r["title"], "start_time": local(r["start"]), "end_time": local(r["end"]),
                                 "description": wk.get("description") or "", "exercise_title": ex.get("title"),
                                 "superset_id": ex.get("superset_id") or "", "exercise_notes": ex.get("notes") or "",
                                 "set_index": s.get("index"), "set_type": s.get("type") or "normal",
                                 "weight_kg": s.get("weight_kg"), "reps": s.get("reps"),
                                 "distance_km": round(s["distance_meters"] / 1000, 3) if s.get("distance_meters") else None,
                                 "duration_seconds": s.get("duration_seconds"), "rpe": s.get("rpe")})
        z.writestr("strength.csv", _csv(sets, ("title", "start_time", "end_time", "description", "exercise_title", "superset_id",
                                               "exercise_notes", "set_index", "set_type", "weight_kg", "reps", "distance_km",
                                               "duration_seconds", "rpe")))

        # the whole database, without secrets
        dbcopy = Path(tempfile.mkstemp(prefix="pulsematrix-db-", dir=store.data_dir)[1])
        try:
            dst = sqlite3.connect(dbcopy)
            store.db.backup(dst)
            dst.execute("DELETE FROM setting WHERE " + " OR ".join(f"k LIKE '%{s}%'" for s in SECRET))
            dst.commit()
            dst.execute("VACUUM")
            dst.close()
            z.write(dbcopy, "pulsematrix.sqlite")
        finally:
            dbcopy.unlink(missing_ok=True)
    return tmp
