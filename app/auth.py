"""Accounts and sign-in for a PulseMatrix server.

- The first person to open a new server (from the home network) creates the first account; that
  account is the admin. The admin adds accounts for others in Settings, with a temporary password
  that has to be changed at the first sign-in. There is no open sign-up page.
- Every account has its own database and files (its own folder), so nobody sees anyone else's data.
  The first account uses the main data folder, others `users/<id>/` inside it.
- Passwords are stored as PBKDF2-SHA256 (salted). Signing in gives a session: a random token in a
  cookie (HttpOnly, one year, renewed while used). The server keeps only a SHA-256 of each token.
- From outside the home network, signing in only works over https: a password never travels in the clear.
- After 5 wrong passwords from one address, that address waits 15 minutes; after 20 wrong ones in an
  hour from anywhere, everyone waits 15 minutes.
- Until the first account exists, only the home network gets in (and is asked to create it).
- Scripts sign in with a token from `python -m app.new_token <account> <name>`;
  `python -m app.reset_password <account>` gives a forgotten password a temporary one.
- Not used for "Keep everything on this phone": that server only answers the app itself (PULSE_AUTH=off).
"""
from __future__ import annotations

import contextvars
import hashlib
import hmac
import ipaddress
import json
import os
import secrets
import shutil
import sqlite3
import threading
import time
from pathlib import Path

COOKIE = "pm_session"
SESSION_DAYS = 365
ITERATIONS = 310_000
NAME_OK = set("abcdefghijklmnopqrstuvwxyz0123456789._-")

_lock = threading.Lock()
_fails: dict[str, list[float]] = {}
_all_fails: list[float] = []
_CGNAT = ipaddress.ip_network("100.64.0.0/10")

# whose data this request may use; deliberately no default, so a request without an account fails
# loudly instead of quietly showing someone else's data
current_user: contextvars.ContextVar[int | None] = contextvars.ContextVar("pulse_user", default=None)


def enabled() -> bool:
    return os.environ.get("PULSE_AUTH", "on").lower() not in ("off", "0", "false", "no")


# ---------------------------------------------------------------- where a request comes from

def is_home(ip: str | None) -> bool:
    """This computer, the home network or a VPN (private address ranges)."""
    if not ip:
        return False
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return False
    return a.is_private or a.is_loopback or a.is_link_local or a in _CGNAT  # 100.64/10: Tailscale and other VPNs


def _peer(request) -> str | None:
    return request.client.host if request.client else None


def client_ip(request) -> str | None:
    """The real visitor. Behind a reverse proxy on the home network (Caddy, nginx) that is the last
    X-Forwarded-For entry, the one the proxy itself added; a visitor can only fake the ones before it.
    A visitor that reaches the server directly is never trusted for this header."""
    peer = _peer(request)
    xff = request.headers.get("x-forwarded-for")
    if xff and is_home(peer):
        return xff.split(",")[-1].strip()
    return peer


def is_https(request) -> bool:
    if request.url.scheme == "https":
        return True
    return is_home(_peer(request)) and request.headers.get("x-forwarded-proto", "").lower() == "https"


# ---------------------------------------------------------------- throttling

def blocked(ip: str) -> int:
    """Seconds this address still has to wait (0 = may try)."""
    now = time.time()
    with _lock:
        mine = [t for t in _fails.get(ip, []) if now - t < 900]
        _fails[ip] = mine
        _all_fails[:] = [t for t in _all_fails if now - t < 3600]
        wait = 0
        if len(mine) >= 5:
            wait = int(900 - (now - mine[-5]))
        if len(_all_fails) >= 20:
            wait = max(wait, int(900 - (now - _all_fails[-1])))
        return max(0, wait)


def failed(ip: str):
    with _lock:
        _fails.setdefault(ip, []).append(time.time())
        _all_fails.append(time.time())


def succeeded(ip: str):
    with _lock:
        _fails.pop(ip, None)


def _hash(password: str, salt: bytes, iters: int = ITERATIONS) -> str:
    return hashlib.pbkdf2_hmac("sha256", password.encode(), salt, iters).hex()


