"""Helper commands.

python -m app.cli init-secrets DIR # create the production secret files in DIR (never overwrites)
python -m app.cli check-encryption # verify every stored secret decrypts with the configured keys
python -m app.cli gen-key          # Fernet key for CREDENTIALS_ENCRYPTION_KEY
python -m app.cli rotate-encryption-key  # re-encrypt stored secrets with CREDENTIALS_ENCRYPTION_KEY
python -m app.cli gen-secret       # random APP_SESSION_SECRET
python -m app.cli hash-password    # argon2 hash for APP_ADMIN_PASSWORD_HASH (reads from stdin prompt)
python -m app.cli sync-instruments # download + import the instrument master now
"""

from __future__ import annotations

import asyncio
import getpass
import os
import secrets
import sys
from pathlib import Path

from cryptography.fernet import Fernet


def _ask_password() -> str | None:
    pw = getpass.getpass("Owner password: ")
    if len(pw) < 12:
        print("password must be at least 12 characters", file=sys.stderr)
        return None
    if pw != getpass.getpass("Repeat: "):
        print("passwords do not match", file=sys.stderr)
        return None
    return pw


def init_secrets(folder: Path, admin_password: str | None) -> list[str]:
    """Write one file per secret (the layout SECRETS_DIR and docker-compose expect). Existing files are
    kept: overwriting credentials_encryption_key would make every stored broker credential unreadable."""
    from app.security.auth import hash_password

    folder.mkdir(parents=True, exist_ok=True)
    if os.name == "posix":
        folder.chmod(0o700)  # files are 0444 so the container users can read them; the folder guards them
    values = {
        "credentials_encryption_key": lambda: Fernet.generate_key().decode(),
        "credentials_encryption_previous_keys": lambda: "",
        "app_session_secret": lambda: secrets.token_urlsafe(48),
        "database_password": lambda: secrets.token_urlsafe(32),
        "app_admin_password_hash": lambda: hash_password(admin_password) if admin_password else "",
    }
    created = []
    for name, make in values.items():
        path = folder / name
        if path.exists():
            continue
        value = make()
        if name == "app_admin_password_hash" and not value:
            continue
        path.write_text(value, encoding="utf-8")
        if os.name == "posix":
            path.chmod(0o444)
        created.append(name)
    return created


def main(argv: list[str]) -> int:
    cmd = argv[1] if len(argv) > 1 else ""
    if cmd == "init-secrets":
        if len(argv) < 3:
            print("usage: python -m app.cli init-secrets DIR", file=sys.stderr)
            return 1
        folder = Path(argv[2])
        pw = None
        if not (folder / "app_admin_password_hash").exists():
            pw = _ask_password()
            if pw is None:
                return 1
        created = init_secrets(folder, pw)
        print(f"created in {folder}: {', '.join(created) or 'nothing (all files exist)'}")
        print("Back up credentials_encryption_key separately from database backups (e.g. a password manager).")
    elif cmd == "check-encryption":
        from app.db.session import get_sessionmaker
        from app.security.crypto import key_fingerprint
        from app.services.key_rotation import undecryptable_values

        problems = asyncio.run(undecryptable_values(get_sessionmaker()))
        print(f"encryption key fingerprint: {key_fingerprint()}")
        if problems:
            print("NOT decryptable with the configured keys: " + ", ".join(problems))
            return 3
        print("all stored credentials and active-session tokens decrypt with the configured keys")
    elif cmd == "gen-key":
        print(Fernet.generate_key().decode())
    elif cmd == "gen-secret":
        print(secrets.token_urlsafe(48))
    elif cmd == "hash-password":
        from app.security.auth import hash_password

        pw = _ask_password()
        if pw is None:
            return 1
        print(hash_password(pw))
    elif cmd == "rotate-encryption-key":
        from app.db.session import get_sessionmaker
        from app.services.key_rotation import rotate_encryption_key

        counts = asyncio.run(rotate_encryption_key(get_sessionmaker()))
        print(f"re-encrypted with the current key: {counts}")
        print("Stop the application, run this command, start it again; then CREDENTIALS_ENCRYPTION_PREVIOUS_KEYS")
        print("can be emptied.")
    elif cmd == "sync-instruments":
        from app.config import get_settings
        from app.db.session import get_sessionmaker
        from app.services.instruments import InstrumentService

        async def run() -> None:
            svc = InstrumentService(get_settings(), get_sessionmaker())
            print(await svc.sync())

        asyncio.run(run())
    else:
        print(__doc__)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
