# NIFTY Terminal: Angel One SmartAPI market-data terminal

A private, single-owner NIFTY trading terminal and market-data platform. It is built only on the
official Angel One SmartAPI (REST, WebSocket V2, Order-update WebSocket and the official
instrument master).

* **No strategies.** There are no signals, recommendations or automated orders. Live order routing is **disabled by default**.
* **No fake data.** When the broker has not supplied a value, the UI shows `DATA UNAVAILABLE` or `—`. Stale ticks are labelled STALE, never LIVE.
* **Credentials stay on the server.** Broker credentials and tokens never reach the browser. They are encrypted at rest (Fernet) and redacted from logs.

```
browser ──HTTPS──> nginx ──/api, /ws──> FastAPI backend ──> SmartAPI REST / WebSocket V2 / order WS
                        └──/────────> Next.js frontend        │
                                                               ├─ PostgreSQL (SQLite in dev)
                                                               └─ Redis (optional cache + pub/sub)
```

## Repository layout

| Path | What |
|---|---|
| `backend/app/smartapi/` | Async SmartAPI client: HTTP with retries, error classification and a call journal; session manager with login, refresh, midnight expiry and states; central rate limiter; WebSocket V2 feed and binary decoder; subscription manager; order-update feed |
| `backend/app/services/` | Instrument master sync, market hub (latest ticks + freshness), quotes, historical candles (with cache), option chain + Greeks, portfolio, orders (idempotent, disabled by default) |
| `backend/app/api/` | REST + browser WebSocket gateway (`/ws/market`), owner auth (cookie session + CSRF), diagnostics |
| `backend/alembic/` | Database migrations (the app refuses to start unless the DB is at `head`) |
| `backend/tests/` | 81 offline tests (mocked SmartAPI, SDK decoder used as an oracle) + opt-in live suite |
| `frontend/src/app/` | 13 pages: Dashboard, NIFTY Live Chart, Options Chain, Market Depth, Watchlist, Portfolio, Positions, Order Book, Trade Book, Account Funds, Broker Connection, Settings, API Diagnostics |
| `frontend/src/lib/` | API client (CSRF, Idempotency-Key), single browser WebSocket + Zustand market store, formatting, IST helpers |
| `docker-compose.yml`, `deploy/nginx.conf` | Production-style stack |

## Local development

