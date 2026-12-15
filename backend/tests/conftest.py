from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path

from cryptography.fernet import Fernet

_TMP = Path(tempfile.mkdtemp(prefix="nifty-terminal-tests-"))
DB_PATH = _TMP / "test.db"

os.environ.update(
    {
        "APP_ENV": "test",
        "DATABASE_URL": f"sqlite+aiosqlite:///{DB_PATH.as_posix()}",
        "APP_SESSION_SECRET": "test-session-secret-" + "x" * 40,
        "CREDENTIALS_ENCRYPTION_KEY": Fernet.generate_key().decode(),
        "SMARTAPI_API_KEY": "TESTAPIKEY1",
        "SMARTAPI_CLIENT_CODE": "A123456",
        "SMARTAPI_CLIENT_PUBLIC_IP": "203.0.113.10",
        "SMARTAPI_BASE_URL": "https://apiconnect.test",
        "COOKIE_SECURE": "false",
        "LOG_JSON": "false",
        "REDIS_URL": "",
        "CORS_ORIGINS": '["http://localhost:3000"]',
        "INSTRUMENT_AUTO_SYNC": "false",
        "APP_ADMIN_USERNAME": "owner",
        # unit tests log in many times in a row; the guard itself is tested with explicit settings
        "LOGIN_MIN_INTERVAL_SECONDS": "0",
    }
)
from argon2 import PasswordHasher  # noqa: E402

OWNER_PASSWORD = "correct horse battery staple"
os.environ["APP_ADMIN_PASSWORD_HASH"] = PasswordHasher().hash(OWNER_PASSWORD)
os.environ.pop("REDIS_URL", None)

BACKEND = Path(__file__).resolve().parents[1]
subprocess.run(
    [sys.executable, "-m", "alembic", "upgrade", "head"],
    cwd=BACKEND,
    check=True,
    env=os.environ.copy(),
    capture_output=True,
)

import pytest  # noqa: E402
import respx  # noqa: E402
from sqlalchemy import delete  # noqa: E402

from app.config import get_settings  # noqa: E402
from app.db import models  # noqa: E402
from app.db.session import get_sessionmaker  # noqa: E402
from app.smartapi.constants import Route  # noqa: E402

BASE = "https://apiconnect.test"
RMS_OK = {"status": True, "message": "SUCCESS", "errorcode": "", "data": {"net": "0.00", "availablecash": "0.00"}}


@pytest.fixture
def settings():
    return get_settings()


@pytest.fixture
async def db():
    sm = get_sessionmaker()
    async with sm() as s:
        for table in (
            models.OrderRecord,
            models.AuditLog,
            models.BrokerSession,
            models.BrokerCredential,
            models.Candle,
            models.CandleCoverage,
            models.WatchlistItem,
            models.Instrument,
            models.InstrumentMasterVersion,
        ):
            await s.execute(delete(table))
        await s.commit()
    yield sm
    from app.db.session import dispose_engine

    await dispose_engine()


@pytest.fixture
def smartapi():
    with respx.mock(base_url=BASE, assert_all_called=False) as router:
        # Every login now proves the API key with getRMS (loginByPassword/getProfile ignore it).
        # Tests that care about getRMS add their own route for it, which replaces this default.
        router.get(Route.RMS.value, name="rms_default").respond(200, json=RMS_OK)
        yield router


def fake_jwt(exp: int = 4102444800) -> str:
    import jwt

    return jwt.encode({"sub": "A123456", "exp": exp}, "angel-secret-unknown-to-us", algorithm="HS512")
