"""PulseMatrix: a private, self-hosted home for your watch data."""
from __future__ import annotations

import asyncio
import datetime as dt
import logging
import os
import re
import urllib.request
import zipfile
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Body, FastAPI, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.background import BackgroundTask

from . import auth, export, healthconnect, hevy, macromatrix, milestones, strava, today
from .store import TZ, Store

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
log = logging.getLogger("pulse")

DATA = Path(os.environ.get("PULSE_DATA", Path(__file__).resolve().parent.parent / "data"))
STATIC = Path(__file__).parent / "static"
HEVY_EVERY = int(os.environ.get("PULSE_HEVY_SECONDS", "900"))
MM_EVERY = int(os.environ.get("PULSE_MM_SECONDS", "600"))
STRAVA_EVERY = int(os.environ.get("PULSE_STRAVA_SECONDS", "900"))
SCAN_EVERY = int(os.environ.get("PULSE_SCAN_SECONDS", "10"))
# Map tiles are fetched by the server (never by your phone) and cached on disk.
TILE_URL = os.environ.get("PULSE_TILES", "https://tile.openstreetmap.org/{z}/{x}/{y}.png")
TILE_UA = "PulseMatrix/1.0 (self-hosted fitness log)"

accounts = auth.Accounts(DATA, Store)


class _CurrentStore:
    """`store` is the data of whoever made this request (see auth.py): every account has its own."""

    def __getattr__(self, name):
        return getattr(accounts.store(), name)


store = _CurrentStore()


def _any_new(r) -> bool:
    """Did an import or sync bring in anything (counts other than skipped files and errors)?"""
    if isinstance(r, dict):
        return any(_any_new(v) for k, v in r.items() if k not in ("skipped", "other", "errors", "deleted_ids"))
    return isinstance(r, (int, float)) and not isinstance(r, bool) and r > 0


async def _scanner():
    while True:
        for aid, st in accounts.all_stores():
            try:
                r = await asyncio.to_thread(st.scan_inbox)
                if r["added"] or r["errors"]:
                    log.info("inbox %s: %s", aid, r)
                if r["added"]:
                    await asyncio.to_thread(st.dedupe)
                if _any_new(r):
                    st.touch()
            except Exception:
                log.exception("inbox scan failed")
        await asyncio.sleep(SCAN_EVERY)


async def _hevy_loop():
    await asyncio.sleep(20)
    while True:
        for aid, st in accounts.all_stores():
            key = st.settings().get("hevy_api_key")
            if key:
                try:
                    r = await asyncio.to_thread(hevy.sync, st, key)
                    if r["workouts"] or r["deleted"]:
                        log.info("hevy %s: %s", aid, r)
                        st.touch()
                except Exception as e:
                    log.warning("hevy sync failed: %s", e)
        await asyncio.sleep(HEVY_EVERY)


async def _mm_loop():
    await asyncio.sleep(30)
    while True:
        for aid, st in accounts.all_stores():
            if st.settings().get("mm_token"):
                try:
                    r = await asyncio.to_thread(macromatrix.sync, st)
                    if any(r.values()):
                        log.info("macromatrix %s: %s", aid, r)
                        st.touch()
                except macromatrix.AuthError:
                    log.warning("macromatrix: session expired, sign in again in Settings")
                    st.set_setting("mm_expired", True)
                except Exception as e:
                    log.warning("macromatrix sync failed: %s", e)
        await asyncio.sleep(MM_EVERY)


async def _strava_loop():
    await asyncio.sleep(40)
    while True:
        for aid, st in accounts.all_stores():
            if st.settings().get("strava_tokens"):
                try:
                    r = await asyncio.to_thread(strava.sync, st)
                    if r["activities"]:
                        log.info("strava %s: %s", aid, r)
                        st.touch()
                except strava.AuthError:
                    log.warning("strava: access ended, connect again in Settings")
                    st.set_setting("strava_expired", True)
                except Exception as e:
                    log.warning("strava sync failed: %s", e)
        await asyncio.sleep(STRAVA_EVERY)


