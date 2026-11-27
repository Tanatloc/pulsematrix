"""SQLite storage + import of FIT files (single files, folders, Garmin export zips)."""
from __future__ import annotations

import gzip
import hashlib
import io
import json
import logging
import os
import shutil
import sqlite3
import threading
import time
import zipfile
from pathlib import Path

from . import analysis, estimate, fit, gadgetbridge_db, garmin_json, health, hevy, training

log = logging.getLogger("pulse.store")

SCHEMA = """
CREATE TABLE IF NOT EXISTS activity (
    id TEXT PRIMARY KEY,           -- sha1 of the FIT file
    start REAL NOT NULL,
    sport TEXT,
    distance REAL,
    timer_time REAL,
    summary TEXT NOT NULL,         -- json
    laps TEXT NOT NULL,            -- json
    best TEXT NOT NULL,            -- json: best efforts
    best_power TEXT,               -- json: {seconds: watts}
    title TEXT,
    notes TEXT,
    source TEXT,
    imported REAL
);
CREATE INDEX IF NOT EXISTS activity_start ON activity(start);
CREATE TABLE IF NOT EXISTS stream (
    id TEXT PRIMARY KEY REFERENCES activity(id) ON DELETE CASCADE,
    data BLOB NOT NULL             -- gzip json
);
CREATE TABLE IF NOT EXISTS seen_file (
    sha1 TEXT PRIMARY KEY,
    kind TEXT,
    name TEXT,
    seen REAL
);
CREATE TABLE IF NOT EXISTS setting (k TEXT PRIMARY KEY, v TEXT);
-- health: one row per measurement (hr, stress, bb, hrv, resp, spo2, sleep stage, intensity)
CREATE TABLE IF NOT EXISTS sample (kind TEXT, ts INTEGER, value REAL, PRIMARY KEY (kind, ts)) WITHOUT ROWID;
-- cumulative daily steps per activity type (reset at local midnight)
CREATE TABLE IF NOT EXISTS steps (ts INTEGER, atype TEXT, steps INTEGER, PRIMARY KEY (ts, atype)) WITHOUT ROWID;
-- cumulative daily active kcal per activity type (same shape as steps)
CREATE TABLE IF NOT EXISTS cal (ts INTEGER, atype TEXT, kcal INTEGER, PRIMARY KEY (ts, atype)) WITHOUT ROWID;
-- one row per day from Garmin's own daily summaries (data export JSON): fallback for days without FIT data
CREATE TABLE IF NOT EXISTS daily (day TEXT PRIMARY KEY, data TEXT NOT NULL);
-- MacroMatrix (nutrition app): diary totals and body measurements, read-only copies
CREATE TABLE IF NOT EXISTS mm_diary (id TEXT PRIMARY KEY, day TEXT, kcal REAL, protein REAL, carbs REAL, fat REAL, deleted INTEGER);
CREATE INDEX IF NOT EXISTS mm_diary_day ON mm_diary(day);
CREATE TABLE IF NOT EXISTS mm_bio (id TEXT PRIMARY KEY, day TEXT, type TEXT, value REAL, deleted INTEGER);
-- whole-record health messages (sleep scores, HRV status, resting HR, readiness)
CREATE TABLE IF NOT EXISTS health_rec (kind TEXT, ts INTEGER, data TEXT, PRIMARY KEY (kind, ts)) WITHOUT ROWID;
-- strength workouts logged in Hevy (API or CSV export)
CREATE TABLE IF NOT EXISTS hevy_workout (id TEXT PRIMARY KEY, start REAL, end REAL, title TEXT, data TEXT, updated TEXT);
CREATE INDEX IF NOT EXISTS hevy_start ON hevy_workout(start);
CREATE TABLE IF NOT EXISTS hevy_template (id TEXT PRIMARY KEY, title TEXT, muscle TEXT, secondary TEXT, equipment TEXT);
"""

POWER_WINDOWS = [5, 60, 300, 1200, 1800, 3600]


