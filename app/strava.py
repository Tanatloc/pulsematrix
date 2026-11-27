"""Strava: your activities (with route, heart rate, pace, power) copied into PulseMatrix, read-only.

Strava only lets an app read the data of the person who made it until Strava approves it, so every
person makes their own small "API application" on strava.com/settings/api (free, two minutes) and
enters its Client ID and Client Secret in PulseMatrix. Then a normal Strava sign-in (OAuth) follows.

- Scope `activity:read_all` (also private activities), nothing else; PulseMatrix never writes to Strava.
- Activities that the watch already gave PulseMatrix (same time) are skipped.
- Strava allows 100 requests per 15 minutes and 1000 per day per app: a sync takes at most
  40 activities, so a long history comes in over a few runs.
- Disconnecting revokes PulseMatrix's access at Strava and removes the copies.
"""
from __future__ import annotations

import calendar
import json
import logging
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request

log = logging.getLogger("pulse.strava")

API = "https://www.strava.com/api/v3"
SOURCE = "strava"
PER_RUN = 40
UA = "PulseMatrix (self-hosted)"

SPORTS = {
    "Run": ("running", "generic"), "TrailRun": ("running", "trail"), "VirtualRun": ("running", "virtual_activity"),
    "Walk": ("walking", "generic"), "Hike": ("hiking", "generic"),
    "Ride": ("cycling", "road"), "GravelRide": ("cycling", "gravel_cycling"), "MountainBikeRide": ("cycling", "mountain"),
    "EBikeRide": ("cycling", "e_bike_fitness"), "EMountainBikeRide": ("cycling", "e_bike_mountain"),
    "VirtualRide": ("cycling", "virtual_activity"), "Velomobile": ("cycling", "generic"),
    "Swim": ("swimming", "lap_swimming"), "WeightTraining": ("training", "strength_training"),
    "Crossfit": ("training", "cardio_training"), "HighIntensityIntervalTraining": ("training", "cardio_training"),
    "Yoga": ("training", "yoga"), "Pilates": ("training", "pilates"), "Workout": ("training", "generic"),
    "Rowing": ("rowing", "generic"), "VirtualRow": ("rowing", "indoor_rowing"), "Elliptical": ("fitness_equipment", "elliptical"),
    "StairStepper": ("fitness_equipment", "stair_climbing"), "AlpineSki": ("alpine_skiing", "generic"),
    "NordicSki": ("cross_country_skiing", "generic"), "Snowboard": ("snowboarding", "generic"),
    "InlineSkate": ("inline_skating", "generic"), "Kayaking": ("kayaking", "generic"), "Canoeing": ("paddling", "generic"),
    "StandUpPaddling": ("stand_up_paddleboarding", "generic"), "Surfing": ("surfing", "generic"),
    "RockClimbing": ("rock_climbing", "generic"), "Soccer": ("soccer", "generic"), "Tennis": ("tennis", "generic"),
}


def _ts(a) -> int:
    return calendar.timegm(time.strptime(a["start_date"], "%Y-%m-%dT%H:%M:%SZ"))


class AuthError(Exception):
    pass


def _http(method, url, token=None, form=None):
    data = urllib.parse.urlencode(form).encode() if form is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={"User-Agent": UA, "Accept": "application/json"})
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        body = e.read()[:300].decode(errors="replace")
        if e.code == 401:
            raise AuthError(body)
        if e.code == 429:
            raise RuntimeError("Strava rate limit reached, PulseMatrix tries again later")
        raise RuntimeError(f"Strava answered {e.code}: {body}")


# ------------------------------------------------------------------ connecting

def start(store, aid: int, client_id: str, client_secret: str, redirect: str) -> str:
    """Saves the app details and returns the Strava sign-in address."""
    client_id = str(client_id).strip()
    if not client_id.isdigit() or not client_secret.strip():
        raise ValueError("Enter the Client ID (a number) and the Client Secret")
    state = f"{aid}.{secrets.token_urlsafe(16)}"
    store.set_setting("strava_app", {"client_id": client_id, "client_secret": client_secret.strip(), "state": state,
                                     "redirect": redirect})
    q = urllib.parse.urlencode({"client_id": client_id, "response_type": "code", "redirect_uri": redirect,
                                "approval_prompt": "auto", "scope": "activity:read_all", "state": state})
    return f"https://www.strava.com/oauth/authorize?{q}"


def finish(store, state: str, code: str, scope: str):
    a = store.settings().get("strava_app") or {}
    if not a or not secrets.compare_digest(a.get("state") or "", state or ""):
        raise ValueError("This sign-in link is not valid any more. Start again in Settings.")
    if "activity:read" not in (scope or ""):
        raise ValueError("PulseMatrix needs permission to read your activities.")
    t = _http("POST", "https://www.strava.com/oauth/token", form={
        "client_id": a["client_id"], "client_secret": a["client_secret"], "code": code, "grant_type": "authorization_code"})
    ath = t.get("athlete") or {}
    store.set_setting("strava_tokens", {"access": t["access_token"], "refresh": t["refresh_token"], "expires": t["expires_at"],
                                        "athlete": " ".join(x for x in (ath.get("firstname"), ath.get("lastname")) if x)})
    a.pop("state", None)
    store.set_setting("strava_app", a)
    store.set_setting("strava_expired", False)


