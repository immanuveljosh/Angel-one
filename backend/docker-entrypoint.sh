#!/bin/sh
set -eu
# Apply database migrations before the app starts (the app refuses to start if not at head).
alembic upgrade head
# Exactly ONE worker: the process owns the single SmartAPI WebSocket, the rate limiter and the
# subscription manager. Scaling out requires an external coordinator and is intentionally not done.
exec uvicorn app.main:app --host 0.0.0.0 --port 8000 --workers 1 \
  --proxy-headers --forwarded-allow-ips="${FORWARDED_ALLOW_IPS:-*}" --no-server-header