def _th(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def clean_name(name: str) -> str:
    n = (name or "").strip().lower()
    if not (1 <= len(n) <= 32) or not set(n) <= NAME_OK:
        raise ValueError("Use 1 to 32 letters, digits, dots, dashes or underscores")
    return n


# ---------------------------------------------------------------- accounts

class Accounts:
    """accounts.db in the main data folder: who may sign in, and which folder is theirs."""

    def __init__(self, data_dir: Path, store_cls):
        self.data_dir = Path(data_dir)
        self.store_cls = store_cls
        self._local = threading.local()
        self._stores: dict[int, object] = {}
        self._slock = threading.Lock()
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS account (id INTEGER PRIMARY KEY, name TEXT UNIQUE NOT NULL,
                salt TEXT, hash TEXT, iter INTEGER, admin INTEGER DEFAULT 0, must_change INTEGER DEFAULT 0,
                created REAL);
            CREATE TABLE IF NOT EXISTS session (token TEXT PRIMARY KEY, account INTEGER NOT NULL,
                created REAL, last_used REAL, agent TEXT);
        """)
        self._migrate_single_password()

    @property
    def db(self) -> sqlite3.Connection:
        c = getattr(self._local, "db", None)
        if c is None:
            self.data_dir.mkdir(parents=True, exist_ok=True)
            c = sqlite3.connect(self.data_dir / "accounts.db", timeout=30)
            c.row_factory = sqlite3.Row
            self._local.db = c
        return c

    def _migrate_single_password(self):
        """The earlier version had one password in the main database: it becomes account 1 ("me")."""
        if self.db.execute("SELECT 1 FROM account").fetchone():
            return
        main = self.data_dir / "pulse.db"
        if not main.exists():
            return
        m = sqlite3.connect(main)
        try:
            try:
                r = m.execute("SELECT v FROM setting WHERE k='auth'").fetchone()
            except sqlite3.OperationalError:
                return
            a = json.loads(r[0]) if r else None
            if not a:
                return
            self.db.execute("INSERT INTO account (id, name, salt, hash, iter, admin, created) VALUES (1,'me',?,?,?,1,?)",
                            (a["salt"], a["hash"], a.get("iter", ITERATIONS), time.time()))
            try:
                for t, c, lu, ag in m.execute("SELECT token, created, last_used, agent FROM session"):
                    self.db.execute("INSERT OR IGNORE INTO session VALUES (?,?,?,?,?)", (t, 1, c, lu, ag))
            except sqlite3.OperationalError:
                pass
            self.db.commit()
            m.execute("DELETE FROM setting WHERE k='auth'")
            m.execute("DROP TABLE IF EXISTS session")
            m.commit()
        finally:
            m.close()

    def _adopt_old_sessions(self, aid: int):
        """Tokens made by the earlier version before any password was set (app.new_token) keep working
        for the first account."""
        main = self.data_dir / "pulse.db"
        if not main.exists():
            return
        m = sqlite3.connect(main)
        try:
            rows = m.execute("SELECT token, created, last_used, agent FROM session").fetchall()
        except sqlite3.OperationalError:
            m.close()
            return
        for t, c, lu, ag in rows:
            self.db.execute("INSERT OR IGNORE INTO session VALUES (?,?,?,?,?)", (t, aid, c, lu, ag))
        self.db.commit()
        m.execute("DROP TABLE IF EXISTS session")
        m.commit()
        m.close()

    # -- data per account
    def folder(self, aid: int) -> Path:
        return self.data_dir if aid == 1 else self.data_dir / "users" / str(aid)

    def store(self, aid: int | None = None):
        aid = aid or current_user.get()
        if not aid:
            raise RuntimeError("no account for this request")
        s = self._stores.get(aid)
        if s is None:
            with self._slock:
                s = self._stores.get(aid) or self.store_cls(self.folder(aid))
                self._stores[aid] = s
        return s

    def all_stores(self):
        ids = [r[0] for r in self.db.execute("SELECT id FROM account ORDER BY id")] or [1]
        return [(i, self.store(i)) for i in ids]

    # -- accounts
    def any(self) -> bool:
        return self.db.execute("SELECT 1 FROM account").fetchone() is not None

    def get(self, aid: int):
        return self.db.execute("SELECT * FROM account WHERE id=?", (aid,)).fetchone()

    def by_name(self, name: str):
        return self.db.execute("SELECT * FROM account WHERE name=?", ((name or "").strip().lower(),)).fetchone()

    def create(self, name: str, password: str, admin=False, must_change=False) -> int:
        name = clean_name(name)
        if len(password) < 8:
            raise ValueError("Use at least 8 characters")
        if self.by_name(name):
            raise ValueError("That name is taken")
        salt = secrets.token_bytes(16)
        first = not self.any()
        cur = self.db.execute(
            "INSERT INTO account (id, name, salt, hash, iter, admin, must_change, created) VALUES (?,?,?,?,?,?,?,?)",
            (1 if first else None, name, salt.hex(), _hash(password, salt), ITERATIONS, int(admin or first),
             int(must_change), time.time()))
        self.db.commit()
        if first:
            self._adopt_old_sessions(cur.lastrowid)
        return cur.lastrowid

    def set_password(self, aid: int, password: str, must_change=False):
        if len(password) < 8:
            raise ValueError("Use at least 8 characters")
        salt = secrets.token_bytes(16)
        self.db.execute("UPDATE account SET salt=?, hash=?, iter=?, must_change=? WHERE id=?",
                        (salt.hex(), _hash(password, salt), ITERATIONS, int(must_change), aid))
        self.db.commit()

    def check(self, name: str, password: str):
        """The account, if name and password match (the same work is done for unknown names)."""
        a = self.by_name(name)
        salt = bytes.fromhex(a["salt"]) if a else b"\0" * 16
        got = _hash(password, salt, a["iter"] if a else ITERATIONS)
        return a if a and hmac.compare_digest(got, a["hash"]) else None

    def rename(self, aid: int, name: str):
        name = clean_name(name)
        other = self.by_name(name)
        if other and other["id"] != aid:
            raise ValueError("That name is taken")
        self.db.execute("UPDATE account SET name=? WHERE id=?", (name, aid))
        self.db.commit()

    def delete(self, aid: int):
        """Removes the account, its sessions and its folder (never account 1)."""
        if aid == 1:
            raise ValueError("The first account cannot be removed")
        self.db.execute("DELETE FROM session WHERE account=?", (aid,))
        self.db.execute("DELETE FROM account WHERE id=?", (aid,))
        self.db.commit()
        with self._slock:
            self._stores.pop(aid, None)
        shutil.rmtree(self.folder(aid), ignore_errors=True)

    def list(self):
        out = []
        for a in self.db.execute("SELECT id, name, admin, must_change, created FROM account ORDER BY id"):
            seen = self.db.execute("SELECT MAX(last_used) FROM session WHERE account=?", (a["id"],)).fetchone()[0]
            out.append({"id": a["id"], "name": a["name"], "admin": bool(a["admin"]),
                        "must_change": bool(a["must_change"]), "created": a["created"], "seen": seen})
        return out

    # -- sessions
    def new_session(self, aid: int, agent: str) -> str:
        token = secrets.token_urlsafe(32)
        now = time.time()
        self.db.execute("INSERT INTO session VALUES (?,?,?,?,?)", (_th(token), aid, now, now, (agent or "")[:200]))
        self.db.commit()
        return token

    def session(self, token: str | None):
        """The account of a valid session, or None."""
        if not token:
            return None
        db = self.db
        q = "SELECT s.last_used, a.* FROM session s JOIN account a ON a.id = s.account WHERE s.token=?"
        r = db.execute(q, (_th(token),)).fetchone()
        if not r and db.in_transaction:
            db.commit()  # an open transaction can hide a session made by another process (app.new_token)
            r = db.execute(q, (_th(token),)).fetchone()
        if not r:
            return None
        now = time.time()
        if now - r["last_used"] > SESSION_DAYS * 86400:
            self.end_session(token)
            return None
        if now - r["last_used"] > 3600:  # renew at most hourly
            db.execute("UPDATE session SET last_used=? WHERE token=?", (now, _th(token)))
            db.commit()
        return r

    def end_session(self, token: str | None):
        if token:
            self.db.execute("DELETE FROM session WHERE token=?", (_th(token),))
            self.db.commit()

    def end_all(self, aid: int):
        self.db.execute("DELETE FROM session WHERE account=?", (aid,))
        self.db.commit()


def token_of(request) -> str | None:
    t = request.cookies.get(COOKIE)
    if t:
        return t
    h = request.headers.get("authorization", "")
    return h[7:] if h.lower().startswith("bearer ") else None


def who(accounts: Accounts, request):
    """(account id or None, account row or None, reason) for this request."""
    if not enabled():
        return 1, None, ""
    if not accounts.any():
        return (1, None, "") if is_home(client_ip(request)) else (None, None, "not set up")
    a = accounts.session(token_of(request))
    if not a:
        return None, None, "sign in"
    if a["must_change"]:
        return None, a, "change password"
    return a["id"], a, ""
