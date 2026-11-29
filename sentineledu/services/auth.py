"""Accounts, passwords and sessions (Phase 10 R2, DECISIONS D-30).

- Passwords: `hashlib.scrypt` (standard library), 16-byte random salt per user, parameters stored with
  the hash so they can be raised later; compared with `hmac.compare_digest`.
- Login: one generic error for unknown e-mail and wrong password (no account enumeration), with a
  dummy hash check for unknown e-mails so both take about the same time. After `max_failures`
  consecutive failures the account is locked for `lock_minutes`.
- Sessions: `secrets.token_urlsafe(32)`; only its SHA-256 is stored, with an expiry. Logout revokes it;
  deactivating a user or changing their password revokes all their sessions.
- Teachers are created by an admin (CLI `create-teacher`); students register themselves with a class
  join code (see services/courses.py).
"""
import base64
import hashlib
import hmac
import re
import secrets
import uuid
from datetime import datetime, timedelta, timezone
from typing import Callable, Literal

from pydantic import BaseModel

from sentineledu.services.storage import Storage

Role = Literal["teacher", "student"]
TEACHER: Role = "teacher"
STUDENT: Role = "student"

SCRYPT_N, SCRYPT_R, SCRYPT_P, DKLEN = 2 ** 14, 8, 1, 32
MIN_PASSWORD, MAX_PASSWORD = 8, 256
NAME_RE = re.compile(r"^[^\W_]+(?:(?:\. |[ .'\-])[^\W_]+)*\.?$")  # letters/digits (any script), single spaces . ' -
EMAIL_RE = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,255}\.[^@\s]{2,63}$")
GENERIC_LOGIN_ERROR = "Incorrect e-mail or password."


class AuthError(ValueError):
    """Shown to the user as is; never reveals whether an account exists."""


class AccountLocked(AuthError):
    pass


class User(BaseModel):
    user_id: str
    email: str
    display_name: str
    role: Role
    is_active: bool = True
    created_at: datetime

    @property
    def is_teacher(self) -> bool:
        return self.role == TEACHER

    @property
    def is_student(self) -> bool:
        return self.role == STUDENT


# --- password hashing --------------------------------------------------------------------------

def _b64(b: bytes) -> str:
    return base64.b64encode(b).decode()


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=SCRYPT_N, r=SCRYPT_R, p=SCRYPT_P, dklen=DKLEN)
    return f"scrypt${SCRYPT_N}${SCRYPT_R}${SCRYPT_P}${_b64(salt)}${_b64(digest)}"


def verify_password(password: str, stored: str) -> bool:
    try:
        scheme, n, r, p, salt, digest = stored.split("$")
        if scheme != "scrypt":
            return False
        expected = base64.b64decode(digest)
        actual = hashlib.scrypt(password.encode(), salt=base64.b64decode(salt), n=int(n), r=int(r), p=int(p),
                                dklen=len(expected))
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(actual, expected)


_DUMMY_HASH = hash_password(secrets.token_urlsafe(16))  # used to equalise timing for unknown e-mails


def check_password_policy(password: str) -> None:
    if len(password) < MIN_PASSWORD:
        raise AuthError(f"The password must be at least {MIN_PASSWORD} characters.")
    if len(password) > MAX_PASSWORD:
        raise AuthError(f"The password must be at most {MAX_PASSWORD} characters.")
    if password.strip() != password or not password.strip():
        raise AuthError("The password must not start or end with spaces.")


def normalise_email(email: str) -> str:
    email = (email or "").strip().lower()
    if not EMAIL_RE.fullmatch(email):
        raise AuthError("Enter a valid e-mail address.")
    return email


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _now() -> datetime:
    return datetime.now(timezone.utc)


# --- service -----------------------------------------------------------------------------------

