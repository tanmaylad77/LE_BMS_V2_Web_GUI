"""Small local account/session store. No credentials belong in the checkout."""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
import hmac
import ipaddress
import json
import logging
import os
from pathlib import Path
import secrets
import sqlite3
import time
from urllib.parse import urlsplit

ROLES = {"viewer": 0, "operator": 1, "admin": 2, "superuser": 3}
COOKIE = "le_bms_session"
ITERATIONS = 600_000


def _reserved_windows_name(name):
    if hasattr(os.path, "isreserved"):  # Python 3.13+
        return os.path.isreserved(name)
    return Path(name).is_reserved()


@dataclass(frozen=True)
class Settings:
    data_dir: Path
    public_url: str = "http://127.0.0.1:8000"
    mode: str = "local"
    idle_seconds: int = 1800
    absolute_seconds: int = 28800
    command_seconds: float = 4.0

    def __post_init__(self):
        url = urlsplit(self.public_url)
        if self.mode not in {"local", "lan"} or url.username or url.password or url.path not in {"", "/"} or url.query or url.fragment:
            raise ValueError("Invalid access configuration.")
        if not url.hostname or (self.mode == "lan" and url.scheme != "https"):
            raise ValueError("LAN mode requires an explicit HTTPS public URL.")
        if self.mode == "local" and (url.scheme != "http" or url.hostname not in {"127.0.0.1", "localhost", "::1"}):
            raise ValueError("Local mode requires a loopback HTTP URL.")
        if not (60 <= self.idle_seconds <= self.absolute_seconds <= 86400) or not (0 < self.command_seconds <= 15):
            raise ValueError("Invalid timeout configuration.")
        requested = self.data_dir.expanduser()
        if os.name == "nt":
            # Keep the original components for reparse checks before any file is opened.
            bad_component = any(
                ":" in part or part.endswith((" ", ".")) or _reserved_windows_name(part)
                for part in requested.parts[1:]
            )
            if not requested.is_absolute() or requested.drive.startswith("\\") or ".." in requested.parts or bad_component:
                raise ValueError("Use an absolute local Windows state directory.")
        resolved = requested.resolve()
        path = requested if os.name == "nt" else resolved
        repo = Path(__file__).resolve().parents[1]
        if (resolved == Path.home().resolve() or resolved == Path(resolved.anchor) or resolved.is_relative_to(repo)
                or any("onedrive" in part.lower() or part.lower() == "cloudstorage" for part in resolved.parts)):
            raise ValueError("State must use a dedicated directory outside the repository and cloud storage.")
        object.__setattr__(self, "data_dir", path)

    @classmethod
    def from_env(cls):
        mode = os.environ.get("LE_BMS_MODE", "local")
        if mode == "lan" and not os.environ.get("LE_BMS_PUBLIC_URL"):
            raise ValueError("Set LE_BMS_PUBLIC_URL before enabling LAN mode.")
        directory = os.environ.get("LE_BMS_DATA_DIR")
        if directory is None:
            directory = (Path(os.environ["LOCALAPPDATA"]) / "le-bms-web" if os.name == "nt"
                         else Path.home() / ".local/state/le-bms-web")
        return cls(Path(directory),
                   os.environ.get("LE_BMS_PUBLIC_URL", "http://127.0.0.1:8000"), mode)

    @property
    def origin(self):
        return self.public_url.rstrip("/")

    def check_peer(self, scope, headers) -> bool:
        try:
            local = ipaddress.ip_address(scope.get("client", ("", 0))[0]).is_loopback
        except ValueError:
            local = False
        # Run uvicorn with --no-proxy-headers. Only the local TLS proxy may reach LAN mode.
        tls = self.mode == "local" or headers.get("x-forwarded-proto") == "https"
        return local and tls and headers.get("host", "").lower() == urlsplit(self.origin).netloc.lower()


def password_hash(password: str, *, allow_short_local=False) -> str:
    minimum = 8 if allow_short_local else 12
    if not minimum <= len(password) <= 128:
        raise ValueError(f"Use a password of {minimum}–128 characters.")
    kind = "local_pbkdf2_sha256" if len(password) < 12 else "pbkdf2_sha256"
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, ITERATIONS)
    return f"{kind}${ITERATIONS}${salt.hex()}${digest.hex()}"


def password_matches(password: str, encoded: str, *, local=False) -> bool:
    try:
        kind, iterations, salt, expected = encoded.split("$")
        if kind not in {"pbkdf2_sha256", "local_pbkdf2_sha256"} or int(iterations) != ITERATIONS:
            return False
        digest = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), ITERATIONS)
        return hmac.compare_digest(digest.hex(), expected) and (local or kind == "pbkdf2_sha256")
    except (ValueError, TypeError):
        return False


