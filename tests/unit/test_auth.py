"""R2: passwords, login, lockout, sessions (SENTINELEDU_TASKS.md Phase 10, DECISIONS D-30)."""
import io
import json
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from sentineledu.services.auth import (
    GENERIC_LOGIN_ERROR,
    AccountLocked,
    AuthError,
    AuthService,
    hash_password,
    verify_password,
)
from sentineledu.services.storage import Storage


class Clock:
    def __init__(self):
        self.now = datetime(2026, 11, 21, 9, 0, tzinfo=timezone.utc)

    def __call__(self):
        return self.now

    def advance(self, **kw):
        self.now += timedelta(**kw)


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def auth(tmp_path, clock):
    return AuthService(Storage(storage_dir=tmp_path / "s"), max_failures=3, lock_minutes=15, session_hours=12, clock=clock)


@pytest.fixture
def teacher(auth):
    return auth.create_user("Rao@School.org", "correct horse 1", "Ms Rao", "teacher")


# --- hashing ---------------------------------------------------------------------------------

def test_hash_is_salted_scrypt_and_verifies():
    h1, h2 = hash_password("s3cret-pass"), hash_password("s3cret-pass")
    assert h1 != h2 and h1.startswith("scrypt$16384$8$1$")
    assert verify_password("s3cret-pass", h1) and not verify_password("s3cret-pasS", h1)
    assert not verify_password("x", "garbage") and not verify_password("x", "bcrypt$1$2$3$4$5")


def test_password_is_never_stored_in_clear(auth, teacher):
    with sqlite3.connect(auth.storage.db_path) as c:
        dump = "\n".join(c.iterdump())
    assert "correct horse 1" not in dump


# --- users -----------------------------------------------------------------------------------

def test_create_user_normalises_and_validates(auth, teacher):
    assert teacher.email == "rao@school.org" and teacher.is_teacher
    with pytest.raises(AuthError, match="already exists"):
        auth.create_user("rao@SCHOOL.org", "another pass", "X", "student")
    with pytest.raises(AuthError, match="valid e-mail"):
        auth.create_user("not-an-email", "long enough", "X", "student")
    with pytest.raises(AuthError, match="at least 8"):
        auth.create_user("s@school.org", "short", "X", "student")
    with pytest.raises(AuthError, match="name"):
        auth.create_user("s@school.org", "long enough", "  ", "student")
    with pytest.raises(AuthError, match="role"):
        auth.create_user("s@school.org", "long enough", "X", "admin")


# --- login -----------------------------------------------------------------------------------

def test_login_ok_and_generic_errors(auth, teacher):
    user, token = auth.login(" RAO@school.org ", "correct horse 1")
    assert user.user_id == teacher.user_id and len(token) >= 40
    with pytest.raises(AuthError) as wrong:
        auth.login("rao@school.org", "wrong password")
    with pytest.raises(AuthError) as unknown:
        auth.login("nobody@school.org", "whatever pw")
    assert str(wrong.value) == str(unknown.value) == GENERIC_LOGIN_ERROR  # no account enumeration


def test_lockout_after_repeated_failures_then_unlock(auth, teacher, clock):
    for _ in range(3):
        with pytest.raises(AuthError):
            auth.login("rao@school.org", "wrong password")
    with pytest.raises(AccountLocked):
        auth.login("rao@school.org", "correct horse 1")  # even the right password is refused while locked
    clock.advance(minutes=16)
    user, _ = auth.login("rao@school.org", "correct horse 1")
    assert user.user_id == teacher.user_id
    events = [e["event"] for e in auth.events(teacher.user_id)]
    assert events == ["registered", "login_failed", "login_failed", "locked", "login_refused", "login_ok"]


def test_success_resets_the_failure_count(auth, teacher):
    for _ in range(2):
        with pytest.raises(AuthError):
            auth.login("rao@school.org", "wrong password")
    auth.login("rao@school.org", "correct horse 1")
    for _ in range(2):
        with pytest.raises(AuthError):
            auth.login("rao@school.org", "wrong password")
    auth.login("rao@school.org", "correct horse 1")  # not locked: the count restarted


