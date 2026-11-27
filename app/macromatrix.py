"""MacroMatrix (your nutrition app): read your food diary totals and body measurements.

You sign in once in Settings. Pulse keeps only the session token (valid 90 days, renewed while used),
never your password, and only ever reads: the same sync endpoints the app itself uses, nothing is written.
"""
from __future__ import annotations

import json
import logging
import urllib.error
import urllib.request

log = logging.getLogger("pulse.macromatrix")

API = "https://api.macromatrix.eu"
UA = "PulseMatrix/1.0"
TABLES = {"diary": "mm_diary", "biometrics": "mm_bio"}


class AuthError(Exception):
    pass


def _req(method, path, token=None, body=None):
    headers = {"accept": "application/json", "content-type": "application/json", "User-Agent": UA}
    if token:
        headers["authorization"] = f"Bearer {token}"
    req = urllib.request.Request(API + path, method=method, headers=headers,
                                 data=json.dumps(body).encode() if body is not None else None)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read() or b"null"), r.headers
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            raise AuthError("MacroMatrix did not accept the sign-in") from None
        detail = e.read()[:200].decode(errors="replace")
        raise RuntimeError(f"MacroMatrix answered {e.code}: {detail}") from None


def sign_in(email: str, password: str) -> dict:
    data, headers = _req("POST", "/auth/sign-in/email", body={"email": email, "password": password})
    token = headers.get("set-auth-token") or (data or {}).get("token")
    if not token:
        raise AuthError("MacroMatrix did not return a session")
    return {"token": token, "email": ((data or {}).get("user") or {}).get("email") or email}


def sign_out(token: str):
    try:
        _req("POST", "/auth/sign-out", token=token, body={})
    except Exception:
        pass


def _diary_row(r):
    try:
        per100 = json.loads(r.get("nutrients") or "{}")
    except ValueError:
        per100 = {}
    f = (r.get("grams") or 0) / 100
    g = lambda k: (per100.get(k) or 0) * f
    return (r["id"], r["day"], g("energy"), g("protein"), g("carbs"), g("fat"), int(r.get("deleted") or 0))


def sync(store) -> dict:
    s = store.settings()
    token = s.get("mm_token")
    if not token:
        return {"diary": 0, "biometrics": 0}
    cursors = s.get("mm_cursors") or {}
    out = {}
    db = store.db
    for table, local in TABLES.items():
        n = 0
        while True:
            rows, _ = _req("GET", f"/v1/sync/pull?table={table}&since={int(cursors.get(table, 0))}&limit=1000", token=token)
            if not rows:
                break
            if table == "diary":
                db.executemany("INSERT OR REPLACE INTO mm_diary VALUES (?,?,?,?,?,?,?)", [_diary_row(r) for r in rows])
            else:
                db.executemany("INSERT OR REPLACE INTO mm_bio VALUES (?,?,?,?,?)",
                               [(r["id"], r["day"], r["type"], r["value"], int(r.get("deleted") or 0)) for r in rows])
            cursors[table] = max(int(r.get("server_seq") or 0) for r in rows)
            n += len(rows)
            db.commit()
            if len(rows) < 1000:
                break
        out[table] = n
    store.set_setting("mm_cursors", cursors)
    return out


def forget(store):
    db = store.db
    db.execute("DELETE FROM mm_diary")
    db.execute("DELETE FROM mm_bio")
    db.execute("DELETE FROM setting WHERE k IN ('mm_token', 'mm_email', 'mm_cursors')")
    db.commit()