class AuthStore:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.path = settings.data_dir / "access.sqlite3"

    def initialize(self):
        directory = self.settings.data_dir
        if os.name == "nt":
            from .windows_state import prepare
            prepare(directory, self.path)
        else:
            directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            if directory.stat().st_uid != os.getuid():
                raise ValueError("State directory must be owned by this service user.")
            directory.chmod(0o700)
            if self.path.is_symlink():
                raise ValueError("Database cannot be a symlink.")
            descriptor = os.open(self.path, os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
            if os.fstat(descriptor).st_uid != os.getuid():
                os.close(descriptor)
                raise ValueError("Database must be owned by this service user.")
            os.close(descriptor)
            self.path.chmod(0o600)
        with self.db() as db:
            db.executescript("""
            CREATE TABLE IF NOT EXISTS users(name TEXT PRIMARY KEY, password TEXT NOT NULL, role TEXT NOT NULL, enabled INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS sessions(token TEXT PRIMARY KEY, name TEXT, csrf TEXT NOT NULL, created REAL NOT NULL, seen REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS attempts(at REAL NOT NULL, peer TEXT NOT NULL, name TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS audit(id INTEGER PRIMARY KEY, at REAL NOT NULL, actor TEXT NOT NULL, event TEXT NOT NULL, detail TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS readers(name TEXT PRIMARY KEY, token TEXT UNIQUE NOT NULL, created REAL NOT NULL, enabled INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS metadata(key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS serial_events(id INTEGER PRIMARY KEY, at REAL NOT NULL, event TEXT NOT NULL, detail TEXT NOT NULL);
            """)

    @contextmanager
    def db(self, timeout=3):
        db = sqlite3.connect(self.path, timeout=timeout)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def audit(self, actor, event, detail=None):
        with self.db() as db:
            db.execute("INSERT INTO audit(at,actor,event,detail) VALUES(?,?,?,?)", (time.time(), actor or "anonymous", event, json.dumps(detail or {}, separators=(",", ":"))))
            db.execute("DELETE FROM audit WHERE id <= (SELECT COALESCE(MAX(id),0)-10000 FROM audit)")

    def serial_event(self, event, detail):
        # Connection diagnostics must never delay serial recovery on a DB lock.
        try:
            with self.db(timeout=.05) as db:
                db.execute("INSERT INTO serial_events(at,event,detail) VALUES(?,?,?)",
                           (time.time(), event, json.dumps(detail)))
                db.execute("DELETE FROM serial_events WHERE id <= (SELECT MAX(id)-2048 FROM serial_events)")
        except sqlite3.Error:
            logging.getLogger(__name__).warning("Could not retain serial diagnostic", exc_info=True)

    def serial_events(self):
        with self.db() as db:
            return [dict(row) for row in db.execute("SELECT at,event,detail FROM serial_events ORDER BY id")]

    def metadata(self, key, value=None):
        with self.db() as db:
            if value is not None:
                db.execute("INSERT OR REPLACE INTO metadata VALUES(?,?)", (key, value))
            row = db.execute("SELECT value FROM metadata WHERE key=?", (key,)).fetchone()
            return row[0] if row else None

    def manage_user(self, name, *, role=None, password=None, enabled=None, recover=False, allow_short_local=False):
        if not name or len(name) > 64 or not all(c.isascii() and (c.isalnum() or c in "-_.") for c in name):
            raise ValueError("Username must contain 1–64 ASCII letters, digits, dash, dot or underscore.")
        if role is not None and role not in ROLES:
            raise ValueError("Unknown role.")
        if allow_short_local and self.settings.mode != "local":
            raise ValueError("Short passwords require loopback mode.")
        encoded = password_hash(password, allow_short_local=allow_short_local) if password is not None else None
        with self.db() as db:
            old = db.execute("SELECT * FROM users WHERE name=?", (name,)).fetchone()
            if not old and (encoded is None or role is None):
                raise ValueError("New users require a role and password.")
            effective_enabled = bool(enabled) if enabled is not None else (bool(old['enabled']) if old else True)
            db.execute("INSERT OR REPLACE INTO users VALUES(?,?,?,?)", (name, encoded or old["password"], role or old["role"], int(effective_enabled)))
            db.execute("DELETE FROM sessions" if recover else "DELETE FROM sessions WHERE name=?", () if recover else (name,))
        self.audit("local-owner", "account-change", {"name": name, "role": role, "enabled": enabled, "recovery": recover})

    def users(self):
        with self.db() as db:
            return [dict(row) for row in db.execute("SELECT name,role,enabled FROM users ORDER BY name")]

    def create_reader(self, name):
        if not name or len(name) > 64 or not all(char.isascii() and (char.isalnum() or char in "-_.") for char in name):
            raise ValueError("Use a reader name containing letters, digits, dash, dot or underscore.")
        token = "le_read_" + secrets.token_urlsafe(32)
        digest = hashlib.sha256(token.encode()).hexdigest()
        with self.db() as db:
            if db.execute("SELECT 1 FROM readers WHERE name=? AND enabled=1", (name,)).fetchone():
                raise ValueError("Reader exists; revoke it before issuing a replacement.")
            db.execute("INSERT OR REPLACE INTO readers VALUES(?,?,?,1)", (name, digest, time.time()))
        self.audit("local-owner", "reader-created", {"name":name})
        return token

    def reader(self, token):
        if not token or not token.startswith("le_read_") or len(token) > 128:
            return None
        with self.db() as db:
            row = db.execute("SELECT name FROM readers WHERE token=? AND enabled=1", (hashlib.sha256(token.encode()).hexdigest(),)).fetchone()
        return {"name":row["name"], "role":"viewer", "machine":True} if row else None

    def revoke_reader(self, name):
        with self.db() as db:
            db.execute("UPDATE readers SET enabled=0 WHERE name=?", (name,))
        self.audit("local-owner", "reader-revoked", {"name":name})

    def readers(self):
        with self.db() as db:
            return [dict(row) for row in db.execute("SELECT name,created,enabled FROM readers ORDER BY name")]

    def new_session(self, name=None):
        token, csrf, now = secrets.token_urlsafe(32), secrets.token_urlsafe(32), time.time()
        with self.db() as db:
            db.execute("DELETE FROM sessions WHERE created<? OR seen<?", (now-self.settings.absolute_seconds, now-self.settings.idle_seconds))
            if db.execute("SELECT COUNT(*) FROM sessions").fetchone()[0] >= 1000:
                raise ValueError("Session capacity reached.")
            db.execute("INSERT INTO sessions VALUES(?,?,?,?,?)", (hashlib.sha256(token.encode()).hexdigest(), name, csrf, now, now))
        return token

    def session(self, token, *, touch=False):
        if not token or len(token) > 128:
            return None
        hashed, now = hashlib.sha256(token.encode()).hexdigest(), time.time()
        with self.db() as db:
            row = db.execute("SELECT s.*,u.role,u.enabled,substr(u.password,1,6)='local_' AS local_only FROM sessions s LEFT JOIN users u ON s.name=u.name WHERE token=?", (hashed,)).fetchone()
            if not row:
                return None
            if (row["local_only"] and self.settings.mode != "local") or now-row["created"] > self.settings.absolute_seconds or now-row["seen"] > self.settings.idle_seconds or (row["name"] and not row["enabled"]):
                db.execute("DELETE FROM sessions WHERE token=?", (hashed,))
                return None
            if touch:
                db.execute("UPDATE sessions SET seen=? WHERE token=?", (now, hashed))
            return dict(row)

    def revoke(self, token):
        with self.db() as db:
            db.execute("DELETE FROM sessions WHERE token=?", (hashlib.sha256(token.encode()).hexdigest(),))

    def login(self, name, password, peer):
        now = time.time()
        with self.db() as db:
            db.execute("DELETE FROM attempts WHERE at<?", (now-300,))
            count = db.execute("SELECT COUNT(*) FROM attempts WHERE peer=? OR name=?", (peer, name)).fetchone()[0]
            total = db.execute("SELECT COUNT(*) FROM attempts").fetchone()[0]
            if count >= 5 or total >= 100:
                return "throttled"
            db.execute("INSERT INTO attempts VALUES(?,?,?)", (now, peer, name))
            user = db.execute("SELECT * FROM users WHERE name=?", (name,)).fetchone()
        dummy = f"pbkdf2_sha256${ITERATIONS}${'00'*16}${'00'*32}"
        valid = password_matches(password, user["password"] if user else dummy, local=self.settings.mode == "local")
        if not valid or not user or not user["enabled"]:
            self.audit(name, "login-denied")
            return "denied"
        with self.db() as db:
            db.execute("DELETE FROM attempts WHERE name=? AND peer=?", (name, peer))
        self.audit(name, "login")
        return "ok"