async def _backfill():
    await asyncio.sleep(5)
    for aid, st in accounts.all_stores():
        try:
            d = await asyncio.to_thread(st.dedupe)
            if d:
                log.info("dedupe %s: hid %s duplicate activities", aid, d)
            n = await asyncio.to_thread(st.backfill_calories)
            if n:
                log.info("calories %s: read %s monitoring files", aid, n)
            n = await asyncio.to_thread(st.backfill_rmr)
            if n:
                log.info("rmr %s: %s values from monitoring files", aid, n)
        except Exception:
            log.exception("calorie backfill failed")


@asynccontextmanager
async def lifespan(_app):
    tasks = [asyncio.create_task(_scanner()), asyncio.create_task(_hevy_loop()), asyncio.create_task(_mm_loop()),
             asyncio.create_task(_strava_loop()), asyncio.create_task(_backfill())]
    yield
    for t in tasks:
        t.cancel()


app = FastAPI(title="PulseMatrix", lifespan=lifespan, docs_url=None, redoc_url=None)


@app.middleware("http")
async def require_sign_in(request: Request, call_next):
    """Every data route needs an account (see auth.py); the page itself and its files load freely."""
    p = request.url.path
    # Strava's sign-in comes back to /api/strava/callback, possibly in another browser: it is checked
    # with the one-time code PulseMatrix put in the link instead (see strava.py)
    if ((p.startswith("/api/") and not p.startswith("/api/auth/") and p != "/api/strava/callback")
            or p.startswith("/tiles/")):
        aid, _a, why = await asyncio.to_thread(auth.who, accounts, request)
        if not aid:
            return JSONResponse({"detail": why}, status_code=401)
        auth.current_user.set(aid)
    return await call_next(request)


def _cookie(resp, request, token):
    resp.set_cookie(auth.COOKIE, token, max_age=auth.SESSION_DAYS * 86400, httponly=True,
                    samesite="lax", secure=auth.is_https(request), path="/")


def _signed_in(request, aid):
    resp = JSONResponse({"ok": True})
    _cookie(resp, request, accounts.new_session(aid, request.headers.get("user-agent", "")))
    return resp


def _me(request):
    """The signed-in account (also while it still has to change its password), else 401."""
    a = accounts.session(auth.token_of(request))
    if not a:
        raise HTTPException(401, "sign in")
    return a


def _admin(request):
    a = _me(request)
    if not a["admin"] or a["must_change"]:
        raise HTTPException(403, "Only the admin can do this")
    return a


def _bad(e: ValueError):
    return HTTPException(400, str(e))


@app.get("/api/auth/status")
def auth_status(request: Request):
    ip = auth.client_ip(request)
    a = accounts.session(auth.token_of(request)) if auth.enabled() else None
    return {"enabled": auth.enabled(), "set_up": accounts.any(), "signed_in": bool(a),
            "name": a["name"] if a else None, "admin": bool(a and a["admin"]),
            "must_change": bool(a and a["must_change"]), "home": auth.is_home(ip), "https": auth.is_https(request)}


@app.post("/api/auth/setup")
def auth_setup(request: Request, body: dict = Body(...)):
    """The first account (the admin). Only on a new server, and only from the home network."""
    if not auth.enabled() or accounts.any():
        raise HTTPException(409, "This server is already set up")
    if not auth.is_home(auth.client_ip(request)):
        raise HTTPException(403, "Set up PulseMatrix from your home network")
    try:
        aid = accounts.create(str(body.get("name") or ""), str(body.get("password") or ""), admin=True)
    except ValueError as e:
        raise _bad(e)
    return _signed_in(request, aid)


