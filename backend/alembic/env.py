"""Alembic environment (async; SQLite for local development, PostgreSQL for production).

Only DATABASE_URL (and DATABASE_PASSWORD, also from SECRETS_DIR) is read here, so migrations can run
without the other application secrets.
"""

from __future__ import annotations

import asyncio
from logging.config import fileConfig

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import pool
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import async_engine_from_config

from alembic import context
from app.config import database_url_with_password, secrets_dir
from app.db.models import Base
from app.db.session import _ensure_sqlite_dir


class _DbSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")
    database_url: str = "sqlite+aiosqlite:///./data/terminal.db"
    database_password: SecretStr | None = None


# alembic executes this file without registering it in sys.modules: resolve the annotation explicitly
_DbSettings.model_rebuild(_types_namespace={"SecretStr": SecretStr})

config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

if not config.get_main_option("sqlalchemy.url"):
    db = _DbSettings(_secrets_dir=secrets_dir())
    url = database_url_with_password(db.database_url, db.database_password)
    config.set_main_option("sqlalchemy.url", url.replace("%", "%%"))  # configparser interpolation

target_metadata = Base.metadata


def run_migrations_offline() -> None:
    context.configure(
        url=config.get_main_option("sqlalchemy.url"),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        render_as_batch=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def do_run_migrations(connection: Connection) -> None:
    context.configure(connection=connection, target_metadata=target_metadata, render_as_batch=True,
                      compare_type=True)
    with context.begin_transaction():
        context.run_migrations()


async def run_async_migrations() -> None:
    url = config.get_main_option("sqlalchemy.url") or ""
    _ensure_sqlite_dir(url)
    connectable = async_engine_from_config(
        config.get_section(config.config_ini_section, {}), prefix="sqlalchemy.", poolclass=pool.NullPool
    )
    async with connectable.connect() as connection:
        await connection.run_sync(do_run_migrations)
    await connectable.dispose()


def run_migrations_online() -> None:
    asyncio.run(run_async_migrations())


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
