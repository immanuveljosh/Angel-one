"""Database migrations: a fresh database upgrades to head, matches the ORM models exactly (no drift),
downgrades to empty and upgrades again; data in broker_credentials survives the API-key migration.

The same round trip runs against PostgreSQL when TEST_POSTGRES_ADMIN_URL names a server where a
throwaway database may be created, e.g. postgresql://postgres:pw@127.0.0.1:5544/postgres."""

from __future__ import annotations

import asyncio
import os
import secrets
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]


def _alembic(db: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = os.environ | {"DATABASE_URL": f"sqlite+aiosqlite:///{db.as_posix()}"}
    return subprocess.run(
        [sys.executable, "-m", "alembic", *args], cwd=BACKEND, env=env, capture_output=True, text=True, check=False
    )


def _tables(db: Path) -> set[str]:
    con = sqlite3.connect(db)
    try:
        return {r[0] for r in con.execute("select name from sqlite_master where type='table'")}
    finally:
        con.close()


def test_upgrade_check_downgrade_roundtrip(tmp_path):
    db = tmp_path / "m.db"
    r = _alembic(db, "upgrade", "head")
    assert r.returncode == 0, r.stderr
    assert {"broker_credentials", "broker_sessions", "audit_log", "instruments"} <= _tables(db)
    r = _alembic(db, "check")  # autogenerate finds no difference between models and schema
    assert r.returncode == 0 and "No new upgrade operations detected" in (r.stdout + r.stderr), r.stdout + r.stderr
    r = _alembic(db, "downgrade", "base")
    assert r.returncode == 0, r.stderr
    assert _tables(db) <= {"alembic_version"}
    r = _alembic(db, "upgrade", "head")
    assert r.returncode == 0, r.stderr


def test_api_key_migration_keeps_existing_credentials(tmp_path):
    db = tmp_path / "m2.db"
    assert _alembic(db, "upgrade", "07cc81443f6f").returncode == 0  # schema before the API-key column
    con = sqlite3.connect(db)
    con.execute(
        "insert into broker_credentials (client_code, pin_enc, totp_secret_enc, created_at, updated_at) "
        "values ('A123456', 'enc-pin', 'enc-secret', '2026-12-15', '2026-12-15')"
    )
    con.commit()
    con.close()
    r = _alembic(db, "upgrade", "head")
    assert r.returncode == 0, r.stderr
    con = sqlite3.connect(db)
    row = con.execute("select client_code, pin_enc, totp_secret_enc, api_key_enc from broker_credentials").fetchone()
    con.close()
    assert row == ("A123456", "enc-pin", "enc-secret", None)
    r = _alembic(db, "downgrade", "07cc81443f6f")
    assert r.returncode == 0, r.stderr


PG_ADMIN = os.environ.get("TEST_POSTGRES_ADMIN_URL", "")


async def _pg(sql: str) -> list[tuple]:
    import asyncpg

    con = await asyncpg.connect(PG_ADMIN)
    try:
        return [tuple(r) for r in await con.fetch(sql)]
    finally:
        await con.close()


@pytest.mark.skipif(not PG_ADMIN, reason="set TEST_POSTGRES_ADMIN_URL to run migrations against PostgreSQL")
def test_postgres_upgrade_check_downgrade_roundtrip():
    import asyncpg
    from sqlalchemy.engine import make_url

    name = f"migtest_{secrets.token_hex(4)}"
    asyncio.run(_pg(f"CREATE DATABASE {name}"))
    url = make_url(PG_ADMIN).set(drivername="postgresql+asyncpg", database=name)
    env = os.environ | {"DATABASE_URL": url.render_as_string(hide_password=False)}

    def alembic(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-m", "alembic", *args], cwd=BACKEND, env=env, capture_output=True, text=True, check=False
        )

    async def tables() -> set[str]:
        con = await asyncpg.connect(make_url(PG_ADMIN).set(database=name).render_as_string(hide_password=False))
        try:
            rows = await con.fetch("select tablename from pg_tables where schemaname = 'public'")
            return {r[0] for r in rows}
        finally:
            await con.close()

    try:
        r = alembic("upgrade", "07cc81443f6f")
        assert r.returncode == 0, r.stderr
        r = alembic("upgrade", "head")
        assert r.returncode == 0, r.stderr
        assert {"broker_credentials", "broker_sessions", "audit_log", "instruments"} <= asyncio.run(tables())
        r = alembic("check")
        assert r.returncode == 0 and "No new upgrade operations detected" in (r.stdout + r.stderr), r.stderr
        r = alembic("downgrade", "base")
        assert r.returncode == 0, r.stderr
        assert asyncio.run(tables()) <= {"alembic_version"}
        r = alembic("upgrade", "head")
        assert r.returncode == 0, r.stderr
    finally:
        asyncio.run(_pg(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)"))
