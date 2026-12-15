"""Subscription manager + market feed connection behaviour (simulated SmartAPI socket)."""

from __future__ import annotations

import asyncio
import json

import pytest

from app.smartapi.constants import WsMode
from app.smartapi.subscriptions import SubscriptionLimitError, SubscriptionManager, batch_changes
from app.smartapi.ws_feed import FeedState, MarketFeed
from tests.test_ws_decoder import build_packet


# ------------------------------------------------------------------ subscription manager
def test_duplicate_requests_are_noops():
    sm = SubscriptionManager(1000)
    c1 = sm.add("a", "NSE", "99926000", WsMode.QUOTE)
    assert [(c.action, c.mode) for c in c1] == [("subscribe", WsMode.QUOTE)]
    assert sm.add("a", "NSE", "99926000", WsMode.QUOTE) == []
    assert sm.add("b", "NSE", "99926000", WsMode.LTP) == []  # lower mode already covered
    assert sm.count() == 1


def test_mode_upgrade_and_downgrade_by_refcount():
    sm = SubscriptionManager(1000)
    sm.add("a", "NFO", "35235", WsMode.LTP)
    ch = sm.add("b", "NFO", "35235", WsMode.SNAP_QUOTE)
    assert [(c.action, c.mode) for c in ch] == [("unsubscribe", WsMode.LTP), ("subscribe", WsMode.SNAP_QUOTE)]
    ch = sm.remove_consumer("b")
    assert [(c.action, c.mode) for c in ch] == [("unsubscribe", WsMode.SNAP_QUOTE), ("subscribe", WsMode.LTP)]
    assert sm.remove_consumer("a")[0].action == "unsubscribe"
    assert sm.count() == 0


def test_quota_enforced_before_mutation():
    sm = SubscriptionManager(3)
    sm.set_consumer("a", {("NFO", str(i)): WsMode.LTP for i in range(3)})
    with pytest.raises(SubscriptionLimitError):
        sm.add("b", "NFO", "99", WsMode.LTP)
    assert sm.count() == 3
    # replacing a consumer's own set within quota is fine
    sm.set_consumer("a", {("NFO", str(i)): WsMode.LTP for i in range(10, 13)})
    assert sm.count() == 3


def test_batches_unsubscribe_first_and_group_by_exchange():
    sm = SubscriptionManager()
    sm.add("a", "NFO", "1", WsMode.LTP)
    changes = sm.set_consumer("a", {("NFO", "1"): WsMode.SNAP_QUOTE, ("NSE", "99926000"): WsMode.SNAP_QUOTE})
    batches = batch_changes(changes)
    assert batches[0][0] == "unsubscribe"
    sub = next(b for b in batches if b[0] == "subscribe")
    assert sub[1] == WsMode.SNAP_QUOTE and sub[2] == {2: ["1"], 1: ["99926000"]}


def test_unsupported_exchange_rejected():
    with pytest.raises(ValueError):
        SubscriptionManager().add("a", "NCO", "1", WsMode.LTP)


# ------------------------------------------------------------------ feed connection
class FakeSocket:
    """Scripted SmartAPI socket: yields queued messages; records what the client sends."""

    def __init__(self, script: list, sent_log: list) -> None:
        self.script = list(script)
        self.sent = sent_log
        self.closed = False

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        self.closed = True

    async def send(self, msg):
        self.sent.append(msg)

    async def close(self, code=1000, reason=""):
        self.closed = True

    def __aiter__(self):
        return self

    async def __anext__(self):
        await asyncio.sleep(0.01)
        if not self.script:
            raise StopAsyncIteration  # server closes the connection
        return self.script.pop(0)


async def test_feed_connects_decodes_and_resubscribes_after_reconnect(settings, monkeypatch):
    monkeypatch.setattr("app.smartapi.ws_feed.random.random", lambda: 0.5)
    sm = SubscriptionManager()
    sm.add("dash", "NSE", "99926000", WsMode.QUOTE)
    sm.add("chain", "NFO", "35235", WsMode.SNAP_QUOTE)
    ticks = []
    connections: list[dict] = []
    sent: list = []

    def connect(url, additional_headers=None, **kw):
        connections.append({"url": url, "headers": additional_headers, "kw": kw})
        script = [
            build_packet(2, 1, "99926000", ltp=2412345),
            "pong",
            json.dumps({"correlationID": "x", "errorCode": "E1002", "errorMessage": "Subscription Limit"}),
        ]
        return FakeSocket(script, sent)

    async def on_tick(t):
        ticks.append(t)

    backoffs: list[float] = []

    async def fast_sleep(s):
        backoffs.append(s)
        await asyncio.sleep(0)

    feed = MarketFeed(settings, sm, lambda: ("A123456", "JWT", "FEED"), on_tick, connect=connect, sleep=fast_sleep)
    feed.start()
    for _ in range(400):
        await asyncio.sleep(0.005)
        if len(connections) >= 4 and len(ticks) >= 2:
            break
    await feed.stop()

    assert len(connections) >= 2, "feed must reconnect after the server closes"
    h = connections[0]["headers"]
    assert h == {
        "Authorization": "Bearer JWT",
        "x-api-key": "TESTAPIKEY1",
        "x-client-code": "A123456",
        "x-feed-token": "FEED",
    }
    assert connections[0]["url"] == "wss://smartapisocket.angelone.in/smart-stream"
    assert connections[0]["kw"]["ping_interval"] is None  # text heartbeat per docs
    subs = [json.loads(m) for m in sent if m != "ping"]
    # every (re)connection replays the full desired subscription set
    per_conn = [s for s in subs if s["action"] == 1]
    modes = sorted({s["params"]["mode"] for s in per_conn})
    assert modes == [2, 3]
    assert len(per_conn) >= 4  # 2 modes x >=2 connections
    assert all(len(s["correlationID"]) == 10 for s in per_conn)
    assert ticks[0].ltp == 24123.45 and ticks[0].token == "99926000"
    assert feed.last_pong_at is not None
    assert feed.server_errors and feed.server_errors[-1]["code"] == "E1002"
    assert feed.reconnect_count >= 1
    # exponential backoff between reconnects (jitter pinned to 1.0x)
    assert backoffs[:3] == [1.0, 2.0, 4.0]