@app.post("/api/auth/login")
def auth_login(request: Request, body: dict = Body(...)):
    ip = auth.client_ip(request) or "?"
    if not auth.is_home(ip) and not auth.is_https(request):
        raise HTTPException(403, "Sign in over https (see the README)")
    wait = auth.blocked(ip)
    if wait:
        raise HTTPException(429, f"Too many attempts. Try again in {max(1, wait // 60)} min.")
    a = accounts.check(str(body.get("name") or ""), str(body.get("password") or ""))
    if not a:
        auth.failed(ip)
        raise HTTPException(401, "Wrong name or password")
    auth.succeeded(ip)
    return _signed_in(request, a["id"])


@app.post("/api/auth/logout")
def auth_logout(request: Request):
    accounts.end_session(auth.token_of(request))
    resp = JSONResponse({"ok": True})
    resp.delete_cookie(auth.COOKIE, path="/")
    return resp


@app.post("/api/auth/logout-all")
def auth_logout_all(request: Request):
    accounts.end_all(_me(request)["id"])
    resp = JSONResponse({"ok": True})
    resp.delete_cookie(auth.COOKIE, path="/")
    return resp


@app.post("/api/auth/password")
def auth_change(request: Request, body: dict = Body(...)):
    """Change your own password (also the first time, after a temporary one)."""
    a = _me(request)
    ip = auth.client_ip(request) or "?"
    if auth.blocked(ip):
        raise HTTPException(429, "Too many attempts. Try again later.")
    if not accounts.check(a["name"], str(body.get("current") or "")):
        auth.failed(ip)
        raise HTTPException(401, "Current password is wrong")
    try:
        accounts.set_password(a["id"], str(body.get("new") or ""))
    except ValueError as e:
        raise _bad(e)
    accounts.end_all(a["id"])  # every other device signs in again
    return _signed_in(request, a["id"])


# ------------------------------------------------------------------ accounts (admin)
@app.get("/api/auth/accounts")
def list_accounts(request: Request):
    _admin(request)
    return accounts.list()


@app.post("/api/auth/accounts")
def add_account(request: Request, body: dict = Body(...)):
    """A new account with a temporary password; it has to choose its own at the first sign-in."""
    _admin(request)
    try:
        aid = accounts.create(str(body.get("name") or ""), str(body.get("password") or ""), must_change=True)
    except ValueError as e:
        raise _bad(e)
    return {"id": aid}


@app.post("/api/auth/accounts/{aid}/password")
def reset_account(aid: int, request: Request, body: dict = Body(...)):
    me = _admin(request)
    if aid == me["id"] or not accounts.get(aid):
        raise HTTPException(400, "Change your own password above")
    try:
        accounts.set_password(aid, str(body.get("password") or ""), must_change=True)
    except ValueError as e:
        raise _bad(e)
    accounts.end_all(aid)
    return {"ok": True}


@app.delete("/api/auth/accounts/{aid}")
def delete_account(aid: int, request: Request):
    me = _admin(request)
    if aid == me["id"] or not accounts.get(aid):
        raise HTTPException(400, "You cannot remove this account")
    try:
        accounts.delete(aid)
    except ValueError as e:
        raise _bad(e)
    return {"ok": True}


@app.get("/api/activities")
def activities(limit: int = 50, offset: int = 0, sport: str | None = None, kind: str | None = None):
    return store.list_activities(limit, offset, sport, kind)


@app.get("/api/activities/kinds")
def activity_kinds():
    return store.activity_kinds()


@app.get("/api/activities/{aid}")
def activity(aid: str):
    a = store.get_activity(aid)
    if not a:
        raise HTTPException(404)
    return a


@app.patch("/api/activities/{aid}")
def edit_activity(aid: str, body: dict = Body(...)):
    store.update_activity(aid, body.get("title"), body.get("notes"))
    return {"ok": True}


@app.delete("/api/activities/{aid}")
def remove_activity(aid: str):
    store.delete_activity(aid)
    return {"ok": True}


