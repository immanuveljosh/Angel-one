"""Centralised WebSocket subscription manager.

Consumers (dashboard, option chain, watchlist, depth viewers ...) register interest in
(exch_seg, token, mode). The manager keeps ONE effective subscription per token at the highest
requested mode (docs recommend one mode per token; higher modes are supersets of lower ones),
reference-counts consumers, enforces the 1000-subscription session quota, and produces the
subscribe/unsubscribe diffs the feed connection must send. Duplicate requests are no-ops.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass

from app.smartapi.constants import EXCH_SEG_TO_WS, WsMode


class SubscriptionLimitError(Exception):
    pass


@dataclass(frozen=True, slots=True)
class SubKey:
    exch_seg: str
    token: str


@dataclass(frozen=True, slots=True)
class Change:
    action: str  # "subscribe" | "unsubscribe"
    mode: WsMode
    exch_seg: str
    token: str


class SubscriptionManager:
    def __init__(self, max_subscriptions: int = 1000) -> None:
        self._max = max_subscriptions
        # consumer -> {SubKey: mode}
        self._consumers: dict[str, dict[SubKey, WsMode]] = defaultdict(dict)
        # effective mode currently desired per key
        self._effective: dict[SubKey, WsMode] = {}
        # failure info reported by the server (correlation ids)
        self.failed: dict[SubKey, str] = {}

    # ---------------------------------------------------------------- queries
    def effective(self) -> dict[SubKey, WsMode]:
        return dict(self._effective)

    def count(self) -> int:
        return len(self._effective)

    def consumers_snapshot(self) -> dict[str, int]:
        return {c: len(keys) for c, keys in self._consumers.items() if keys}

    def grouped(self) -> dict[WsMode, dict[int, list[str]]]:
        """Effective subscriptions grouped as mode -> exchangeType -> [tokens] (for resubscribe)."""
        out: dict[WsMode, dict[int, list[str]]] = defaultdict(lambda: defaultdict(list))
        for key, mode in self._effective.items():
            out[mode][int(EXCH_SEG_TO_WS[key.exch_seg])].append(key.token)
        return {m: dict(v) for m, v in out.items()}

    # ---------------------------------------------------------------- mutations
    def _recompute(self, keys: set[SubKey]) -> list[Change]:
        changes: list[Change] = []
        for key in keys:
            wanted = [m[key] for m in self._consumers.values() if key in m]
            new_mode = max(wanted) if wanted else None
            old_mode = self._effective.get(key)
            if new_mode == old_mode:
                continue
            if old_mode is not None:
                changes.append(Change("unsubscribe", old_mode, key.exch_seg, key.token))
                del self._effective[key]
            if new_mode is not None:
                changes.append(Change("subscribe", new_mode, key.exch_seg, key.token))
                self._effective[key] = new_mode
                self.failed.pop(key, None)
        return changes

    def set_consumer(self, consumer: str, items: dict[tuple[str, str], WsMode]) -> list[Change]:
        """Replace a consumer's whole interest set. Returns the diff to apply on the socket."""
        new: dict[SubKey, WsMode] = {}
        for (exch, token), mode in items.items():
            exch = exch.upper()
            if exch not in EXCH_SEG_TO_WS:
                raise ValueError(f"exchange segment {exch} is not supported by WebSocket 2.0")
            new[SubKey(exch, str(token))] = WsMode(mode)
        old = self._consumers.get(consumer, {})
        touched = set(old) | set(new)
        # quota check before mutating
        prospective = set(self._effective)
        others = {k for c, m in self._consumers.items() if c != consumer for k in m}
        prospective = (prospective - (set(old) - others)) | set(new)
        if len(prospective) > self._max:
            raise SubscriptionLimitError(
                f"subscription quota exceeded: {len(prospective)} > {self._max} per WebSocket session"
            )
        if new:
            self._consumers[consumer] = new
        else:
            self._consumers.pop(consumer, None)
        return self._recompute(touched)

    def add(self, consumer: str, exch_seg: str, token: str, mode: WsMode) -> list[Change]:
        current = {(k.exch_seg, k.token): m for k, m in self._consumers.get(consumer, {}).items()}
        current[(exch_seg.upper(), str(token))] = mode
        return self.set_consumer(consumer, current)

    def remove_consumer(self, consumer: str) -> list[Change]:
        return self.set_consumer(consumer, {})

    def mark_failed(self, keys: list[SubKey], reason: str) -> None:
        for k in keys:
            self.failed[k] = reason


def batch_changes(changes: list[Change]) -> list[tuple[str, WsMode, dict[int, list[str]]]]:
    """Group changes into (action, mode, {exchangeType: [tokens]}) request batches.
    Unsubscribes are emitted before subscribes so mode upgrades never double-count quota."""
    groups: dict[tuple[str, WsMode], dict[int, list[str]]] = defaultdict(lambda: defaultdict(list))
    for c in changes:
        groups[(c.action, c.mode)][int(EXCH_SEG_TO_WS[c.exch_seg])].append(c.token)
    ordered = sorted(groups.items(), key=lambda kv: (kv[0][0] != "unsubscribe", kv[0][1]))
    return [(action, mode, dict(tokens)) for (action, mode), tokens in ordered]