def _token(store) -> str:
    t = store.settings().get("strava_tokens")
    if not t:
        raise AuthError("not connected")
    if t["expires"] - time.time() > 300:
        return t["access"]
    a = store.settings().get("strava_app") or {}
    r = _http("POST", "https://www.strava.com/oauth/token", form={
        "client_id": a.get("client_id"), "client_secret": a.get("client_secret"), "grant_type": "refresh_token",
        "refresh_token": t["refresh"]})
    t.update(access=r["access_token"], refresh=r["refresh_token"], expires=r["expires_at"])
    store.set_setting("strava_tokens", t)
    return t["access"]


def disconnect(store):
    try:
        _http("POST", "https://www.strava.com/oauth/deauthorize", token=_token(store))
    except Exception as e:
        log.warning("strava deauthorize: %s", e)
    db = store.db
    for (aid,) in db.execute("SELECT id FROM activity WHERE source=?", (SOURCE,)).fetchall():
        store.delete_activity(aid)
    db.commit()
    for k in ("strava_tokens", "strava_app", "strava_seen", "strava_last", "strava_expired"):
        store.set_setting(k, None)


# ------------------------------------------------------------------ copying

def _activity(a, st) -> dict:
    start = _ts(a)
    sport, sub = SPORTS.get(a.get("sport_type") or a.get("type") or "", ("generic", "generic"))
    is_run = sport in ("running", "walking", "hiking")
    data = lambda k: (st.get(k) or {}).get("data") or []
    t = data("time")
    streams = {}
    if t:
        streams["t"] = t
        n = len(t)
        fit = lambda xs: xs if len(xs) == n else None
        ll = fit(data("latlng"))
        if ll:
            streams["lat"] = [round(p[0], 6) if p else None for p in ll]
            streams["lon"] = [round(p[1], 6) if p else None for p in ll]
        for key, ours, f in (("heartrate", "hr", None), ("altitude", "alt", None), ("distance", "dist", None),
                             ("velocity_smooth", "speed", None), ("watts", "power", None),
                             ("cadence", "cad", (lambda c: c * 2 if c else c) if is_run else None)):
            xs = fit(data(key))
            if xs and any(x is not None for x in xs):
                streams[ours] = [f(x) for x in xs] if f else xs
    summary = {
        "sport": sport, "sub_sport": sub, "name": a.get("name"), "start": start, "tz_offset": a.get("utc_offset"),
        "distance": a.get("distance") or None, "timer_time": a.get("moving_time") or a.get("elapsed_time"),
        "elapsed_time": a.get("elapsed_time"), "moving_time": a.get("moving_time"),
        "avg_speed": a.get("average_speed") or None, "max_speed": a.get("max_speed") or None,
        "avg_hr": round(a["average_heartrate"]) if a.get("average_heartrate") else None,
        "max_hr": round(a["max_heartrate"]) if a.get("max_heartrate") else None,
        "avg_cad": (round(a["average_cadence"] * (2 if is_run else 1)) if a.get("average_cadence") else None), "max_cad": None,
        "avg_power": round(a["average_watts"]) if a.get("average_watts") else None, "max_power": a.get("max_watts"),
        "np": a.get("weighted_average_watts"), "ascent": a.get("total_elevation_gain"), "descent": None,
        "min_alt": a.get("elev_low"), "max_alt": a.get("elev_high"),
        "calories": round(a["calories"]) if a.get("calories") else (round(a["kilojoules"]) if a.get("kilojoules") else None),  # kJ of work ≈ kcal burned
        "device": {"product": "strava", "software": a.get("device_name")},
    }
    from .fit import _fill_from_streams
    _fill_from_streams(summary, [], streams, start)
    return {"summary": summary, "laps": [], "streams": streams}


def _overlaps_other(db, start, dur) -> bool:
    return db.execute("SELECT 1 FROM activity WHERE source != ? AND start < ? AND start + COALESCE(timer_time, 0) > ? LIMIT 1",
                      (SOURCE, start + dur - 120, start + 120)).fetchone() is not None


def sync(store) -> dict:
    s = store.settings()
    if not s.get("strava_tokens"):
        return {"activities": 0}
    token = _token(store)
    seen = set(s.get("strava_seen") or [])
    db = store.db
    new, page, todo = 0, 1, []
    after = int(s.get("strava_after") or 0)
    while len(todo) < PER_RUN:
        acts = _http("GET", f"{API}/athlete/activities?after={after}&per_page=100&page={page}", token=token)
        if not acts:
            break
        todo += [a for a in acts if str(a["id"]) not in seen]
        page += 1
    for a in sorted(todo, key=lambda a: a["start_date"])[:PER_RUN]:
        sid = str(a["id"])
        start = _ts(a)
        if not _overlaps_other(db, start, a.get("elapsed_time") or 0):
            keys = "time,latlng,distance,altitude,heartrate,cadence,watts,velocity_smooth"
            st = {} if a.get("manual") else _http("GET", f"{API}/activities/{sid}/streams?keys={keys}&key_by_type=true", token=token)
            store.store_activity(f"strava-{sid}", _activity(a, st), SOURCE)
            db.commit()
            new += 1
        seen.add(sid)
        store.set_setting("strava_seen", sorted(seen))
    # the next run starts at the newest activity that is fully handled
    if todo and len(todo) <= PER_RUN:
        newest = max(_ts(a) for a in todo)
        store.set_setting("strava_after", max(after, newest - 86400))
    store.set_setting("strava_last", {"at": int(time.time()), "new": new, "waiting": max(0, len(todo) - PER_RUN)})
    return {"activities": new}