@app.get("/api/activities/{aid}/fit")
def download_fit(aid: str):
    if not re.fullmatch(r"[0-9a-f]{40}", aid):
        raise HTTPException(404)
    p = store.fit_dir / f"{aid}.fit"
    if not p.exists():
        raise HTTPException(404)
    return FileResponse(p, filename=f"{aid[:10]}.fit", media_type="application/octet-stream")


@app.get("/api/records")
def records(sport: str = "running"):
    return store.records(sport)


@app.get("/api/weekly")
def weekly(weeks: int = 12, sport: str | None = None):
    return store.weekly(weeks, sport)


@app.get("/api/health/days")
def health_days(days: int = 28, end: str | None = None):
    return {"range": store.health_range(), "days": store.health_days(min(days, 366), end)}


@app.get("/api/health/day/{day}")
def health_day(day: str):
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
        raise HTTPException(404)
    return store.health_day(day)


@app.post("/api/reparse")
async def reparse():
    return {"files": await asyncio.to_thread(store.reparse_all)}


@app.get("/api/settings")
def get_settings():
    saved = store.settings()
    if saved.get("hevy_api_key"):
        saved["hevy_api_key"] = "…" + saved["hevy_api_key"][-4:]  # never send the key back out
    if saved.pop("mm_token", None):
        saved["mm_connected"] = True
    saved.pop("mm_cursors", None)
    saved.pop("auth", None)  # the password hash never leaves the server
    for k in ("strava_app", "strava_tokens", "strava_seen"):  # Strava secret and tokens neither
        saved.pop(k, None)
    return {"saved": saved, "estimated_critical_power": store.critical_power()}


# ------------------------------------------------------------------ profile & training
PROFILE_KEYS = {"sex": str, "birth_year": int, "birth_month": int, "birth_day": int, "height": float,
                "weight": float, "max_hr": int, "rest_hr": int}


@app.get("/api/profile")
def get_profile():
    p = store.profile()
    saved = store.settings().get("profile") or {}
    # set up once: by the welcome screen, or (older installs) by a profile saved in Settings
    onboarded = bool(store.settings().get("onboarded") or (saved.get("birth_year") and saved.get("weight")))
    return {"profile": {k: p.get(k) for k in PROFILE_KEYS}, "saved": saved,
            "from_watch": p.get("auto") or {}, "onboarded": onboarded}


@app.put("/api/profile")
async def put_profile(body: dict = Body(...)):
    clean = {}
    for k, typ in PROFILE_KEYS.items():
        v = body.get(k)
        if v in (None, ""):
            continue
        try:
            clean[k] = typ(v)
        except (TypeError, ValueError):
            raise HTTPException(400, f"bad value for {k}")
    if clean.get("height") and clean["height"] > 3:  # entered in cm
        clean["height"] = clean["height"] / 100
    if body.get("onboard"):
        missing = [k for k in ("sex", "birth_year", "height", "weight") if not clean.get(k)]
        if missing:
            raise HTTPException(400, "please fill in: " + ", ".join(missing))
        store.set_setting("onboarded", True)
    store.set_setting("profile", clean)
    n = await asyncio.to_thread(store.recompute_metrics)
    return {**get_profile(), "recomputed": n}


@app.get("/api/calendar/{month}")
def calendar(month: str):
    if not re.fullmatch(r"\d{4}-\d{2}", month):
        raise HTTPException(404)
    return store.calendar(month)


@app.get("/api/today")
def get_today():
    return today.build(store)


@app.get("/api/available")
def available():
    """Which measurements this watch has ever sent (the app hides the rest)."""
    return today.available(store.db)


@app.get("/api/status")
def get_status():
    return today.status(store.db)


@app.get("/api/milestones")
def get_milestones():
    return milestones.build(store)