def test_disabled_account_cannot_log_in_and_loses_sessions(auth, teacher):
    _, token = auth.login("rao@school.org", "correct horse 1")
    auth.set_active(teacher.user_id, False)
    assert auth.user_for_token(token) is None
    with pytest.raises(AuthError, match="disabled"):
        auth.login("rao@school.org", "correct horse 1")


# --- sessions --------------------------------------------------------------------------------

def test_session_token_is_hashed_expires_and_can_be_revoked(auth, teacher, clock):
    _, token = auth.login("rao@school.org", "correct horse 1")
    assert auth.user_for_token(token).user_id == teacher.user_id
    with sqlite3.connect(auth.storage.db_path) as c:
        stored = [r[0] for r in c.execute("SELECT token_hash FROM auth_sessions")]
    assert token not in stored and len(stored[0]) == 64
    clock.advance(hours=11, minutes=59)
    assert auth.user_for_token(token) is not None
    clock.advance(minutes=2)
    assert auth.user_for_token(token) is None  # expired
    _, token2 = auth.login("rao@school.org", "correct horse 1")
    auth.logout(token2)
    assert auth.user_for_token(token2) is None
    assert auth.user_for_token(None) is None and auth.user_for_token("made-up") is None


def test_password_change_revokes_all_sessions(auth, teacher):
    _, t1 = auth.login("rao@school.org", "correct horse 1")
    _, t2 = auth.login("rao@school.org", "correct horse 1")
    with pytest.raises(AuthError):
        auth.change_password(teacher, "wrong old pw", "new password 2")
    auth.change_password(teacher, "correct horse 1", "new password 2")
    assert auth.user_for_token(t1) is None and auth.user_for_token(t2) is None
    auth.login("rao@school.org", "new password 2")
    with pytest.raises(AuthError):
        auth.login("rao@school.org", "correct horse 1")


# --- CLI -------------------------------------------------------------------------------------

def test_cli_create_teacher_and_reset_password(tmp_path, monkeypatch, capsys):
    from sentineledu.cli import main
    monkeypatch.setenv("STORAGE_DIR", str(tmp_path / "cli"))
    monkeypatch.setenv("OFFLINE_MODE", "true")
    monkeypatch.setattr("sys.stdin", io.StringIO("first password\n"))
    assert main(["create-teacher", "--email", "t@school.org", "--name", "T", "--password-stdin"]) == 0
    created = json.loads(capsys.readouterr().out)
    assert created["role"] == "teacher"
    monkeypatch.setattr("sys.stdin", io.StringIO("second password\n"))
    assert main(["set-password", "--email", "t@school.org", "--password-stdin"]) == 0
    auth = AuthService(Storage(storage_dir=tmp_path / "cli"))
    assert auth.login("t@school.org", "second password")[0].user_id == created["user_id"]
    monkeypatch.setattr("sys.stdin", io.StringIO("x\n"))
    assert main(["create-teacher", "--email", "u@school.org", "--name", "U", "--password-stdin"]) == 2  # too short
    monkeypatch.setattr("sys.stdin", io.StringIO("whatever pw\n"))
    assert main(["set-password", "--email", "ghost@school.org", "--password-stdin"]) == 2


@pytest.mark.parametrize("name", ["![x](http://evil.example/t.png)", "<b>Ann</b>", "**Ann**", "[click](u)", "`x`"])
def test_display_names_cannot_carry_markup(auth, name):
    with pytest.raises(AuthError, match="Use only letters"):
        auth.create_user("x@school.org", "long enough", name, "student")


def test_display_names_allow_real_names(auth):
    for i, name in enumerate(["Jean-Luc O'Neil", "St. John", "張偉", "Mr. A. B. Das", "  Asha   Rao  "]):
        u = auth.create_user(f"n{i}@school.org", "long enough", name, "student")
    assert u.display_name == "Asha Rao"  # whitespace collapsed
