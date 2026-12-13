"""Typed market events, shared by the replay and (later) live event sources.

Release order: in the sequence_num design (first-recording finding: sequence_num spans all
channels by exactly 1 per connection, one connection per symbol), events are released in
arrival order. A replay therefore releases records in recorded ``pos`` order, and
``release_pos`` is that ``pos``. Nothing is re-sorted.

Conversions done here, once:
- prices and sizes become exact integers (see products.py);
- Coinbase's trade ``side`` is the *maker* side (measured), so ``aggressor`` is its opposite;
- a ``market_trades`` message lists trades newest first, so trades are reordered by trade id;
- the ``market_trades`` snapshot (trades from before the subscription) is skipped, because
  those trades happened before the session started.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator, Union

from .coinbase import parse_ts_ns
from .products import scale_for
from .session import iter_records


@dataclass(frozen=True)
class BookSnapshot:
    pos: int
    recv_ns: int
    product: str
    ts_exch_ns: int | None
    bids: tuple[tuple[int, int], ...]
    asks: tuple[tuple[int, int], ...]


@dataclass(frozen=True)
class BookUpdate:
    pos: int
    recv_ns: int
    product: str
    ts_exch_ns: int
    changes: tuple[tuple[str, int, int], ...]  # (side 'bid'|'ask', price, size)


@dataclass(frozen=True)
class Trade:
    trade_id: str
    ts_exch_ns: int
    price: int
    size: int
    aggressor: str  # 'buy' | 'sell'


@dataclass(frozen=True)
class Trades:
    pos: int
    recv_ns: int
    product: str
    ts_exch_ns: int
    trades: tuple[Trade, ...]


@dataclass(frozen=True)
class Heartbeat:
    pos: int
    recv_ns: int
    ts_exch_ns: int | None


@dataclass(frozen=True)
class FeedGap:
    """Sequence gap, disconnect or a new connection: every book is invalid until its next snapshot."""
    pos: int
    recv_ns: int
    reason: str


@dataclass(frozen=True)
class Control:
    """A recorded user control (live mode: kill / resume), replayed at the same release position."""
    pos: int
    recv_ns: int
    action: str


Event = Union[BookSnapshot, BookUpdate, Trades, Heartbeat, FeedGap, Control]

_SIDE = {"bid": "bid", "offer": "ask", "ask": "ask"}
_AGGRESSOR = {"BUY": "sell", "SELL": "buy"}  # maker side -> aggressor


def _trade_key(t: dict):
    tid = t["trade_id"]
    return (0, int(tid)) if tid.isdigit() else (1, tid)


def events_from_message(pos: int, recv_ns: int, msg: dict) -> Iterator[Event]:
    ch = msg.get("channel")
    if ch == "heartbeats":
        ts = msg.get("timestamp")
        yield Heartbeat(pos, recv_ns, parse_ts_ns(ts) if isinstance(ts, str) else None)
        return
    for ev in msg.get("events", []):
        if ch == "l2_data":
            product = ev["product_id"]
            sc = scale_for(product)
            ups = ev.get("updates", [])
            parsed = tuple((_SIDE[u["side"]], sc.price(u["price_level"]), sc.size(u["new_quantity"])) for u in ups)
            ts = max((parse_ts_ns(u["event_time"]) for u in ups), default=None)
            if ev.get("type") == "snapshot":
                yield BookSnapshot(
                    pos, recv_ns, product, ts,
                    tuple((p, q) for s, p, q in parsed if s == "bid"),
                    tuple((p, q) for s, p, q in parsed if s == "ask"),
                )
            elif parsed:
                yield BookUpdate(pos, recv_ns, product, ts, parsed)
        elif ch == "market_trades" and ev.get("type") == "update":
            by_product: dict[str, list[Trade]] = {}
            for t in sorted(ev.get("trades", []), key=_trade_key):
                sc = scale_for(t["product_id"])
                by_product.setdefault(t["product_id"], []).append(
                    Trade(t["trade_id"], parse_ts_ns(t["time"]), sc.price(t["price"]), sc.size(t["size"]), _AGGRESSOR[t["side"]])
                )
            for product, trades in by_product.items():
                yield Trades(pos, recv_ns, product, max(t.ts_exch_ns for t in trades), tuple(trades))


def events_from_record(rec: dict) -> Iterator[Event]:
    """Events of one session record (live and replay share this, so they release the same events)."""
    pos = rec["pos"]
    if "marker" in rec:
        m = rec["marker"]
        if m == "gap":
            yield FeedGap(pos, rec["recv_ns"], f"sequence gap: expected {rec['expected']}, got {rec['got']}")
        elif m == "disconnect":
            yield FeedGap(pos, rec["recv_ns"], f"disconnect: {rec.get('reason', '')}")
        elif m == "connect" and rec["conn"] > 0:
            yield FeedGap(pos, rec["recv_ns"], "reconnect: waiting for snapshot")
        elif m == "control":
            yield Control(pos, rec["recv_ns"], rec["action"])
        return
    yield from events_from_message(pos, rec["recv_ns"], json.loads(rec["raw"]))


def replay_events(session: str | Path, start_pos: int = 0) -> Iterator[Event]:
    """All events of a recorded session in release order, starting at record ``start_pos``."""
    for rec in iter_records(session, start_pos):
        yield from events_from_record(rec)