@app.get("/api/nutrition")
def nutrition(days: int = 30):
    days = max(7, min(days, 365))
    out = [d for d in store.health_days(days)]
    keep = ("day", "food", "calories", "weight", "body_fat", "steps")
    s = store.settings()
    has_food = bool(s.get("mm_token") or s.get("hc_last")
                    or store.db.execute("SELECT 1 FROM mm_diary UNION ALL SELECT 1 FROM mm_bio LIMIT 1").fetchone())
    return {"connected": has_food, "expired": bool(s.get("mm_token") and s.get("mm_expired")),
            "days": [{k: d.get(k) for k in keep if d.get(k) is not None} for d in out]}


@app.put("/api/macromatrix")
def mm_connect(body: dict = Body(...)):
    email, password = (body.get("email") or "").strip(), body.get("password") or ""
    if not email or not password:
        raise HTTPException(400, "Enter your MacroMatrix email and password")
    try:
        r = macromatrix.sign_in(email, password)
    except macromatrix.AuthError:
        raise HTTPException(400, "Wrong email or password")
    except Exception as e:
        raise HTTPException(502, f"Could not reach MacroMatrix: {e}")
    store.set_setting("mm_token", r["token"])
    store.set_setting("mm_email", r["email"])
    store.set_setting("mm_expired", False)
    store.set_setting("mm_cursors", {})
    res = macromatrix.sync(store)
    return {"email": r["email"], **res}


@app.post("/api/macromatrix/sync")
def mm_sync():
    try:
        return macromatrix.sync(store)
    except macromatrix.AuthError:
        store.set_setting("mm_expired", True)
        raise HTTPException(401, "Session expired: sign in again")


@app.delete("/api/macromatrix")
def mm_disconnect():
    tok = store.settings().get("mm_token")
    if tok:
        macromatrix.sign_out(tok)
    macromatrix.forget(store)
    store.set_setting("mm_expired", False)
    return {"ok": True}


@app.get("/api/training")
def get_training():
    return store.training()


# ------------------------------------------------------------------ strength (Hevy)
@app.get("/api/strength")
def strength():
    return hevy.strength_overview(store, TZ)


@app.get("/api/strength/workout/{wid}")
def strength_workout(wid: str):
    w = hevy.workout_detail(store, wid)
    if not w:
        raise HTTPException(404)
    return w


@app.get("/api/strength/exercise")
def strength_exercise(title: str):
    d = hevy.exercise_detail(store, title)
    if not d:
        raise HTTPException(404)
    return d


@app.put("/api/hevy")
async def hevy_connect(body: dict = Body(...)):
    key = (body.get("key") or "").strip()
    if not hevy.safe_key(key):
        raise HTTPException(400, "That does not look like a Hevy API key.")
    try:
        r = await asyncio.to_thread(hevy.sync, store, key, True)
    except Exception as e:
        raise HTTPException(400, f"Hevy refused the key or is unreachable ({e}). The API needs Hevy Pro.")
    store.set_setting("hevy_api_key", key)
    return r


@app.post("/api/hevy/sync")
async def hevy_sync():
    key = store.settings().get("hevy_api_key")
    if not key:
        raise HTTPException(400, "Hevy is not connected.")
    try:
        return await asyncio.to_thread(hevy.sync, store, key)
    except Exception as e:
        raise HTTPException(502, f"Hevy sync failed: {e}")


@app.delete("/api/hevy")
def hevy_disconnect(wipe: bool = False):
    store.set_setting("hevy_api_key", None)
    store.set_setting("hevy_since", None)
    if wipe:
        store.db.execute("DELETE FROM hevy_workout WHERE id NOT LIKE 'watch-%'")
        store.db.commit()
    return {"ok": True}


@app.put("/api/settings")
def put_settings(body: dict = Body(...)):
    for k in ("critical_power",):
        if k in body:
            store.set_setting(k, body[k] or None)
    return get_settings()


@app.get("/api/healthconnect")
def hc_status():
    last = store.settings().get("hc_last")
    return {"last": last}


@app.delete("/api/healthconnect")
def hc_forget():
    healthconnect.forget(store)
    return {"ok": True}


