"""Helper commands.

python -m app.cli gen-key          # Fernet key for CREDENTIALS_ENCRYPTION_KEY
python -m app.cli gen-secret       # random APP_SESSION_SECRET
python -m app.cli hash-password    # argon2 hash for APP_ADMIN_PASSWORD_HASH (reads from stdin prompt)
python -m app.cli sync-instruments # download + import the instrument master now
"""

from __future__ import annotations

import asyncio
import getpass
import secrets
import sys

from cryptography.fernet import Fernet


def main(argv: list[str]) -> int:
    cmd = argv[1] if len(argv) > 1 else ""
    if cmd == "gen-key":
        print(Fernet.generate_key().decode())
    elif cmd == "gen-secret":
        print(secrets.token_urlsafe(48))
    elif cmd == "hash-password":
        from app.security.auth import hash_password

        pw = getpass.getpass("Owner password: ")
        if len(pw) < 12:
            print("password must be at least 12 characters", file=sys.stderr)
            return 1
        if pw != getpass.getpass("Repeat: "):
            print("passwords do not match", file=sys.stderr)
            return 1
        print(hash_password(pw))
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