class Store:
    def __init__(self, data_dir: Path):
        self.data_dir = Path(data_dir)
        self.fit_dir = self.data_dir / "fit"
        self.inbox = self.data_dir / "inbox"
        for d in (self.fit_dir, self.inbox):
            d.mkdir(parents=True, exist_ok=True)
        self._local = threading.local()
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript(SCHEMA)

    @property
    def db(self) -> sqlite3.Connection:
        """One connection per thread (FastAPI runs handlers in a thread pool)."""
        c = getattr(self._local, "db", None)
        if c is None:
            c = sqlite3.connect(self.data_dir / "pulse.db", timeout=30)
            c.row_factory = sqlite3.Row
            self._local.db = c
        return c

    # ------------------------------------------------------------ import
    def import_bytes(self, name: str, data: bytes, source: str = "upload") -> dict:
        """Import one FIT file, or every FIT file inside a (nested) zip."""
        result = {"added": 0, "skipped": 0, "other": 0, "errors": []}
        if name.lower().endswith(".zip") or data[:2] == b"PK":
            try:
                with zipfile.ZipFile(io.BytesIO(data)) as z:
                    for info in z.infolist():
                        if info.is_dir():
                            continue
                        lower = info.filename.lower()
                        if garmin_json.wanted(lower):
                            r = garmin_json.import_json(self, info.filename, z.read(info))
                            result["sleep"] = result.get("sleep", 0) + r["sleep"]
                            result["days"] = result.get("days", 0) + r["days"]
                            if r.get("error"):
                                result["errors"].append(r["error"])
                        elif lower.endswith((".fit", ".zip")):
                            sub = self.import_bytes(info.filename, z.read(info), source)
                            for k in ("added", "skipped", "other"):
                                result[k] += sub[k]
                            result["errors"] += sub["errors"]
            except zipfile.BadZipFile as e:
                result["errors"].append(f"{name}: {e}")
            return result
        if len(data) < 14 or data[8:12] != b".FIT":
            result["errors"].append(f"{Path(name).name}: not a FIT file (use “Export File” in Garmin Connect)")
            return result
        sha = hashlib.sha1(data).hexdigest()
        if self.db.execute("SELECT 1 FROM seen_file WHERE sha1=?", (sha,)).fetchone():
            result["skipped"] += 1
            return result
        path = self.fit_dir / f"{sha}.fit"
        path.write_bytes(data)
        try:
            kind = self._import_fit(sha, path, source)
        except Exception as e:  # corrupt / unsupported file: remember, don't retry forever
            log.exception("import failed: %s", name)
            result["errors"].append(f"{Path(name).name}: {e}")
            kind = "error"
        self.db.execute("INSERT OR REPLACE INTO seen_file VALUES (?,?,?,?)",
                        (sha, kind, Path(name).name, time.time()))
        self.db.commit()
        if kind == "activity":
            result["added"] += 1
        elif kind != "error":
            result["other"] += 1
            # keep non-activity files (sleep, monitoring...) for later features
        return result

    def _import_fit(self, sha: str, path: Path, source: str) -> str:
        act = fit.parse_activity(path)
        if act is None:
            kind = fit.file_type(path) or "unknown"
            h = health.parse_health(path)
            if health.is_health(h):
                self._store_health(h)
            return kind
        self.store_activity(sha, act, source)
        return "activity"

    def store_activity(self, sha: str, act: dict, source: str):
        """Save one parsed activity ({summary, laps, streams}): from a FIT file or from another brand's data."""
        s = act["summary"]
        streams = act["streams"]
        if act.get("sets") and s.get("sport") in hevy.STRENGTH_SPORTS:
            hevy.save_watch_sets(self.db, sha, s, act["sets"])
        best = analysis.best_efforts(streams) if s["sport"] in ("running", "walking", "hiking") else {}
        bp = {w: analysis.best_power(streams, w) for w in POWER_WINDOWS} if "power" in streams else {}
        try:
            self.__dict__.pop("_profile_cache", None)
            prof = {**(s.get("profile") or {}), **{k: v for k, v in self.profile().items() if v}}
            s["pulse"] = training.activity_metrics(s, streams, prof)
        except Exception:
            log.exception("training metrics failed: %s", sha)
        # upsert: a re-parse must not wipe the title / notes you gave it
        self.db.execute(
            "INSERT INTO activity (id,start,sport,distance,timer_time,summary,laps,best,best_power,source,imported)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET start=excluded.start, sport=excluded.sport,"
            " distance=excluded.distance, timer_time=excluded.timer_time, summary=excluded.summary, laps=excluded.laps,"
            " best=excluded.best, best_power=excluded.best_power",
            (sha, s["start"] or 0, s["sport"], s["distance"], s["timer_time"], json.dumps(s),
             json.dumps(act["laps"]), json.dumps(best), json.dumps(bp), source, time.time()))
        self.db.execute("INSERT OR REPLACE INTO stream VALUES (?,?)",
                        (sha, gzip.compress(json.dumps(streams, separators=(",", ":")).encode())))

    def import_path(self, path: Path, source: str = "upload") -> dict:
        """Like import_bytes, but zips are read member by member from disk."""
        path = Path(path)
        if not zipfile.is_zipfile(path):
            return self.import_bytes(path.name, path.read_bytes(), source)
        result = {"added": 0, "skipped": 0, "other": 0, "errors": []}
        with zipfile.ZipFile(path) as z:
            for info in z.infolist():
                if info.is_dir():
                    continue
                if gadgetbridge_db.wanted(info.filename):
                    # Huawei and other brands without FIT files: their data is in Gadgetbridge's database
                    tmp = self.data_dir / f".gbdb-{os.getpid()}"
                    try:
                        with z.open(info) as src, open(tmp, "wb") as dst:
                            shutil.copyfileobj(src, dst)
                        names = set(z.namelist())

                        def read_file(rel, z=z, names=names):
                            if rel not in names or z.getinfo(rel).file_size > 20_000_000:
                                return None
                            return z.read(rel)
                        r = gadgetbridge_db.import_db(self, tmp, TZ, read_file)
                        for k in ("samples", "workouts", "sleep_nights"):
                            if r.get(k):
                                result[k] = result.get(k, 0) + r[k]
                    except Exception as e:
                        log.exception("gadgetbridge database import failed")
                        result["errors"].append(f"{info.filename}: {e}")
                    finally:
                        tmp.unlink(missing_ok=True)
                    continue
                if garmin_json.wanted(info.filename.lower()):
                    r = garmin_json.import_json(self, info.filename, z.read(info))
                    result["sleep"] = result.get("sleep", 0) + r["sleep"]
                    result["days"] = result.get("days", 0) + r["days"]
                    continue
                if not info.filename.lower().endswith((".fit", ".zip")):
                    continue
                sub = self.import_bytes(info.filename, z.read(info), source)
                for k in ("added", "skipped", "other"):
                    result[k] += sub[k]
                result["errors"] += sub["errors"]
        self._estimate()
        return result

    def _estimate(self):
        """Stress / Energy estimates for watches that do not measure them (no-op for watches that do)."""
        try:
            estimate.update(self, TZ)
        except Exception:
            log.exception("estimates failed")

    def _store_health(self, h: dict):
        db = self.db
        db.executemany("INSERT OR REPLACE INTO sample VALUES (?,?,?)", h["samples"])
        db.executemany("INSERT OR REPLACE INTO steps VALUES (?,?,?)", h["steps"])
        db.executemany("INSERT OR REPLACE INTO cal VALUES (?,?,?)", h.get("cal") or [])
        if h.get("rmr") and 800 <= h["rmr"] <= 4500:
            db.execute("INSERT OR REPLACE INTO setting VALUES ('rmr', ?)", (json.dumps(h["rmr"]),))
            if h.get("rmr_at") and 800 <= h["rmr"] <= 4500:  # history: the RMR changes with your weight and age
                db.execute("INSERT OR REPLACE INTO sample VALUES ('rmr',?,?)", (int(h["rmr_at"]), h["rmr"]))
        db.executemany("INSERT OR REPLACE INTO health_rec VALUES ('rhr',?,?)",
                       [(ts, json.dumps({"bpm": v})) for ts, v in h["rhr"]])
        for kind in ("sleep_assessment", "sleep_summary", "daily_sleep", "hrv_summary", "training_readiness", "sleep_need"):
            db.executemany("INSERT OR REPLACE INTO health_rec VALUES (?,?,?)",
                           [(kind, ts or 0, json.dumps(d)) for ts, d in h[kind]])
        if h.get("tz_offset") is not None:
            db.execute("INSERT OR REPLACE INTO setting VALUES ('tz_offset', ?)", (json.dumps(h["tz_offset"]),))

    def scan_inbox(self) -> dict:
        total = {"added": 0, "skipped": 0, "other": 0, "errors": []}
        for p in sorted(self.inbox.rglob("*")):
            if not p.is_file() or not p.name.lower().endswith((".fit", ".zip")):
                continue
            st = p.stat()
            if time.time() - st.st_mtime < 5:  # still being written (Syncthing)
                continue
            # the Gadgetbridge zip is overwritten every hour: only reopen it when it changed
            sig = (st.st_mtime, st.st_size)
            seen = self.__dict__.setdefault("_inbox_seen", {})
            if seen.get(str(p)) == sig:
                continue
            r = self.import_path(p, source="inbox")
            seen[str(p)] = sig
            for k in ("added", "skipped", "other"):
                total[k] += r[k]
            total["errors"] += r["errors"]
        return total

    def dedupe(self) -> int:
        """Hide copies: the Garmin export holds some activities several times (re-uploads), and Hevy's own
        uploads to Garmin are empty duplicates of the Hevy workout. The FIT files stay on disk."""
        db = self.db
        drop = set()
        rows = db.execute("SELECT a.id, a.start, a.sport, a.timer_time, COALESCE(length(s.data), 0) n FROM activity a "
                          "LEFT JOIN stream s USING(id) ORDER BY a.start").fetchall()
        for i, r in enumerate(rows):
            for o in rows[i + 1:i + 8]:
                if o["start"] - r["start"] > 5:
                    break
                if o["sport"] == r["sport"] and abs((o["timer_time"] or 0) - (r["timer_time"] or 0)) <= 2:
                    drop.add(o["id"] if (o["n"], o["id"]) < (r["n"], r["id"]) else r["id"])
        for r in db.execute("SELECT id FROM activity a WHERE json_extract(summary,'$.avg_hr') IS NULL AND COALESCE(distance,0)=0 "
                            "AND EXISTS (SELECT 1 FROM hevy_workout h WHERE abs(h.start - a.start) < 900)"):
            drop.add(r[0])
        for aid in drop:
            self.delete_activity(aid)
        if drop:
            gone = set(self.settings().get("deduped") or []) | drop
            self.set_setting("deduped", sorted(gone))
        return len(drop)

    def backfill_calories(self):
        """Active kcal were added to the monitoring parser later: read them from the stored files once."""
        if self.settings().get("cal_backfill") == 1:
            return 0
        n = 0
        for r in self.db.execute("SELECT sha1 FROM seen_file WHERE kind LIKE 'monitoring%'").fetchall():
            p = self.fit_dir / f"{r['sha1']}.fit"
            if not p.exists():
                continue
            try:
                h = health.parse_health(p)
            except Exception:
                continue
            self.db.executemany("INSERT OR REPLACE INTO cal VALUES (?,?,?)", h.get("cal") or [])
            if h.get("rmr"):
                self.db.execute("INSERT OR REPLACE INTO setting VALUES ('rmr', ?)", (json.dumps(h["rmr"]),))
            n += 1
            if n % 200 == 0:
                self.db.commit()
        self.set_setting("cal_backfill", 1)
        return n

    def backfill_rmr(self):
        """The watch's RMR per day was kept from 27-11-2026 on: read the older values from the stored files once."""
        if self.settings().get("rmr_backfill") == 1:
            return 0
        n = 0
        for r in self.db.execute("SELECT sha1 FROM seen_file WHERE kind LIKE 'monitoring%'").fetchall():
            p = self.fit_dir / f"{r['sha1']}.fit"
            if not p.exists():
                continue
            try:
                for name, f in health.read_messages(p):
                    if name == "monitoring_info":
                        ts = health._ts(f.get("timestamp"))
                        if ts and 800 <= (f.get("resting_metabolic_rate") or 0) <= 4500:  # a few files hold nonsense
                            self.db.execute("INSERT OR REPLACE INTO sample VALUES ('rmr',?,?)", (int(ts), f["resting_metabolic_rate"]))
                            n += 1
                            if n % 100 == 0:
                                self.db.commit()  # never hold the database for long: syncs write too
                        break  # one per file, at the start
            except Exception:
                continue
        self.db.commit()
        self.set_setting("rmr_backfill", 1)
        return n

    def reparse_all(self):
        """Re-run the parsers over every stored FIT file (after parser upgrades)."""
        n = 0
        for r in self.db.execute("SELECT sha1, kind FROM seen_file").fetchall():
            p = self.fit_dir / f"{r['sha1']}.fit"
            if not p.exists():
                continue
            try:
                kind = self._import_fit(r["sha1"], p, "reparse")
                self.db.execute("UPDATE seen_file SET kind=? WHERE sha1=?", (kind, r["sha1"]))
                n += 1
            except Exception:
                log.exception("reparse failed: %s", r["sha1"])
        self.db.commit()
        return n

    # ------------------------------------------------------------ queries
    def profile(self) -> dict:
        """Who you are: what you entered in Settings, else what the watch says, else defaults."""
        cached = self.__dict__.get("_profile_cache")
        if cached and time.time() - cached[0] < 30:
            return cached[1]
        auto = {}
        for r in self.db.execute("SELECT json_extract(summary,'$.profile') FROM activity "
                                 "WHERE json_extract(summary,'$.profile') IS NOT NULL ORDER BY start DESC LIMIT 1"):
            auto = json.loads(r[0])
        rhr = [json.loads(r[0])["bpm"] for r in self.db.execute(
            "SELECT data FROM health_rec WHERE kind='rhr' ORDER BY ts DESC LIMIT 60")]
        if rhr:
            auto["rest_hr"] = sorted(rhr)[len(rhr) // 2]
        user = {k: v for k, v in (self.settings().get("profile") or {}).items() if v not in (None, "")}
        prof = {**auto, **user, "auto": auto}
        self._profile_cache = (time.time(), prof)
        return prof

    def recompute_metrics(self) -> int:
        """Recompute load / VO2 estimates for every activity (after a profile change)."""
        self.__dict__.pop("_profile_cache", None)
        prof = self.profile()
        n = 0
        for r in self.db.execute("SELECT a.id, a.summary, s.data FROM activity a JOIN stream s ON s.id=a.id").fetchall():
            s = json.loads(r["summary"])
            s["pulse"] = training.activity_metrics(s, json.loads(gzip.decompress(r["data"])), prof)
            self.db.execute("UPDATE activity SET summary=? WHERE id=?", (json.dumps(s), r["id"]))
            n += 1
        self.db.commit()
        return n

    def settings(self) -> dict:
        return {r["k"]: json.loads(r["v"]) for r in self.db.execute("SELECT k, v FROM setting")}

    def set_setting(self, k, v):
        self.db.execute("INSERT OR REPLACE INTO setting VALUES (?,?)", (k, json.dumps(v)))
        self.db.commit()
        self.__dict__.pop("_profile_cache", None)

    def touch(self):
        """New data came in: open dashboards see /api/status change and refresh themselves."""
        self.set_setting("changed", time.time())

    KINDS = ("strength", "running", "swimming", "walking", "hiking", "cycling", "other")

    @staticmethod
    def activity_kind(item) -> str:
        """Coarse type used to filter the activity list."""
        if item.get("strength") or item.get("sub_sport") == "strength_training":
            return "strength"
        sp = item.get("sport")
        return sp if sp in ("running", "swimming", "walking", "hiking", "cycling") else "other"

    def _activity_items(self, sport=None):
        """Every watch activity plus every Hevy workout without a watch recording, newest first."""
        out = []
        q, args = "SELECT id, summary, title FROM activity", []
        if sport:
            q += " WHERE sport=?"
            args.append(sport)
        for r in self.db.execute(q, args):
            s = json.loads(r["summary"])
            item = {"id": r["id"], "title": r["title"], **{k: s.get(k) for k in (
                "sport", "sub_sport", "name", "start", "tz_offset", "distance", "timer_time",
                "avg_speed", "avg_hr", "calories", "ascent", "start_lat", "start_lon", "aerobic_te",
                "primary_benefit", "avg_power")}, "load": (s.get("pulse") or {}).get("load")}
            if s.get("sport") in hevy.STRENGTH_SPORTS:
                w = hevy.match_workout(self.db, s["start"], s.get("timer_time") or 0)
                if w:
                    ws = hevy.workout_summary(json.loads(w["data"]), {})
                    item.update(title=item["title"] or ws["title"], strength={k: ws[k] for k in ("sets", "volume", "id")})
            out.append(item)
        # Hevy workouts without a watch recording show up as activities of their own
        if not sport or sport in hevy.STRENGTH_SPORTS:
            for w in self.db.execute("SELECT id, start, end, data FROM hevy_workout").fetchall():
                if hevy.match_activity(self.db, w["start"], w["end"]):
                    continue
                ws = hevy.workout_summary(json.loads(w["data"]), {})
                out.append({"id": "hevy:" + w["id"], "title": ws["title"], "sport": "training",
                            "sub_sport": "strength_training", "start": w["start"], "timer_time": ws["duration"],
                            "distance": None, "source": "hevy", "load": ws["load_est"]["load"],
                            "strength": {k: ws[k] for k in ("sets", "volume", "id")}})
        out.sort(key=lambda x: -(x["start"] or 0))
        return out

    def list_activities(self, limit=50, offset=0, sport=None, kind=None):
        items = self._activity_items(sport)
        if kind:
            items = [i for i in items if self.activity_kind(i) == kind]
        return items[offset:offset + limit]

    def activity_kinds(self) -> dict:
        """How many activities of each type exist (for the filter chips)."""
        counts = {}
        for i in self._activity_items():
            k = self.activity_kind(i)
            counts[k] = counts.get(k, 0) + 1
        has_sets = self.db.execute("SELECT 1 FROM hevy_workout LIMIT 1").fetchone() is not None
        return {"total": sum(counts.values()), "kinds": {k: counts[k] for k in self.KINDS if k in counts},
                "has_sets": has_sets}

    def critical_power(self, before: float | None = None) -> float | None:
        """Estimate running critical power (≈ power at lactate threshold), last 90 days.

        Easy runs never reach threshold, so "best 30 minutes" alone would call
        every easy run a threshold run. Instead we use how power rises with
        heart rate (from laps) and extrapolate to your threshold heart rate.
        Your best ~30 min power is used as a floor (a hard run proves at least that).
        """
        ref = before or time.time()
        rows = self.db.execute(
            "SELECT summary, laps, best_power FROM activity WHERE sport='running' AND start BETWEEN ? AND ?",
            (ref - 90 * 86400, ref + 1)).fetchall()
        pts, floor, lthr, rest = [], 0.0, None, None
        for r in rows:
            s = json.loads(r["summary"])
            if not s.get("avg_power"):
                continue
            lthr = lthr or s.get("lactate_hr") or s.get("threshold_hr")
            if not lthr and s.get("hr_zones") and len(s["hr_zones"]) >= 4:
                lthr = s["hr_zones"][3]  # bottom of zone 4 ("threshold")
            rest = rest or s.get("resting_hr")
            for lp in json.loads(r["laps"]):
                if lp.get("power") and lp.get("hr") and (lp.get("time") or 0) >= 120:
                    pts.append((lp["hr"], lp["power"]))
            if not pts and s.get("avg_hr"):
                pts.append((s["avg_hr"], s["avg_power"]))
            bp = json.loads(r["best_power"] or "{}")
            v30, v20 = bp.get("1800"), bp.get("1200")
            floor = max(floor, v30 or 0, (v20 or 0) * 0.95)
        if not pts:
            return round(floor) or None
        lthr = lthr or 165
        rest = rest or 60
        hrs = [p[0] for p in pts]
        estimate = None
        if max(hrs) - min(hrs) >= 25 and len(pts) >= 8:  # real spread, not just HR drift
            n = len(pts)
            mx, my = sum(hrs) / n, sum(p[1] for p in pts) / n
            sxx = sum((h - mx) ** 2 for h in hrs)
            slope = sum((h - mx) * (p - my) for h, p in pts) / sxx
            if slope > 0:
                estimate = my + slope * (lthr - mx)
        if estimate is None:  # narrow HR range: power proportional to heart-rate reserve
            k = sorted(p / max(1, h - rest) for h, p in pts)[len(pts) // 2]
            estimate = k * (lthr - rest)
        return round(max(estimate, floor))

    def get_activity(self, aid: str) -> dict | None:
        r = self.db.execute("SELECT * FROM activity WHERE id=?", (aid,)).fetchone()
        if not r:
            return None
        s = json.loads(r["summary"])
        srow = self.db.execute("SELECT data FROM stream WHERE id=?", (aid,)).fetchone()
        streams = json.loads(gzip.decompress(srow["data"])) if srow else {}
        laps = json.loads(r["laps"])
        best = json.loads(r["best"])
        t = streams.get("t") or []

        # zones computed locally
        hr_bounds = analysis.hr_zone_bounds(s)
        # the watch's own time-in-zone numbers when present (same as Connect), else compute
        if s.get("hr_zone_time") and len(s["hr_zone_time"]) >= 6:
            hr_z = s["hr_zone_time"][1:6]
        else:
            hr_z = analysis.time_in_zones(streams.get("hr"), t, hr_bounds[1:5]) if hr_bounds else None
        cp = self.settings().get("critical_power") or self.critical_power(s["start"])
        p_bounds = analysis.power_zone_bounds(cp)
        p_z = analysis.time_in_zones(streams.get("power"), t, p_bounds) if p_bounds and streams.get("power") else None

        # personal records: is this activity the best ever for a distance?
        prs = []
        if best:
            for key, label, _m in analysis.BEST_EFFORTS:
                if key not in best:
                    continue
                row = self.db.execute(
                    "SELECT id, best FROM activity WHERE sport=? AND start<=? AND json_extract(best, ?) IS NOT NULL"
                    " ORDER BY json_extract(best, ?) ASC LIMIT 1",
                    (s["sport"], s["start"], f"$.{key}", f"$.{key}")).fetchone()
                if row and row["id"] == aid:
                    prs.append({"key": key, "label": label, "time": best[key]})
            longest = self.db.execute(
                "SELECT id FROM activity WHERE sport=? AND start<=? ORDER BY distance DESC LIMIT 1",
                (s["sport"], s["start"])).fetchone()
            if longest and longest["id"] == aid:
                prs.append({"key": "longest", "label": f"Longest {s['sport'].replace('running','run')}",
                            "distance": s["distance"]})

        strength = None
        if s.get("sport") in hevy.STRENGTH_SPORTS:
            w = hevy.match_workout(self.db, s["start"], s.get("timer_time") or 0)
            if w:
                strength = hevy.workout_detail(self, w["id"])
        return {
            "strength": strength,
            "id": aid, "title": r["title"] or (strength or {}).get("title"), "notes": r["notes"], "summary": s, "laps": laps,
            "has_fit": (self.fit_dir / f"{aid}.fit").exists(),
            "best": best, "best_power": json.loads(r["best_power"] or "{}"), "prs": prs,
            "run_walk": analysis.run_walk(streams, s["sport"]),
            "hr_zones": {"bounds": hr_bounds, "time": hr_z, "names": analysis.HR_ZONE_NAMES} if hr_z else None,
            "power_zones": {"bounds": p_bounds, "time": p_z, "names": analysis.POWER_ZONE_NAMES,
                            "critical_power": cp} if p_z else None,
            "streams": analysis.downsample(streams),
        }

    def update_activity(self, aid, title=None, notes=None):
        self.db.execute("UPDATE activity SET title=COALESCE(?,title), notes=COALESCE(?,notes) WHERE id=?",
                        (title, notes, aid))
        self.db.commit()

    def delete_activity(self, aid):
        self.db.execute("DELETE FROM stream WHERE id=?", (aid,))
        self.db.execute("DELETE FROM activity WHERE id=?", (aid,))
        self.db.execute("DELETE FROM hevy_workout WHERE id=?", ("watch-" + aid,))
        self.db.commit()

    def records(self, sport="running"):
        out = []
        for key, label, metres in analysis.BEST_EFFORTS:
            rows = self.db.execute(
                "SELECT id, start, summary, json_extract(best, ?) AS v FROM activity"
                " WHERE sport=? AND v IS NOT NULL ORDER BY v ASC LIMIT 3",
                (f"$.{key}", sport)).fetchall()
            if rows:
                out.append({"key": key, "label": label, "metres": metres,
                            "top": [{"id": r["id"], "start": r["start"], "time": r["v"]} for r in rows]})
        row = self.db.execute("SELECT id, start, distance FROM activity WHERE sport=? ORDER BY distance DESC LIMIT 1",
                              (sport,)).fetchone()
        if row:
            out.append({"key": "longest", "label": "Longest", "top": [dict(row)]})
        return out

    def weekly(self, weeks=12, sport=None):
        since = time.time() - weeks * 7 * 86400
        q = "SELECT start, distance, timer_time, sport FROM activity WHERE start>=?"
        args = [since]
        if sport:
            q += " AND sport=?"
            args.append(sport)
        return [dict(r) for r in self.db.execute(q + " ORDER BY start", args)]


# ---------------------------------------------------------------- health queries
import datetime as _dt
import os as _os
from zoneinfo import ZoneInfo as _ZI

TZ = _ZI(_os.environ.get("PULSE_TZ", "Europe/Brussels"))
STAGES = {0: "unmeasurable", 1: "awake", 2: "light", 3: "deep", 4: "rem"}


import time as _time


def _rmr(db):
    r = db.execute("SELECT v FROM setting WHERE k='rmr'").fetchone()
    return json.loads(r[0]) if r else None


# ------------------------------------------------------------------ calories burned
# Garmin: total = resting + active.
#  - Resting = the RMR (resting metabolic rate, kcal/day), counted pro rata through the day. The watch
#    computes it as 1.22 × Mifflin-St Jeor from your profile, rounded down. Checked against a Venu 3:
#    exact to the kcal for every value it wrote over a year (e.g. 84 kg, 184 cm, 25 y, man → 2281).
#  - Active = what the watch measures on top: steps all day, heart rate in workouts (Firstbeat).
# PulseMatrix uses the watch's own numbers whenever it has them. For a watch that does not give an RMR
# the same formula runs on your profile; for one without active kcal they are estimated (marked so):
#  - steps outside workouts: 0.000417 kcal per step per kg (0.035 kcal/step at 84 kg; median of 187 days
#    without workouts on a Venu 3)
#  - workouts: the watch's own workout kcal minus the resting part, or else from the average heart rate
#    (Keytel et al. 2005) minus the resting part
STEP_KCAL_PER_KG = 0.000417


def garmin_rmr(sex, age, height_cm, weight_kg) -> int | None:
    """Garmin's resting metabolic rate in kcal/day: 1.22 × Mifflin-St Jeor, rounded down."""
    if not (age and height_cm and weight_kg):
        return None
    s = 5 if sex == "male" else -161 if sex == "female" else -78
    return int(1.22 * (10 * weight_kg + 6.25 * height_cm - 5 * age + s))


def _profile_on(db, day: str) -> dict:
    """Sex, age, height (cm) and weight (kg) on a day: Settings, else the watch's profile; weight from the scale if logged."""
    p = {}
    r = db.execute("SELECT json_extract(summary,'$.profile') FROM activity WHERE json_extract(summary,'$.profile') IS NOT NULL "
                   "ORDER BY start DESC LIMIT 1").fetchone()
    if r and r[0]:
        p.update(json.loads(r[0]))
    s = db.execute("SELECT v FROM setting WHERE k='profile'").fetchone()
    if s:
        p.update({k: v for k, v in (json.loads(s[0]) or {}).items() if v not in (None, "")})
    w = db.execute("SELECT value FROM mm_bio WHERE type='weight' AND deleted=0 AND day<=? ORDER BY day DESC LIMIT 1", (day,)).fetchone()
    weight = (w and w[0]) or p.get("weight")
    h = p.get("height")
    h = h * 100 if h and h < 3 else h
    age = None
    if p.get("birth_year"):
        d = _dt.date.fromisoformat(day)
        bm, bd = p.get("birth_month") or 7, p.get("birth_day") or 1
        age = d.year - p["birth_year"] - ((d.month, d.day) < (bm, bd))
    return {"sex": p.get("sex"), "age": age, "height": h, "weight": weight}


def _keytel(hr, P) -> float:
    """kcal per minute from heart rate (Keytel et al. 2005, without VO2max)."""
    w, a = P.get("weight") or 75, P.get("age") or 35
    if P.get("sex") == "female":
        kj = -20.4022 + 0.4472 * hr - 0.1263 * w + 0.074 * a
    else:
        kj = -55.0969 + 0.6309 * hr + 0.1988 * w + 0.2017 * a
    return max(0.0, kj / 4.184)


def _estimate_active(db, a, b, P, rmr) -> int | None:
    """Active kcal for a watch that does not count them: steps outside workouts + workouts."""
    acts = db.execute("SELECT start, summary FROM activity WHERE start>=? AND start<?", (a, b)).fetchall()
    spans, kcal = [], 0.0
    for start, summ in acts:
        s = json.loads(summ)
        el = s.get("elapsed_time") or s.get("timer_time") or 0
        spans.append((start, start + el))
        rest = s.get("resting_calories") or (rmr or 0) * el / 86400
        if s.get("calories"):
            kcal += max(0, s["calories"] - rest)
        elif s.get("avg_hr") and el:
            kcal += max(0, _keytel(s["avg_hr"], P) * el / 60 - rest)
    steps, prev = 0, {}
    for at, ts, n in db.execute("SELECT atype, ts, steps FROM steps WHERE ts>? AND ts<=? ORDER BY atype, ts", (a, b)):
        p = prev.get(at)
        if p and n >= p[1] and not any(s0 <= ts <= s1 for s0, s1 in spans):
            steps += n - p[1]
        elif not p and not any(s0 <= ts <= s1 for s0, s1 in spans):
            steps += n  # first record of the day: counted from midnight
        prev[at] = (ts, n)
    if not acts and not steps:
        return None
    return round(kcal + steps * STEP_KCAL_PER_KG * (P.get("weight") or 75))


def calories(db, day, a, b, steps=None) -> dict | None:
    now = _time.time()
    if a > now:
        return None
    frac = min(1.0, max(0.0, (now - a) / (b - a)))
    # resting: the watch's RMR of that day, else the same formula on your profile
    r = (db.execute("SELECT value FROM sample WHERE kind='rmr' AND ts<? ORDER BY ts DESC LIMIT 1", (b,)).fetchone()
         or db.execute("SELECT value FROM sample WHERE kind='rmr' AND ts>=? ORDER BY ts LIMIT 1", (b,)).fetchone())
    rmr, rmr_src = (round(r[0]), "watch") if r else (_rmr(db), "watch")
    P = None
    if not rmr:
        P = _profile_on(db, day)
        rmr, rmr_src = garmin_rmr(P["sex"], P["age"], P["height"], P["weight"]), "profile"
    # active: the watch's own count (cumulative per activity type, (a, b] like steps)
    rows = db.execute("SELECT atype, MAX(kcal) FROM cal WHERE ts>? AND ts<=? GROUP BY atype", (a, b)).fetchall()
    worn = db.execute("SELECT MIN(ts), MAX(ts) FROM sample WHERE kind='hr' AND ts>=? AND ts<?", (a, b)).fetchone()
    if rows:
        active, estimated = sum(r[1] for r in rows), False
    else:
        if not (steps or worn[0]):
            return None  # no watch data at all that day
        active = _estimate_active(db, a, b, P or _profile_on(db, day), rmr)
        if active is None:
            return None
        estimated = True
    out = {"active": active, "resting": round(rmr * frac) if rmr else None, "rmr": rmr, "rmr_source": rmr_src}
    out["total"] = out["active"] + (out["resting"] or 0)
    if estimated:
        out["estimated"] = True
    # only a finished day the watch was worn all day gives a fair daily total
    out["complete"] = bool(frac >= 1 and worn[0] and worn[1] - worn[0] >= 20 * 3600)
    return out


def _day_bounds(day: str):
    d = _dt.date.fromisoformat(day)
    a = _dt.datetime.combine(d, _dt.time(), TZ)
    b = _dt.datetime.combine(d + _dt.timedelta(days=1), _dt.time(), TZ)
    return int(a.timestamp()), int(b.timestamp())


def _series(db, kind, a, b):
    rows = [(r[0], r[1]) for r in db.execute(
        "SELECT ts, value FROM sample WHERE kind=? AND ts>=? AND ts<? ORDER BY ts", (kind, a, b))]
    if not rows and kind in ("stress", "bb"):
        # the watch has no value here: PulseMatrix's own estimate, if there is one (see estimate.py)
        rows = _series(db, kind + "_est", a, b)
    return rows


def _estimated(db, kind, a, b) -> bool:
    """True when this range only has PulseMatrix's estimate, not the watch's own values."""
    return (db.execute("SELECT 1 FROM sample WHERE kind=? AND ts>=? AND ts<? LIMIT 1", (kind, a, b)).fetchone() is None
            and db.execute("SELECT 1 FROM sample WHERE kind=? AND ts>=? AND ts<? LIMIT 1", (kind + "_est", a, b)).fetchone() is not None)


def _recs(db, kind, a, b):
    return [(r[0], json.loads(r[1])) for r in db.execute(
        "SELECT ts, data FROM health_rec WHERE kind=? AND ts>=? AND ts<? ORDER BY ts", (kind, a, b))]


def _avg(vals):
    vals = [v for v in vals if v is not None]
    return round(sum(vals) / len(vals), 1) if vals else None


def _summary_night(db, a, b):
    """The watch's own sleep summary whose wake-up falls in [a, b): (start, end, stages, score, extra)."""
    best = None
    for kind in ("sleep_summary", "daily_sleep"):
        for ts, d in _recs(db, kind, a, b):
            if kind == "sleep_summary" and d.get("deep_duration") is not None:
                st = {k: (d.get(f"{k}_duration") or 0) * 60 for k in ("deep", "light", "rem", "awake")}
                st["unmeasurable"] = (d.get("unmeasurable_duration") or 0) * 60
                cand = {"start": d.get("sleep_start_timestamp_utc"), "end": d.get("sleep_end_timestamp_utc") or ts,
                        "stages": st, "score": d.get("sleep_score")}
                if best is None or "stages" not in best or cand["end"] > best["end"]:
                    best = {**(best or {}), **cand}
            elif kind == "daily_sleep":
                extra = {"start": d.get("sleep_start_time"), "end": d.get("sleep_end_time") or ts,
                         "score": d.get("sleep_score"), "daily": d}
                if best is None:
                    best = extra
                elif abs((best.get("end") or 0) - (extra["end"] or 0)) < 3 * 3600:
                    best.setdefault("daily", d)
                    best.setdefault("score", extra["score"])
    return best


def sleep_for(db, day: str) -> dict | None:
    """The main sleep that ends on `day` (wake-up between 00:00 and 15:00, or the evening before)."""
    a, b = _day_bounds(day)
    win_a, win_b = a - 6 * 3600, a + 15 * 3600
    summ = _summary_night(db, a - 2 * 3600, a + 16 * 3600)
    stages = _series(db, "sleep", win_a, win_b)
    segments, totals = [], None
    if stages:
        # split into blocks on gaps > 4 h (levels are only written when the stage changes), keep the longest
        blocks, cur = [], [stages[0]]
        for prev, nxt in zip(stages, stages[1:]):
            if nxt[0] - prev[0] > 4 * 3600:
                blocks.append(cur)
                cur = []
            cur.append(nxt)
        blocks.append(cur)
        block = max(blocks, key=lambda bl: bl[-1][0] - bl[0][0])
        # the watch writes a level when a stage ENDS: the value at ts covers (previous ts, ts].
        # Read this way the totals match the watch's own sleep summary to the minute.
        totals = {v: 0 for v in STAGES.values()}
        for (t0, _), (ts, lvl) in zip(block, block[1:]):
            dur = min(ts - t0, 3 * 3600)
            name = STAGES.get(int(lvl), "unmeasurable")
            totals[name] += dur
            if segments and segments[-1][2] == name and segments[-1][1] == ts - dur:
                segments[-1][1] = ts
            else:
                segments.append([ts - dur, ts, name])
        while segments and segments[0][2] == "awake":
            totals["awake"] -= segments[0][1] - segments[0][0]
            segments.pop(0)
        while segments and segments[-1][2] == "awake":
            totals["awake"] -= segments[-1][1] - segments[-1][0]
            segments.pop()
    if not segments and not summ:
        return None
    if segments:
        start, end = segments[0][0], segments[-1][1]
    else:
        start, end = summ.get("start"), summ.get("end")
    if summ and summ.get("stages"):
        totals = summ["stages"]  # the watch's own totals = what Connect shows
    if not totals or not start or not end:
        return None
    out = {"start": start, "end": end, "segments": segments, "stages": totals,
           "asleep": totals["light"] + totals["deep"] + totals["rem"], "score": (summ or {}).get("score")}
    if summ and summ.get("daily"):
        out["daily_sleep"] = summ["daily"]
    ass = _recs(db, "sleep_assessment", start - 3600, end + 6 * 3600)
    if ass:
        out["sleep_assessment"] = ass[-1][1]
        out["score"] = out["sleep_assessment"].get("overall_sleep_score") or out["score"]
    hr = _series(db, "hr", start, end)
    out["avg_hr"] = _avg(v for _, v in hr)
    out["min_hr"] = (out.get("daily_sleep") or {}).get("min_heart_rate") or min((v for _, v in hr), default=None)
    out["avg_resp"] = _avg(v for _, v in _series(db, "resp", start, end))
    out["avg_spo2"] = _avg(v for _, v in _series(db, "spo2", start, end))
    out["avg_stress"] = _avg(v for _, v in _series(db, "stress", start, end))
    hrv = _series(db, "hrv", start, end)
    out["hrv"] = hrv
    out["avg_hrv"] = _avg(v for _, v in hrv)
    bb = _series(db, "bb", start - 600, end + 600)
    if bb:
        out["bb_start"], out["bb_end"] = bb[0][1], bb[-1][1]
    elif out.get("daily_sleep", {}).get("sleep_start_body_battery") is not None:
        out["bb_start"] = out["daily_sleep"]["sleep_start_body_battery"]
        out["bb_end"] = out["daily_sleep"].get("sleep_end_body_battery")
    return out


def day_summary(db, day: str, detail=False) -> dict:
    a, b = _day_bounds(day)
    out = {"day": day}
    # steps: last cumulative value per activity type, summed
    # (a, b]: the watch writes the day's final totals at exactly midnight; that record belongs to the day before
    rows = db.execute("SELECT atype, MAX(steps) FROM steps WHERE ts>? AND ts<=? GROUP BY atype", (a, b)).fetchall()
    out["steps"] = sum(r[1] for r in rows) if rows else None
    rhr = _recs(db, "rhr", a, b)
    out["rhr"] = rhr[-1][1]["bpm"] if rhr else None
    stress = _series(db, "stress", a, b)
    est = {k: _estimated(db, k, a, b) for k in ("stress", "bb")}
    if any(est.values()):
        out["estimated"] = [k for k, v in est.items() if v]
    if stress:
        out["stress_avg"] = round(sum(v for _, v in stress) / len(stress))
        cats = {"rest": 0, "low": 0, "medium": 0, "high": 0}
        for i, (ts, v) in enumerate(stress):
            dur = min((stress[i + 1][0] if i + 1 < len(stress) else ts + 180) - ts, 600)
            cats["rest" if v <= 25 else "low" if v <= 50 else "medium" if v <= 75 else "high"] += dur
        out["stress_time"] = cats
    bb = _series(db, "bb", a, b)
    if bb:
        out["bb_high"] = max(v for _, v in bb)
        out["bb_low"] = min(v for _, v in bb)
        out["bb_last"] = bb[-1][1]
        out["bb_charged"] = round(sum(max(0, y[1] - x[1]) for x, y in zip(bb, bb[1:])))
        out["bb_drained"] = round(sum(max(0, x[1] - y[1]) for x, y in zip(bb, bb[1:])))
    hr = _series(db, "hr", a, b)
    if hr:
        out["hr_min"] = min(v for _, v in hr)
        out["hr_max"] = max(v for _, v in hr)
    im = db.execute("SELECT kind, SUM(value) FROM sample WHERE kind IN ('im_moderate','im_vigorous') AND ts>=? AND ts<? GROUP BY kind",
                    (a, b)).fetchall()
    imd = {k: v for k, v in im}
    if not imd:
        # the Venu 3 does not log intensity minutes in its monitoring files: take them from activities
        r = db.execute("SELECT SUM(json_extract(summary,'$.pulse.im_moderate')), SUM(json_extract(summary,'$.pulse.im_vigorous'))"
                       " FROM activity WHERE start>=? AND start<?", (a, b)).fetchone()
        if r and (r[0] or r[1]):
            imd = {"im_moderate": r[0] or 0, "im_vigorous": r[1] or 0}
    if imd:
        out["intensity"] = {"moderate": imd.get("im_moderate", 0), "vigorous": imd.get("im_vigorous", 0),
                            "total": imd.get("im_moderate", 0) + 2 * imd.get("im_vigorous", 0)}
    hs = _recs(db, "hrv_summary", a, b)
    if hs:
        out["hrv_status"] = hs[-1][1]
    need = _recs(db, "sleep_need", a - 86400, b)
    if need:
        out["sleep_need"] = need[-1][1]["need"] * 60
    tr = _recs(db, "training_readiness", a, b)
    if tr:
        out["readiness"] = tr[-1][1]
    # calories, the way Garmin counts them: resting (RMR, pro rata through the day) + active (see calories())
    cal = calories(db, day, a, b, out.get("steps"))
    if cal:
        out["calories"] = cal
    # Garmin's own daily summary (from the data export) fills days without watch files
    g = db.execute("SELECT data FROM daily WHERE day=?", (day,)).fetchone()
    if g:
        g = json.loads(g[0])
        for k in ("steps", "rhr", "stress_avg", "bb_high", "bb_low"):
            if out.get(k) is None and g.get(k) is not None:
                out[k] = g[k]
        if "calories" not in out and g.get("calories"):
            out["calories"] = g["calories"]
        if "intensity" not in out and g.get("intensity"):
            out["intensity"] = g["intensity"]
        if "bb_last" not in out and g.get("bb_last") is not None:
            out["bb_last"] = g["bb_last"]
    # MacroMatrix: what you ate, and your weight
    n = db.execute("SELECT COUNT(*), SUM(kcal), SUM(protein), SUM(carbs), SUM(fat) FROM mm_diary WHERE day=? AND deleted=0",
                   (day,)).fetchone()
    if n and n[0]:
        out["food"] = {"kcal": round(n[1] or 0), "protein": round(n[2] or 0), "carbs": round(n[3] or 0), "fat": round(n[4] or 0)}
    for t in ("weight", "body_fat"):
        w = db.execute("SELECT value FROM mm_bio WHERE day=? AND type=? AND deleted=0 ORDER BY id DESC LIMIT 1", (day, t)).fetchone()
        if w:
            out[t] = w[0]
    sl = sleep_for(db, day)
    if sl:
        out["sleep"] = sl if detail else {k: sl.get(k) for k in ("start", "end", "asleep", "score", "stages", "avg_hrv", "bb_end")}
    if detail:
        out["series"] = {k: _series(db, k, a, b) for k in ("hr", "stress", "bb", "resp", "spo2")}
    return out


def _store_health_days(self, days: int = 28, end: str | None = None):
    end_d = _dt.date.fromisoformat(end) if end else _dt.datetime.now(TZ).date()
    return [day_summary(self.db, (end_d - _dt.timedelta(days=i)).isoformat()) for i in range(days - 1, -1, -1)]


def _store_health_day(self, day: str):
    return day_summary(self.db, day, detail=True)


def _store_health_range(self):
    r = self.db.execute("SELECT MIN(ts), MAX(ts) FROM (SELECT ts FROM sample UNION ALL SELECT ts FROM health_rec WHERE ts > 0)").fetchone()
    if not r or r[0] is None:
        return None
    f = lambda t: _dt.datetime.fromtimestamp(t, TZ).date().isoformat()
    return {"first": f(r[0]), "last": f(r[1])}


Store.health_days = _store_health_days
Store.health_day = _store_health_day
Store.health_range = _store_health_range


# ---------------------------------------------------------------- training overview
def _local_day(ts):
    return _dt.datetime.fromtimestamp(ts, TZ).date()


def _store_training(self):
    db = self.db
    prof = self.profile()
    now = time.time()
    today = _dt.datetime.now(TZ).date()
    span = 400
    first_day = today - _dt.timedelta(days=span - 1)
    rows = db.execute("SELECT id, start, sport, summary, best FROM activity WHERE start>=? ORDER BY start",
                      (_dt.datetime.combine(first_day, _dt.time(), TZ).timestamp(),)).fetchall()
    acts = []
    for r in rows:
        s = json.loads(r["summary"])
        acts.append({"id": r["id"], "start": r["start"], "sport": r["sport"], "s": s, "p": s.get("pulse") or {},
                     "best": json.loads(r["best"] or "{}")})

    # ---- daily load and the load model
    load = [0.0] * span
    zones_by_day = [[0.0] * 5 for _ in range(span)]
    im_mod = [0] * span
    im_vig = [0] * span
    for a in acts:
        i = (_local_day(a["start"]) - first_day).days
        if 0 <= i < span:
            load[i] += a["p"].get("load") or 0
            for k, z in enumerate(a["p"].get("load_zones") or []):
                zones_by_day[i][k] += z
            im_mod[i] += a["p"].get("im_moderate") or 0
            im_vig[i] += a["p"].get("im_vigorous") or 0
    # strength workouts from Hevy: estimated load (session-RPE). When the watch also recorded the
    # workout, take whichever is higher — heart rate badly underestimates lifting.
    strength_load = [0.0] * span
    by_id = {a["id"]: a for a in acts}
    t0 = _dt.datetime.combine(first_day, _dt.time(), TZ).timestamp()
    for r in db.execute("SELECT data, start, end FROM hevy_workout WHERE start>=?", (t0,)).fetchall():
        ws = hevy.workout_summary(json.loads(r["data"]), {})
        est = ws["load_est"]["load"]
        i = (_local_day(r["start"]) - first_day).days
        if not (0 <= i < span):
            continue
        m = hevy.match_activity(db, r["start"], r["end"])
        if m and m["timer_time"]:
            # the watch knows how long you really trained (Hevy may have run on for hours)
            data = json.loads(r["data"])
            est = hevy.estimated_load([st for e in data.get("exercises", []) for st in e.get("sets", [])], m["timer_time"])["load"]
        if m and m["id"] in by_id:
            hr_load = by_id[m["id"]]["p"].get("load") or 0
            extra = max(0.0, est - hr_load)
        else:
            extra = est
        load[i] += extra
        strength_load[i] += extra
    acute = [v * 7 for v in training.ewma(load, 7)]
    chronic = [v * 7 for v in training.ewma(load, 28)]
    fitness = training.ewma(load, 42)
    fatigue = training.ewma(load, 7)
    ratio = round(acute[-1] / chronic[-1], 2) if chronic[-1] > 5 else None
    last_n = 120
    days = [(first_day + _dt.timedelta(days=i)).isoformat() for i in range(span)]
    series = [{"day": days[i], "load": round(load[i], 1), "strength": round(strength_load[i], 1), "acute": round(acute[i]), "chronic": round(chronic[i]),
               "fitness": round(fitness[i], 1), "fatigue": round(fatigue[i], 1),
               "form": round(fitness[i] - fatigue[i], 1)} for i in range(span - last_n, span)]
    z28 = [sum(zones_by_day[i][k] for i in range(span - 28, span)) for k in range(5)]
    focus = training.load_focus(z28)

    # ---- VO2 max: the watch's values, plus calibrated estimates from steady runs
    pairs = [(a["s"]["vo2max"], a["p"]["vo2_est"]) for a in acts if a["s"].get("vo2max") and a["p"].get("vo2_est")]
    cal = statistics.median(w / e for w, e in pairs) if pairs else 0.85
    vo2_pts = []
    for a in acts:
        w, e = a["s"].get("vo2max"), a["p"].get("vo2_est")
        if w or e:
            vo2_pts.append({"t": a["start"], "watch": w, "estimate": round(e * cal, 1) if e else None, "id": a["id"]})
    recent = [p for p in vo2_pts if p["t"] > now - 90 * 86400]
    watch_recent = [p["watch"] for p in recent if p["watch"]]
    est_recent = [p["estimate"] for p in recent if p["estimate"]]
    vo2 = watch_recent[-1] if watch_recent else (round(statistics.median(est_recent[-5:]), 1) if est_recent else None)
    vo2_source = "watch" if watch_recent else "estimate" if est_recent else None

    def val(p):
        return p["watch"] or p["estimate"]
    a14 = [val(p) for p in vo2_pts if p["t"] > now - 14 * 86400]
    b14 = [val(p) for p in vo2_pts if now - 42 * 86400 < p["t"] <= now - 14 * 86400]
    trend = round(statistics.fmean(a14) - statistics.fmean(b14), 1) if a14 and b14 else None

    first_hevy = db.execute("SELECT MIN(start) FROM hevy_workout").fetchone()[0]
    first_act = min([x for x in (acts[0]["start"] if acts else None, first_hevy) if x] or [now])
    sessions_28 = sum(1 for i in range(span - 28, span) if load[i] > 0)
    status, status_text = training.training_status(trend, ratio, acute[-1], chronic[-1],
                                                    int((now - first_act) / 86400), sessions_28)

    # ---- fitness age and what drives it
    age = training.age_at(prof, today)
    sex = prof.get("sex") or "male"
    vig_week = round(sum(im_vig[-28:]) / 4)
    mod_week = round(sum(im_mod[-28:]) / 4)
    bmi = round(prof["weight"] / prof["height"] ** 2, 1) if prof.get("weight") and prof.get("height") else None
    fit_age = None
    if vo2:
        fit_age = {"value": training.fitness_age(vo2, sex), "age": round(age, 1) if age else None,
                   "rating": training.vo2_rating(vo2, age, sex),
                   "factors": [
                       {"key": "vigorous", "label": "Vigorous minutes / week", "value": vig_week, "target": "≥ 75",
                        "ok": vig_week >= 75},
                       {"key": "rhr", "label": "Resting heart rate", "value": prof.get("rest_hr"), "target": "≤ 60 bpm",
                        "ok": (prof.get("rest_hr") or 99) <= 60},
                       {"key": "bmi", "label": "BMI", "value": bmi, "target": "18.5 – 25",
                        "ok": bmi is not None and 18.5 <= bmi < 25},
                   ]}

    # ---- recovery: the watch's recovery time after the last activity, else from load
    recovery = None
    for a in reversed(acts):
        end = a["start"] + (a["s"].get("elapsed_time") or a["s"].get("timer_time") or 0)
        hours = (a["s"]["recovery_time"] / 60) if a["s"].get("recovery_time") else (a["p"].get("load") or 0) * 0.3
        if hours:
            left = max(0.0, (end + hours * 3600 - now) / 3600)
            recovery = {"hours_total": round(hours, 1), "hours_left": round(left, 1), "after": a["id"],
                        "source": "watch" if a["s"].get("recovery_time") else "estimate"}
            break

    # ---- readiness
    tday = today.isoformat()
    sl = sleep_for(db, tday)
    hist = [x for x in (sleep_for(db, (today - _dt.timedelta(days=i)).isoformat()) for i in range(3)) if x]
    hist_scores = [x["score"] for x in hist if x.get("score")]
    hrv = _recs(db, "hrv_summary", int(now - 36 * 3600), int(now + 3600))
    hrv_part = None
    if hrv:
        h = hrv[-1][1]
        avg, lo, hi = h.get("last_night_average"), h.get("baseline_balanced_lower"), h.get("baseline_balanced_upper")
        if avg and lo and hi:
            hrv_part = 90 if lo <= avg <= hi else 80 if avg > hi else max(20, 90 - (lo - avg) * 6)
    yday = day_summary(db, (today - _dt.timedelta(days=1)).isoformat())
    load_part = None
    if ratio is not None:
        load_part = 100 if ratio <= 1.0 else max(0, 100 - (ratio - 1.0) * 100)
    ready = training.readiness({
        "sleep": sl.get("score") if sl else None,
        "recovery": round(max(0, 100 - recovery["hours_left"] / 72 * 100)) if recovery else None,
        "hrv": round(hrv_part) if hrv_part is not None else None,
        "load": round(load_part) if load_part is not None else None,
        "sleep_history": round(statistics.fmean(hist_scores)) if hist_scores else None,
        "stress": 100 - yday["stress_avg"] if yday.get("stress_avg") is not None else None,
    })

    # ---- race predictions
    by_key = {k: m for k, _l, m in analysis.BEST_EFFORTS}
    best_vdot, best_from = None, None
    for a in acts:
        if a["sport"] != "running" or a["start"] < now - 120 * 86400:
            continue
        efforts = [(by_key[k], t) for k, t in a["best"].items() if k in by_key and by_key[k] >= 1600]
        efforts += [(b["distance"], b["time"]) for b in a["s"].get("watch_best") or [] if (b.get("distance") or 0) >= 1600]
        for m, t in efforts:
            v = training.vdot_from_effort(m, t)
            if best_vdot is None or v > best_vdot:
                best_vdot, best_from = v, {"id": a["id"], "metres": m, "time": t, "start": a["start"]}
    races = [{"key": k, "label": l, "metres": m,
              "from_vo2": training.predict_time(vo2, m) if vo2 else None,
              "from_efforts": training.predict_time(best_vdot, m) if best_vdot else None} for k, l, m in training.RACES]

    # ---- weekly: load and intensity minutes, Monday-based, 12 weeks
    weeks = []
    monday = today - _dt.timedelta(days=today.weekday())
    for w in range(11, -1, -1):
        ws = monday - _dt.timedelta(weeks=w)
        idx = [(ws - first_day).days + d for d in range(7)]
        idx = [i for i in idx if 0 <= i < span]
        weeks.append({"week": ws.isoformat(), "load": round(sum(load[i] for i in idx)),
                      "strength_load": round(sum(strength_load[i] for i in idx)),
                      "moderate": sum(im_mod[i] for i in idx), "vigorous": sum(im_vig[i] for i in idx),
                      "intensity": sum(im_mod[i] + 2 * im_vig[i] for i in idx)})

    return {
        "profile": {k: prof.get(k) for k in ("sex", "birth_year", "height", "weight", "max_hr", "rest_hr")},
        "load": {"acute": round(acute[-1]), "chronic": round(chronic[-1]), "ratio": ratio,
                 "status": training.load_status(ratio),
                 "optimal": [round(chronic[-1] * 0.8), round(chronic[-1] * 1.3)],
                 "fitness": round(fitness[-1], 1), "fatigue": round(fatigue[-1], 1),
                 "form": round(fitness[-1] - fatigue[-1], 1), "series": series},
        "focus": focus,
        "vo2max": {"value": vo2, "source": vo2_source, "trend": trend, "points": vo2_pts[-200:],
                   "calibration": round(cal, 3), "calibrated_on": len(pairs)},
        "status": {"name": status, "text": status_text},
        "fitness_age": fit_age,
        "recovery": recovery,
        "readiness": ready,
        "races": races, "race_basis": best_from,
        "weeks": weeks,
    }


import statistics  # noqa: E402

Store.training = _store_training


def _store_calendar(self, month: str):
    """All activities and Hevy workouts in a month, by local day, with totals."""
    y, m = map(int, month.split("-"))
    first = _dt.date(y, m, 1)
    nxt = _dt.date(y + (m == 12), m % 12 + 1, 1)
    a = _dt.datetime.combine(first, _dt.time(), TZ).timestamp()
    b = _dt.datetime.combine(nxt, _dt.time(), TZ).timestamp()
    items = [x for x in self.list_activities(5000) if x.get("start") and a <= x["start"] < b]
    days: dict[str, list] = {}
    totals: dict[str, dict] = {}
    for x in sorted(items, key=lambda x: x["start"]):
        d = _local_day(x["start"]).isoformat()
        days.setdefault(d, []).append({k: x.get(k) for k in ("id", "title", "sport", "sub_sport", "start", "distance",
                                                              "timer_time", "strength", "load", "tz_offset")})
        kind = "strength" if x.get("strength") or x.get("sub_sport") == "strength_training" else x.get("sport") or "other"
        t = totals.setdefault(kind, {"count": 0, "distance": 0.0, "time": 0.0, "volume": 0, "sets": 0})
        t["count"] += 1
        t["distance"] += x.get("distance") or 0
        t["time"] += x.get("timer_time") or 0
        if x.get("strength"):
            t["volume"] += x["strength"]["volume"]
            t["sets"] += x["strength"]["sets"]
    return {"month": month, "first_weekday": first.weekday(), "days_in_month": (nxt - first).days,
            "days": days, "totals": totals, "active_days": len(days)}


Store.calendar = _store_calendar