# ------------------------------------------------------------------ Strava
def _strava_redirect(request: Request) -> str:
    return f"{'https' if auth.is_https(request) else 'http'}://{request.headers.get('host')}/api/strava/callback"


@app.get("/api/strava")
def strava_status(request: Request):
    s = store.settings()
    t, a = s.get("strava_tokens") or {}, s.get("strava_app") or {}
    return {"connected": bool(t), "athlete": t.get("athlete"), "expired": bool(s.get("strava_expired")),
            "last": s.get("strava_last"), "client_id": a.get("client_id"),
            "callback_domain": (request.headers.get("host") or "").split(":")[0]}


@app.put("/api/strava")
def strava_start(request: Request, body: dict = Body(...)):
    try:
        url = strava.start(store, auth.current_user.get(), str(body.get("client_id") or ""),
                           str(body.get("client_secret") or ""), _strava_redirect(request))
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"url": url}


@app.get("/api/strava/callback")
def strava_callback(state: str = "", code: str = "", scope: str = "", error: str = ""):
    def page(title, text):
        return Response(f"""<!doctype html><meta name=viewport content="width=device-width,initial-scale=1">
<title>{title} · PulseMatrix</title><body style="font:16px system-ui;background:#070707;color:#eee;padding:32px;max-width:520px;margin:auto">
<h1 style="font-size:24px">{title}</h1><p style="color:#aaa">{text}</p><p><a href="/settings" style="color:#ff6b5b">Back to PulseMatrix</a></p>""",
                        media_type="text/html")
    try:
        aid = int(state.split(".", 1)[0])
    except ValueError:
        aid = 0
    if error or not aid or not accounts.get(aid):
        return page("Not connected", "Strava did not give PulseMatrix access. You can try again in Settings.")
    try:
        strava.finish(accounts.store(aid), state, code, scope)
    except Exception as e:
        log.warning("strava connect failed: %s", e)
        return page("Not connected", str(e) if isinstance(e, ValueError) else "Strava did not accept the sign-in. Check the Client ID and Secret, and try again.")
    return page("Strava is connected", "Your activities come in over the next minutes; a long history takes a few hours, because Strava limits how fast apps may read.")


@app.post("/api/strava/sync")
def strava_sync():
    try:
        return strava.sync(store)
    except strava.AuthError:
        store.set_setting("strava_expired", True)
        raise HTTPException(401, "Strava access ended: connect again")
    except RuntimeError as e:
        raise HTTPException(502, str(e))


@app.delete("/api/strava")
def strava_disconnect():
    strava.disconnect(store)
    return {"ok": True}


@app.post("/api/upload")
async def upload(files: list[UploadFile]):
    total = {"added": 0, "skipped": 0, "other": 0, "errors": []}
    for f in files:
        # spool to disk: a Garmin data export can be several GB
        tmp = store.data_dir / f".upload-{os.getpid()}-{id(f)}"
        with open(tmp, "wb") as out:
            while chunk := await f.read(1 << 20):
                out.write(chunk)
        try:
            head = tmp.open("rb").read(400)
            if healthconnect.wanted(f.filename or ""):
                h = await asyncio.to_thread(healthconnect.import_json, store, tmp.read_bytes(), TZ)
                r = {"added": h["workouts"], "skipped": 0, "other": 0, "errors": [], "healthconnect": h}
                total["healthconnect"] = h
            elif (f.filename or "").lower().endswith(".csv") or hevy.looks_like_hevy_csv(head):
                if not hevy.looks_like_hevy_csv(head):
                    r = {"added": 0, "skipped": 0, "other": 0, "errors": [f"{f.filename}: not a Hevy export"]}
                else:
                    h = await asyncio.to_thread(hevy.import_csv, store, tmp.read_bytes(), TZ)
                    r = {"added": 0, "skipped": 0, "other": 0, "errors": [], "strength": h["workouts"]}
                    total["strength"] = total.get("strength", 0) + h["workouts"]
            elif zipfile.is_zipfile(tmp):
                r = await asyncio.to_thread(store.import_path, tmp, "upload")
            else:
                r = await asyncio.to_thread(store.import_bytes, f.filename or "upload.fit", tmp.read_bytes(), "upload")
        finally:
            tmp.unlink(missing_ok=True)
        for k in ("added", "skipped", "other", "sleep", "days", "samples", "workouts", "sleep_nights"):
            if k in r or k in ("added", "skipped", "other"):
                total[k] = total.get(k, 0) + r.get(k, 0)
        total["errors"] += r["errors"]
    if _any_new(total):
        store.touch()
    return total