class AuthService:
    def __init__(self, storage: Storage, *, max_failures: int = 5, lock_minutes: int = 15, session_hours: int = 12,
                 clock: Callable[[], datetime] = _now):
        self.storage = storage
        self.max_failures = max_failures
        self.lock = timedelta(minutes=lock_minutes)
        self.session_ttl = timedelta(hours=session_hours)
        self.clock = clock

    # events ---------------------------------------------------------------------------------------

    def _event(self, c, email: str, event: str, user_id: str | None = None, detail: str | None = None) -> None:
        c.execute("INSERT INTO account_events (user_id, email, event, detail, created_at) VALUES (?, ?, ?, ?, ?)",
                  (user_id, email, event, detail, self.clock().isoformat()))

    def events(self, user_id: str) -> list[dict]:
        with self.storage._conn() as c:
            return [dict(r) for r in c.execute("SELECT * FROM account_events WHERE user_id = ? ORDER BY id",
                                               (user_id,)).fetchall()]

    # users ----------------------------------------------------------------------------------------

    @staticmethod
    def _user(row) -> User:
        return User(user_id=row["user_id"], email=row["email"], display_name=row["display_name"], role=row["role"],
                    is_active=bool(row["is_active"]), created_at=row["created_at"])

    def create_user(self, email: str, password: str, display_name: str, role: Role) -> User:
        email = normalise_email(email)
        check_password_policy(password)
        display_name = " ".join((display_name or "").split())
        if not 1 <= len(display_name) <= 80:
            raise AuthError("Enter a name of 1 to 80 characters.")
        if not NAME_RE.fullmatch(display_name):  # no markup in names: they are shown on other people's pages
            raise AuthError("Use only letters, numbers, spaces, apostrophes, hyphens and dots in your name.")
        if role not in (TEACHER, STUDENT):
            raise AuthError("Unknown role.")
        user = User(user_id=uuid.uuid4().hex[:12], email=email, display_name=display_name, role=role,
                    created_at=self.clock())
        with self.storage._conn() as c:
            if c.execute("SELECT 1 FROM users WHERE email = ?", (email,)).fetchone():
                raise AuthError("An account with this e-mail already exists.")
            c.execute("INSERT INTO users (user_id, email, display_name, role, password_hash, created_at) "
                      "VALUES (?, ?, ?, ?, ?, ?)",
                      (user.user_id, email, display_name, role, hash_password(password), user.created_at.isoformat()))
            self._event(c, email, "registered", user.user_id, role)
        return user

    def get_user(self, user_id: str) -> User | None:
        with self.storage._conn() as c:
            row = c.execute("SELECT * FROM users WHERE user_id = ?", (user_id,)).fetchone()
        return self._user(row) if row else None

    def find_by_email(self, email: str) -> User | None:
        with self.storage._conn() as c:
            row = c.execute("SELECT * FROM users WHERE email = ?", ((email or "").strip().lower(),)).fetchone()
        return self._user(row) if row else None

    def list_users(self, role: Role | None = None) -> list[User]:
        with self.storage._conn() as c:
            rows = (c.execute("SELECT * FROM users WHERE role = ? ORDER BY display_name", (role,)) if role
                    else c.execute("SELECT * FROM users ORDER BY display_name")).fetchall()
        return [self._user(r) for r in rows]

    def set_active(self, user_id: str, active: bool) -> None:
        with self.storage._conn() as c:
            c.execute("UPDATE users SET is_active = ? WHERE user_id = ?", (int(active), user_id))
            if not active:
                c.execute("UPDATE auth_sessions SET revoked_at = ? WHERE user_id = ? AND revoked_at IS NULL",
                          (self.clock().isoformat(), user_id))

    def set_password(self, user_id: str, new_password: str) -> None:
        """Admin reset (CLI) or the final step of change_password. Revokes every session of the user."""
        check_password_policy(new_password)
        with self.storage._conn() as c:
            row = c.execute("SELECT email FROM users WHERE user_id = ?", (user_id,)).fetchone()
            if row is None:
                raise AuthError("No such user.")
            c.execute("UPDATE users SET password_hash = ?, failed_logins = 0, locked_until = NULL WHERE user_id = ?",
                      (hash_password(new_password), user_id))
            c.execute("UPDATE auth_sessions SET revoked_at = ? WHERE user_id = ? AND revoked_at IS NULL",
                      (self.clock().isoformat(), user_id))
            self._event(c, row["email"], "password_changed", user_id)

    def change_password(self, user: User, old_password: str, new_password: str) -> None:
        self.authenticate(user.email, old_password)
        self.set_password(user.user_id, new_password)

    # login ----------------------------------------------------------------------------------------

    def authenticate(self, email: str, password: str) -> User:
        email = (email or "").strip().lower()
        now = self.clock()
        error: AuthError | None = None
        with self.storage._conn() as c:  # the outcome is committed before any error is raised
            row = c.execute("SELECT * FROM users WHERE email = ?", (email,)).fetchone()
            if row is None:
                verify_password(password or "", _DUMMY_HASH)
                self._event(c, email or "(blank)", "login_failed", None, "unknown e-mail")
                error = AuthError(GENERIC_LOGIN_ERROR)
            elif row["locked_until"] and datetime.fromisoformat(row["locked_until"]) > now:
                self._event(c, email, "login_refused", row["user_id"], "locked")
                error = AccountLocked("Too many failed attempts. Try again later.")
            elif not verify_password(password or "", row["password_hash"]):
                failures = row["failed_logins"] + 1
                if failures >= self.max_failures:
                    c.execute("UPDATE users SET failed_logins = 0, locked_until = ? WHERE user_id = ?",
                              ((now + self.lock).isoformat(), row["user_id"]))
                    self._event(c, email, "locked", row["user_id"], f"{failures} failures")
                else:
                    c.execute("UPDATE users SET failed_logins = ? WHERE user_id = ?", (failures, row["user_id"]))
                    self._event(c, email, "login_failed", row["user_id"], "wrong password")
                error = AuthError(GENERIC_LOGIN_ERROR)
            elif not row["is_active"]:
                self._event(c, email, "login_refused", row["user_id"], "inactive")
                error = AuthError("This account is disabled. Contact your teacher.")
            else:
                c.execute("UPDATE users SET failed_logins = 0, locked_until = NULL WHERE user_id = ?", (row["user_id"],))
                self._event(c, email, "login_ok", row["user_id"])
        if error is not None:
            raise error
        return self._user(row)

    # sessions -------------------------------------------------------------------------------------

    def start_session(self, user: User) -> str:
        token = secrets.token_urlsafe(32)
        now = self.clock()
        with self.storage._conn() as c:
            c.execute("INSERT INTO auth_sessions (token_hash, user_id, created_at, expires_at) VALUES (?, ?, ?, ?)",
                      (_token_hash(token), user.user_id, now.isoformat(), (now + self.session_ttl).isoformat()))
        return token

    def login(self, email: str, password: str) -> tuple[User, str]:
        user = self.authenticate(email, password)
        return user, self.start_session(user)

    def user_for_token(self, token: str | None) -> User | None:
        """The active user behind a live session token, else None. Checked on every page run."""
        if not token:
            return None
        with self.storage._conn() as c:
            row = c.execute(
                "SELECT u.*, s.expires_at, s.revoked_at FROM auth_sessions s JOIN users u ON u.user_id = s.user_id "
                "WHERE s.token_hash = ?", (_token_hash(token),)).fetchone()
        if row is None or row["revoked_at"] or not row["is_active"]:
            return None
        if datetime.fromisoformat(row["expires_at"]) <= self.clock():
            return None
        return self._user(row)

    def logout(self, token: str | None) -> None:
        if not token:
            return
        with self.storage._conn() as c:
            row = c.execute("SELECT s.user_id, u.email FROM auth_sessions s JOIN users u ON u.user_id = s.user_id "
                            "WHERE s.token_hash = ?", (_token_hash(token),)).fetchone()
            c.execute("UPDATE auth_sessions SET revoked_at = ? WHERE token_hash = ? AND revoked_at IS NULL",
                      (self.clock().isoformat(), _token_hash(token)))
            if row:
                self._event(c, row["email"], "logout", row["user_id"])
