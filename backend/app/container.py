"""Application container: builds and wires every component, owns background tasks."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import text

from app.config import Settings
from app.db.session import get_sessionmaker
from app.services.broker_credentials import BrokerCredentialStore
from app.services.historical import HistoricalService
from app.services.instruments import InstrumentService
from app.services.key_rotation import undecryptable_values
from app.services.market_data import DASHBOARD_CONSUMER, MarketDataService
from app.services.market_hub import MarketHub
from app.services.options import GreeksService, OptionChainService
from app.services.orders import OrderService
from app.services.portfolio import PortfolioService
from app.smartapi.credentials import ApiKeyHolder
from app.smartapi.http_client import SmartApiHttp
from app.smartapi.order_ws import OrderUpdateFeed
from app.smartapi.rate_limiter import RateLimiter, limits_from_settings
from app.smartapi.session import BrokerSessionManager, BrokerState
from app.smartapi.subscriptions import Change, SubscriptionManager
from app.smartapi.ws_feed import MarketFeed

log = logging.getLogger(__name__)
IST = ZoneInfo("Asia/Kolkata")


class Container:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.db = get_sessionmaker()
        self.limiter = RateLimiter(limits_from_settings(settings), max_wait=settings.rate_limit_max_wait_seconds)
        self.api_key = ApiKeyHolder.from_settings(settings)
        self.http = SmartApiHttp(settings, self.limiter, api_key=self.api_key)
        self.session = BrokerSessionManager(settings, self.http, self.db, api_key=self.api_key)
        self.credentials = BrokerCredentialStore(settings, self.db, self.api_key)
        self.subs = SubscriptionManager(settings.ws_max_subscriptions)
        self.hub = MarketHub(settings.tick_stale_seconds, settings.redis_url)
        self.feed = MarketFeed(
            settings,
            self.subs,
            self.session.feed_credentials,
            self.hub.on_tick,
            on_auth_failure=self._on_feed_auth_failure,
            api_key=self.api_key,
        )
        self.instruments = InstrumentService(settings, self.db)
        self.market = MarketDataService(self.session, self.instruments, self.hub, self.subs)
        self.historical = HistoricalService(self.session, self.db)
        self.greeks = GreeksService(settings, self.session)
        self.options = OptionChainService(settings, self.instruments, self.hub, self.greeks)
        self.portfolio = PortfolioService(settings, self.session)
        self.orders = OrderService(settings, self.session, self.instruments, self.db)
        self.order_feed = OrderUpdateFeed(
            settings, self.session.feed_credentials, self._on_order_update, api_key=self.api_key
        )
        self._tasks: list[asyncio.Task[Any]] = []
        self.encryption_problems: list[str] = []
        self.started_at = datetime.now(tz=IST)
        self.instrument_sync_error: str | None = None
        self.session.add_listener(self._on_session_event)

    # ------------------------------------------------------------------ lifecycle
    async def start(self) -> None:
        await self._check_migrations()
        await self.hub.start()
        self.encryption_problems = await undecryptable_values(self.db)
        if self.encryption_problems:
            log.error(
                "stored values cannot be decrypted with the configured CREDENTIALS_ENCRYPTION_KEY(S): %s. "
                "Restore the previous key in CREDENTIALS_ENCRYPTION_PREVIOUS_KEYS or save the credentials again.",
                ", ".join(self.encryption_problems),
            )
        await self.credentials.load()
        if self.settings.instrument_auto_sync:
            self._tasks.append(asyncio.create_task(self._instrument_scheduler(), name="instrument-scheduler"))
        self.session.start_watcher()
        try:
            await self.session.restore()
        except Exception:
            log.exception("session restore failed")

    async def stop(self) -> None:
        for t in self._tasks:
            t.cancel()
        for t in self._tasks:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await t
        await self.session.stop_watcher()
        await self.feed.stop()
        await self.order_feed.stop()
        await self.hub.stop()
        await self.http.aclose()

    async def _check_migrations(self) -> None:
        """Refuse to run against an unmigrated database (run `alembic upgrade head`)."""
        import os

        from alembic.config import Config
        from alembic.script import ScriptDirectory

        cfg = Config(os.path.join(os.path.dirname(os.path.dirname(__file__)), "alembic.ini"))
        cfg.set_main_option("script_location", os.path.join(os.path.dirname(os.path.dirname(__file__)), "alembic"))
        head = ScriptDirectory.from_config(cfg).get_current_head()
        async with self.db() as db:
            try:
                current = (await db.execute(text("SELECT version_num FROM alembic_version"))).scalar_one_or_none()
            except Exception:
                current = None
        if current != head:
            raise RuntimeError(
                f"database schema is at revision {current!r} but code expects {head!r}; "
                "run `alembic upgrade head` before starting the server"
            )

    # ------------------------------------------------------------------ events
    async def _on_session_event(self, event: str) -> None:
        if event == "authenticated":
            await self.sync_index_subscriptions()
            # (Re)start so a fresh login's tokens are used even if a feed was already running.
            await self.feed.restart()
            await self.order_feed.stop()
            self.order_feed.start()
        elif event == "feed_token_changed":
            await self.feed.restart()
            await self.order_feed.stop()
            self.order_feed.start()
        elif event == "ended":
            await self.feed.stop()
            await self.order_feed.stop()
            self.hub.clear()
            self.portfolio.clear()

    async def _on_feed_auth_failure(self, reason: str) -> None:
        log.warning("market feed auth failure (%s); re-validating broker session", reason)
        await self.session.revalidate()

    async def _on_order_update(self, msg: dict[str, Any]) -> None:
        await self.orders.on_order_ws(msg)
        self.portfolio.invalidate("orders", "trades", "positions")

    async def apply_changes(self, changes: list[Change]) -> None:
        await self.feed.apply(changes)

    async def sync_index_subscriptions(self) -> None:
        """Dashboard index subscriptions, only when WS_AUTO_SUBSCRIBE_INDICES is on. Idempotent: the
        subscription manager diffs against what is already subscribed, so repeated logins add nothing."""
        try:
            if self.settings.ws_auto_subscribe_indices:
                changes = await self.market.ensure_dashboard_subscriptions()
            else:
                changes = self.subs.remove_consumer(DASHBOARD_CONSUMER)
            await self.apply_changes(changes)
        except Exception:
            log.exception("could not update dashboard index subscriptions")

    # ------------------------------------------------------------------ connection status
    def connection_status(self) -> dict[str, Any]:
        """Overall broker connection, derived from authentication + network health.

        Authentication (session.state) and connectivity (REST reachability, the two WebSockets) are
        reported separately; this combines them into one honest verdict:
        CONNECTED only when authenticated AND the REST API answers AND both WebSockets are live.
        """
        s = self.session
        auth = s.state
        market = self.feed.snapshot()
        order = self.order_feed.snapshot()
        reasons: list[str] = []
        now = datetime.now(tz=IST)
        settling = (now - s.state_changed_at).total_seconds() < 20  # feeds connect right after login

        if auth == BrokerState.DISCONNECTED:
            state = "DISCONNECTED"
        elif auth == BrokerState.CONNECTING:
            state = "CONNECTING"
        elif auth == BrokerState.AUTH_FAILED:
            state = "AUTHENTICATION_FAILED"
        elif auth == BrokerState.REAUTH_REQUIRED:
            state = "REAUTHENTICATION_REQUIRED"
        elif auth == BrokerState.API_UNAVAILABLE:
            if s.has_session_tokens:
                state = "DEGRADED"
                reasons.append("Angel One API unreachable; the saved session could not be re-validated yet")
            else:
                state = "DISCONNECTED"
        elif auth == BrokerState.TOKEN_EXPIRED:
            state = "DEGRADED"
            reasons.append("access token is being renewed")
        else:  # AUTHENTICATED
            if s.api_reachable is False:
                reasons.append("REST API unreachable")
            for name, snap in (("market feed", market), ("order-update feed", order)):
                st = str(snap["state"])
                if st == "CONNECTED":
                    if snap.get("stale"):
                        reasons.append(f"{name} stale (nothing received for {snap.get('last_message_age_s')}s)")
                elif not (settling and st in ("CONNECTING", "STOPPED")):
                    reasons.append(
                        f"{name} {st.lower()}" + (f": {snap['last_error']}" if snap.get("last_error") else "")
                    )
            pending = settling and any(str(x["state"]) != "CONNECTED" for x in (market, order))
            state = "DEGRADED" if reasons else ("CONNECTING" if pending else "CONNECTED")
        return {"connection_state": state, "degraded_reasons": reasons}

    # ------------------------------------------------------------------ instrument schedule
    async def _instrument_scheduler(self) -> None:
        s = self.settings
        while True:
            try:
                last = await self.instruments.last_success_at()
                now = datetime.now(tz=IST)
                today_slot = now.replace(
                    hour=s.instrument_refresh_hour_ist, minute=s.instrument_refresh_minute_ist, second=0, microsecond=0
                )
                last_slot = today_slot if now >= today_slot else today_slot - timedelta(days=1)
                last_aware = last if last is None or last.tzinfo else last.replace(tzinfo=IST)
                if last_aware is None or last_aware < last_slot:
                    log.info("instrument master refresh due (last success: %s)", last_aware)
                    await self.instruments.sync()
                    self.instrument_sync_error = None
                    if self.session.is_authenticated:
                        await self.sync_index_subscriptions()
                next_slot = last_slot + timedelta(days=1)
                await asyncio.sleep(max(60.0, (next_slot - datetime.now(tz=IST)).total_seconds()))
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.instrument_sync_error = f"{type(exc).__name__}: {exc}"
                log.exception("instrument master refresh failed; retrying in 15 minutes")
                await asyncio.sleep(900)
