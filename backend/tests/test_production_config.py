"""Production configuration: secrets from files (SECRETS_DIR / Docker secrets), production startup checks,
startup failures that never print secret values, and the init-secrets helper."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest
from argon2 import PasswordHasher
from cryptography.fernet import Fernet
from pydantic import SecretStr

from app.cli import init_secrets
from app.config import Settings, SettingsError, database_url_with_password, load_settings

BACKEND = Path(__file__).resolve().parents[1]
SECRET_VARS = (
    "APP_SESSION_SECRET",
    "CREDENTIALS_ENCRYPTION_KEY",
    "CREDENTIALS_ENCRYPTION_PREVIOUS_KEYS",
    "APP_ADMIN_PASSWORD_HASH",
    "DATABASE_PASSWORD",
    "SMARTAPI_API_KEY",
)


@pytest.fixture
def no_secret_env(monkeypatch, tmp_path):
    """No secret in the environment and no .env file in the working directory."""
    for name in SECRET_VARS:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)
    return tmp_path


def _write(folder: Path, **values: str) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    for name, value in values.items():
        (folder / name).write_text(value + "\n", encoding="utf-8")
    return folder


def test_secrets_are_read_from_files(no_secret_env, monkeypatch):
    key, old = Fernet.generate_key().decode(), Fernet.generate_key().decode()
    folder = _write(
        no_secret_env / "secrets",
        app_session_secret="s" * 48,
        credentials_encryption_key=key,
        credentials_encryption_previous_keys=old,
        database_password="p@ss:w/rd%1",
        app_admin_password_hash=PasswordHasher().hash("owner-password-123"),
    )
    monkeypatch.setenv("SECRETS_DIR", str(folder))
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://terminal@db:5432/terminal")
    monkeypatch.setenv("COOKIE_SECURE", "true")
    s = load_settings()
    assert s.credentials_encryption_key.get_secret_value() == key  # trailing newline stripped
    assert [k.get_secret_value() for k in s.credentials_encryption_previous_keys] == [old]
    # the password is injected (URL-escaped) into the URL used by SQLAlchemy, never into DATABASE_URL
    assert s.database_url == "postgresql+asyncpg://terminal@db:5432/terminal"
    assert s.sqlalchemy_url == "postgresql+asyncpg://terminal:p%40ss%3Aw%2Frd%251@db:5432/terminal"
    # an environment variable still wins over the file (documented precedence)
    monkeypatch.setenv("APP_SESSION_SECRET", "e" * 40)
    assert load_settings().app_session_secret.get_secret_value() == "e" * 40


def test_empty_previous_keys_file_means_no_previous_keys(no_secret_env, monkeypatch):
    folder = _write(
        no_secret_env / "secrets",
        app_session_secret="s" * 48,
        credentials_encryption_key=Fernet.generate_key().decode(),
        credentials_encryption_previous_keys="",
    )
    monkeypatch.setenv("SECRETS_DIR", str(folder))
    monkeypatch.setenv("APP_ENV", "development")
    assert load_settings().credentials_encryption_previous_keys == []


def test_missing_or_invalid_secrets_fail_without_printing_values(no_secret_env, monkeypatch):
    monkeypatch.setenv("SECRETS_DIR", str(no_secret_env / "absent"))
    monkeypatch.setenv("SMARTAPI_API_KEY", "LEAKY-API-KEY-VALUE")
    monkeypatch.setenv("CREDENTIALS_ENCRYPTION_KEY", Fernet.generate_key().decode())
    with pytest.raises(SettingsError) as exc:
        load_settings()
    text = str(exc.value)
    assert "APP_SESSION_SECRET" in text and "Field required" in text
    assert "LEAKY-API-KEY-VALUE" not in text and os.environ["CREDENTIALS_ENCRYPTION_KEY"] not in text
    assert exc.value.__cause__ is None and exc.value.__suppress_context__  # pydantic's text is not chained

    monkeypatch.setenv("APP_SESSION_SECRET", "LEAKY-SESSION-SECRET-" + "x" * 30)
    monkeypatch.setenv("CREDENTIALS_ENCRYPTION_KEY", "not-a-fernet-key-LEAKY")
    with pytest.raises(SettingsError) as exc:
        load_settings()
    assert "not a valid Fernet key" in str(exc.value)
    assert "LEAKY" not in str(exc.value)


def _prod(**over) -> Settings:
    base = {
        "app_env": "production",
        "app_session_secret": SecretStr("s" * 48),
        "credentials_encryption_key": SecretStr(Fernet.generate_key().decode()),
        "app_admin_password_hash": SecretStr(PasswordHasher().hash("owner-password-123")),
        "cookie_secure": True,
    }
    return Settings(**(base | over))


def test_production_requires_owner_hash_strong_session_secret_and_secure_cookie():
    assert _prod().is_production
    with pytest.raises(ValueError, match="APP_ADMIN_PASSWORD_HASH"):
        _prod(app_admin_password_hash=None)
    with pytest.raises(ValueError, match="APP_ADMIN_PASSWORD_HASH"):
        _prod(app_admin_password_hash=SecretStr("plaintext-password"))
    with pytest.raises(ValueError, match="at least 32 characters"):
        _prod(app_session_secret=SecretStr("short"))
    with pytest.raises(ValueError, match="COOKIE_SECURE"):
        _prod(cookie_secure=False)
    # development keeps working without an owner hash (the login endpoint answers 503)
    assert not _prod(app_env="development", app_admin_password_hash=None).is_production


def test_server_process_exits_cleanly_when_a_secret_is_missing(tmp_path):
    """The real entry point (uvicorn importing app.main): exit code 2, no traceback, no secret values."""
    env = {k: v for k, v in os.environ.items() if k not in SECRET_VARS}
    env |= {
        "APP_ENV": "production",
        "SECRETS_DIR": str(tmp_path / "absent"),
        "CREDENTIALS_ENCRYPTION_KEY": Fernet.generate_key().decode(),
        "SMARTAPI_API_KEY": "LEAKY-API-KEY-VALUE",
        "PYTHONPATH": str(BACKEND),
    }
    r = subprocess.run(
        [sys.executable, "-c", "import app.main"], cwd=tmp_path, env=env, capture_output=True, text=True, timeout=120
    )
    out = r.stdout + r.stderr
    assert r.returncode == 2, out
    assert "FATAL: invalid configuration" in out and "APP_SESSION_SECRET" in out
    assert "Traceback" not in out
    assert "LEAKY-API-KEY-VALUE" not in out and env["CREDENTIALS_ENCRYPTION_KEY"] not in out


def test_database_password_round_trips_through_the_url():
    from sqlalchemy.engine import make_url

    url = "postgresql+asyncpg://terminal@db:5432/terminal"
    assert database_url_with_password(url, None) == url
    assert database_url_with_password(url, SecretStr("")) == url
    for pw in ("a b", "p@ss:w/rd%1", "x#y?z&=+"):
        assert make_url(database_url_with_password(url, SecretStr(pw))).password == pw


def test_init_secrets_creates_files_once_and_never_overwrites(tmp_path):
    folder = tmp_path / "secrets"
    created = init_secrets(folder, "owner-password-123")
    assert set(created) == {
        "credentials_encryption_key",
        "credentials_encryption_previous_keys",
        "app_session_secret",
        "database_password",
        "app_admin_password_hash",
    }
    key = (folder / "credentials_encryption_key").read_text()
    Fernet(key.encode())  # a valid key
    assert (folder / "app_admin_password_hash").read_text().startswith("$argon2")
    assert "owner-password-123" not in (folder / "app_admin_password_hash").read_text()
    assert init_secrets(folder, "another-password-456") == []
    assert (folder / "credentials_encryption_key").read_text() == key