async def test_feed_waits_without_credentials(settings):
    feed = MarketFeed(
        settings,
        SubscriptionManager(),
        lambda: None,
        lambda t: None,
        connect=lambda *a, **k: pytest.fail("must not connect without a session"),
    )
    feed.start()
    await asyncio.sleep(0.05)
    assert feed.state == FeedState.STOPPED
    await feed.stop()


async def test_apply_sends_diffs_only_when_connected(settings):
    sm = SubscriptionManager()
    feed = MarketFeed(settings, sm, lambda: None, lambda t: None)
    await feed.apply(sm.add("x", "NSE", "1", WsMode.LTP))  # not connected: no error, replayed later
    assert sm.count() == 1


# ------------------------------------------------------------------ production hardening
async def test_no_duplicate_subscribe_requests_on_one_connection(settings):
    """Resubscribe-on-connect racing with a diff must not send the same subscription twice."""
    sm = SubscriptionManager()
    feed = MarketFeed(settings, sm, lambda: None, lambda t: None)
    sent: list = []
    feed._ws = FakeSocket([], sent)
    feed.state = FeedState.CONNECTED
    changes = sm.add("dash", "NSE", "99926000", WsMode.QUOTE)
    await feed._resubscribe_all()  # connect-time replay
    await feed.apply(changes)  # the same change arriving as a diff
    await feed.apply(changes)  # and again
    subs = [json.loads(m) for m in sent]
    assert len(subs) == 1 and subs[0]["action"] == 1
    assert feed.snapshot()["duplicate_requests_skipped"] == 2
    # a mode upgrade is sent (unsubscribe old + subscribe new), an unknown unsubscribe is not
    await feed.apply(sm.add("chain", "NSE", "99926000", WsMode.SNAP_QUOTE))
    assert [json.loads(m)["action"] for m in sent[1:]] == [0, 1]
    await feed.apply(sm.remove_consumer("nobody"))
    assert len(sent) == 3
    # a new connection starts from scratch and replays everything once
    feed._sent = {}
    await feed._resubscribe_all()
    assert len(sent) == 4 and feed.snapshot()["subscriptions_sent"] == 1


def test_stale_detection_for_both_feeds(settings):
    import time

    from app.smartapi.order_ws import OrderUpdateFeed

    feed = MarketFeed(settings, SubscriptionManager(), lambda: None, lambda t: None)
    order = OrderUpdateFeed(settings, lambda: None, lambda m: None)
    for f, connected in ((feed, FeedState.CONNECTED), (order, "CONNECTED")):
        assert f.snapshot()["stale"] is False  # not connected: not "stale", just down
        f.state = connected
        f.last_message_at = time.time() - 5
        assert f.snapshot()["stale"] is False
        f.last_message_at = time.time() - settings.ws_stale_seconds - 1
        assert f.snapshot()["stale"] is True
    assert {"connected_for_s", "last_pong_age_s", "stale"} <= set(order.snapshot())


def test_auto_index_subscriptions_are_configurable(monkeypatch):
    from fastapi.testclient import TestClient

    from app.main import create_app
    from app.services.market_data import DASHBOARD_CONSUMER

    with TestClient(create_app()) as c:
        cont = c.app.state.container
        calls = []

        async def ensure():
            calls.append(1)
            return cont.subs.set_consumer(DASHBOARD_CONSUMER, {("NSE", "99926000"): WsMode.QUOTE})

        monkeypatch.setattr(cont.market, "ensure_dashboard_subscriptions", ensure)
        c.portal.call(cont.sync_index_subscriptions)
        c.portal.call(cont.sync_index_subscriptions)  # second login: idempotent
        assert len(calls) == 2 and cont.subs.count() == 1
        monkeypatch.setattr(cont.settings, "ws_auto_subscribe_indices", False)
        c.portal.call(cont.sync_index_subscriptions)
        assert cont.subs.count() == 0 and len(calls) == 2  # removed, and not re-added