@app.post("/api/sync")
async def sync_all():
    """The sync button: look for new files and ask every connected service for news, all at once."""
    s = store.settings()
    jobs = {"files": store.scan_inbox}
    if s.get("hevy_api_key"):
        jobs["hevy"] = lambda: hevy.sync(store, s["hevy_api_key"])
    if s.get("mm_token") and not s.get("mm_expired"):
        jobs["macromatrix"] = lambda: macromatrix.sync(store)
    if s.get("strava_tokens") and not s.get("strava_expired"):
        jobs["strava"] = lambda: strava.sync(store)
    new, errors = False, []
    for name, job in jobs.items():
        try:
            r = await asyncio.to_thread(job)
            new = new or _any_new(r)
        except Exception as e:
            log.warning("sync %s failed: %s", name, e)
            errors.append(name)
    if new:
        store.touch()
    return {"new": new, "errors": errors}


@app.get("/api/export")
async def export_all():
    """All your data as one zip (see export.py)."""
    path = await asyncio.to_thread(export.build, store, TZ)
    name = f"pulsematrix-export-{dt.date.today().isoformat()}.zip"
    return FileResponse(path, filename=name, media_type="application/zip",
                        headers={"Cache-Control": "no-store"}, background=BackgroundTask(path.unlink, missing_ok=True))


@app.post("/api/scan")
async def scan():
    return await asyncio.to_thread(store.scan_inbox)


# ------------------------------------------------------------------ map tiles
_tile_re = re.compile(r"^\d{1,2}$")


@app.get("/tiles/{z}/{x}/{y}.png")
def tile(z: str, x: str, y: str):
    if not (_tile_re.match(z) and x.isdigit() and y.isdigit()) or int(z) > 19:
        raise HTTPException(404)
    cache = DATA / "tiles" / z / x / f"{y}.png"
    if not cache.exists():
        url = TILE_URL.format(z=z, x=x, y=y)
        try:
            req = urllib.request.Request(url, headers={"User-Agent": TILE_UA})
            with urllib.request.urlopen(req, timeout=10) as r:
                data = r.read()
        except Exception:
            raise HTTPException(502)
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_bytes(data)
    return FileResponse(cache, media_type="image/png",
                        headers={"Cache-Control": "public, max-age=2592000"})


# ------------------------------------------------------------------ frontend
class _Static(StaticFiles):
    """Our own files: always ask the server (a cheap 304 when unchanged), so phones never keep an old
    style.css next to a new app.js. Vendor files (fonts, libraries) never change and may be kept."""
    async def get_response(self, path, scope):
        r = await super().get_response(path, scope)
        r.headers["Cache-Control"] = "public, max-age=2592000" if path.startswith("vendor/") else "no-cache"
        return r


app.mount("/static", _Static(directory=STATIC), name="static")


@app.get("/manifest.webmanifest")
def manifest():
    return FileResponse(STATIC / "manifest.webmanifest", media_type="application/manifest+json")


@app.get("/sw.js")
def service_worker():
    return FileResponse(STATIC / "sw.js", media_type="text/javascript")


@app.get("/{path:path}")
def spa(path: str, request: Request):
    if path.startswith("api/"):
        return JSONResponse({"detail": "Not Found"}, status_code=404)
    return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-cache"})