Prerequisites: Python 3.12+ with [uv](https://docs.astral.sh/uv/), and Node 22+.

```bash
# backend
cd backend
python -m uv sync                       # creates .venv with dev tools
cp .env.example .env
.venv/Scripts/python -m app.cli gen-secret     # -> APP_SESSION_SECRET
.venv/Scripts/python -m app.cli gen-key        # -> CREDENTIALS_ENCRYPTION_KEY
.venv/Scripts/python -m app.cli hash-password  # -> APP_ADMIN_PASSWORD_HASH (keep the single quotes)
#   also set SMARTAPI_API_KEY, and for local http set COOKIE_SECURE=false if not using localhost
.venv/Scripts/python -m alembic upgrade head
.venv/Scripts/python -m app.cli sync-instruments   # imports the official instrument master (~170k rows)
.venv/Scripts/python -m uvicorn app.main:app --host 127.0.0.1 --port 8000

# frontend (second terminal)
cd frontend
npm ci
cp .env.example .env.local
npm run dev        # http://localhost:3000
```

(On Linux and macOS use `.venv/bin/python`.)

Sign in with the owner username and password, then open **Broker Connection** and log in with
your Angel One client code, PIN and the current 6-digit TOTP. The market feed starts automatically
after the session is validated with `getProfile`.

## Production (Docker)

```bash
cp .env.example .env    # fill in every REPLACE_ME (single-quote values containing '$')
docker compose run --rm backend python -m app.cli hash-password
docker compose up -d --build
open http://localhost:8080
```

* The backend container runs `alembic upgrade head` and then a **single** uvicorn worker. One process owns the one SmartAPI WebSocket, the rate limiter and the subscription manager, so do not scale it horizontally.
* Terminate TLS in nginx, or in front of it, and keep `COOKIE_SECURE=true`. `CORS_ORIGINS` must contain the exact browser origin, because the market WebSocket checks `Origin`.
* Health: `GET /healthz` (liveness) and `GET /readyz` (database reachable and instrument master loaded).

### Secrets, backups and key rotation

* Broker API key, MPIN, TOTP secret and the session tokens are stored only Fernet-encrypted
  (`CREDENTIALS_ENCRYPTION_KEY`). The key is never written to the database, so a database backup on its
  own reveals no secret. Store the key in a secret manager and **never in the same place as backups**.
  Client code and the public profile fields (name, exchanges, products) are stored in clear text;
  email and mobile number from the broker profile are never stored.
* Losing the key makes the stored credentials and sessions unreadable: the app starts, logs which values
  cannot be decrypted, and asks you to save the credentials again. Nothing is lost at Angel One.
* Rotating the key:
  1. `python -m app.cli gen-key` and set it as `CREDENTIALS_ENCRYPTION_KEY`; move the old key to
     `CREDENTIALS_ENCRYPTION_PREVIOUS_KEYS`.
  2. Stop the backend, run `python -m app.cli rotate-encryption-key` (re-encrypts every stored value in
     one transaction), start the backend.
  3. Remove the old key from `CREDENTIALS_ENCRYPTION_PREVIOUS_KEYS`.
* Changing any broker credential (API key, client code, MPIN, TOTP secret) on the Broker Connection
  page first logs the current session out at Angel One, then requires a fresh Connect.
* `backend/data/` (SQLite database, logs) must not be copied into backups that are less protected than
  the encryption key; with PostgreSQL, back up with `pg_dump` as usual.

### Broker connection states

The status separates **authentication** (does Angel One accept the session?) from **connectivity**
(REST API and the two WebSockets). The overall state is one of `DISCONNECTED`, `CONNECTING`,
`CONNECTED` (authenticated, REST answering, market and order-update feeds live), `DEGRADED`
(authenticated but the REST API is unreachable or a feed is down or stale; the reasons are listed),
`REAUTHENTICATION_REQUIRED` (midnight IST, refresh failure, changed credentials) and
`AUTHENTICATION_FAILED`. Angel One ends every session at 12 midnight IST; the app never logs in on its
own, and refuses concurrent logins, logins less than 5 s apart and, after 3 consecutive rejections,
further attempts for 15 minutes (or until the credentials are re-saved).

## Tests

```bash
cd backend
.venv/Scripts/python -m pytest -q            # offline suite (live tests excluded)
.venv/Scripts/python -m ruff check app tests
.venv/Scripts/python -m mypy app             # strict

cd frontend
npm test            # vitest: freshness rules, store merge rules, IST candle alignment, formatting
npm run typecheck && npm run lint && npm run build
```

### Live acceptance tests (real credentials, read-only)

```bash
cd backend
LIVE_SMARTAPI_API_KEY=... LIVE_CLIENT_CODE=... LIVE_PIN=... LIVE_TOTP_SECRET=... \
  .venv/Scripts/python -m pytest -m live -v tests/test_live.py tests/test_live_broker.py
```

These tests log in, validate the session through the profile, import the master, and resolve NIFTY
by name. They then call quote (LTP, OHLC and FULL), candles and optionGreek, connect the WebSocket,
and read funds and the order and trade books. They also confirm that an order request is blocked
locally without reaching the broker, and finally log out. No order is ever sent.

## Enabling live order routing (owner decision)

Order entry is hidden and the backend refuses order requests unless **both** of these are set on
the server and the backend is restarted:

```
LIVE_TRADING_ENABLED=true
TRADING_MODE=LIVE
```

Even then, orders are placed only manually from the Order Book ticket after a confirmation dialog.
Every request carries an `Idempotency-Key`, so a retried request is never submitted twice. Order
status is always the value the broker reports. SmartAPI validates the order APIs against the static
IP registered with your API key, so set `SMARTAPI_CLIENT_PUBLIC_IP` accordingly.

## Data-integrity rules enforced in code

* **Instrument master.** Instruments, expiries, strikes, lot sizes, tick sizes and tokens come only from the official master. Indices are resolved by name **and** instrument type `AMXIDX`, because the master also contains a decoy NSE "BANKNIFTY" equity token.
* **WebSocket packets.** Offsets follow the documentation and are verified against the official SDK decoder in tests. Prices arrive in paise and are converted with the documented divisors. The documented-garbage "OI change %" field is never exposed.
* **Freshness.** A price is shown as LIVE only if a WebSocket tick arrived within `TICK_STALE_SECONDS` over a connected feed. REST quotes are labelled SNAPSHOT.
* **Rate limits.** Every SmartAPI call goes through one limiter keyed by client code and category, using the documented per-second, per-minute and per-hour limits. Portfolio data is cached, and the UI polls slower than the limits.
* **Unavailable data.** Historical candles are cached broker data only; nothing is synthesised. Greeks come only from `optionGreek`. Missing fields stay empty.

## Known limitations

* The market phase (open or closed) is schedule-based (09:15–15:30 IST, Monday to Friday). Exchange holidays are not known.
* SmartAPI provides no change-in-OI value; it is shown as unavailable.
* The Market Data page documents 1 request/second for quotes while the rate table says 10/s. The stricter value is the default (`RL_QUOTE`).
* The official `smartapi-python` SDK is not used at runtime. It calls an external IP service at import, logs authorization headers and disables TLS verification for the WebSocket. Its binary decoder is used in tests as a reference oracle.
