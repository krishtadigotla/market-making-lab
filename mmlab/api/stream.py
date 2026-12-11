"""Builds stream-format v1 frames (see the v2 plan, "Backend → UI stream format v1").

``FrameBuilder`` is pure: events in, frames out. Pacing, sockets and control live in server.py.
Conflation (trailing): a product's book is sent once per ``conflation_ms`` bucket of exchange time
in which it changed, when that product's level2 exchange time moves past the bucket (or on flush()).
Trades are never conflated.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from mmlab.engine.book import Book
from mmlab.feed.events import BookSnapshot, BookUpdate, Event, FeedGap, Heartbeat, Trades
from mmlab.feed.products import from_fixed, scale_for

STREAM_VERSION = 1
BOOK_DEPTH = 25
CONFLATION_MS = 50


def us(ns: int | None) -> int | None:
    return None if ns is None else ns // 1000


@dataclass
class FrameBuilder:
    depth: int = BOOK_DEPTH
    conflation_ms: int = CONFLATION_MS
    books: dict[str, Book] = field(default_factory=dict)
    _bucket: dict[str, int] = field(default_factory=dict)
    _dirty: dict[str, bool] = field(default_factory=dict)
    last_pos: int = -1
    last_ts_exch_ns: int | None = None
    feed: str = "replay"

    def _bucket_of(self, ts_ns: int) -> int:
        return ts_ns // (self.conflation_ms * 1_000_000)

    def book(self, product: str) -> Book:
        if product not in self.books:
            self.books[product] = Book(product)
        return self.books[product]

    def apply(self, ev: Event) -> list[dict]:
        """Update state with one event; return the frames to send now."""
        out: list[dict] = []
        self.last_pos = ev.pos
        ts = getattr(ev, "ts_exch_ns", None)
        if ts is not None and not isinstance(ev, Heartbeat):
            self.last_ts_exch_ns = max(ts, self.last_ts_exch_ns or ts)
        if isinstance(ev, (BookSnapshot, BookUpdate)) and ev.ts_exch_ns is not None:
            out += self._flush_due(ev.product, ev.ts_exch_ns)

        if isinstance(ev, BookSnapshot):
            self.book(ev.product).apply_snapshot(ev.bids, ev.asks, ev.ts_exch_ns, ev.pos)
            if self.feed == "gap":
                self.feed = "replay"
                out.append(self.status_frame())
            self._mark(ev.product, ev.ts_exch_ns)
        elif isinstance(ev, BookUpdate):
            b = self.book(ev.product)
            b.apply_changes(ev.changes, ev.ts_exch_ns, ev.pos)
            if b.valid:  # updates between a gap and its snapshot change nothing visible
                self._mark(ev.product, ev.ts_exch_ns)
        elif isinstance(ev, Trades):
            sc = scale_for(ev.product)
            out.append({
                "v": STREAM_VERSION, "type": "trades", "product": ev.product, "release_pos": ev.pos,
                "ts_exch_us": us(ev.ts_exch_ns),
                "trades": [
                    {"id": t.trade_id, "ts_exch_us": us(t.ts_exch_ns), "price": sc.price_str(t.price),
                     "size": sc.size_str(t.size), "aggressor": t.aggressor}
                    for t in ev.trades
                ],
            })
        elif isinstance(ev, FeedGap):
            for b in self.books.values():
                b.invalidate(ev.pos)
            self._dirty.clear()
            out.append({"v": STREAM_VERSION, "type": "gap", "release_pos": ev.pos,
                        "ts_exch_us": us(self.last_ts_exch_ns), "reason": ev.reason})
            self.feed = "gap"
            out.append(self.status_frame())
        elif isinstance(ev, Heartbeat):
            pass
        return out

    def _mark(self, product: str, ts_ns: int | None) -> None:
        self._dirty[product] = True
        if ts_ns is not None:
            self._bucket[product] = self._bucket_of(ts_ns)

    def _flush_due(self, product: str, ts_ns: int) -> list[dict]:
        """Send a changed book once its bucket has closed. Only that product's own level2 events
        close a bucket: their exchange times are monotonic, while heartbeat (send-time) stamps run
        ahead and trade stamps run behind."""
        if self._dirty.get(product) and self._bucket.get(product, self._bucket_of(ts_ns)) < self._bucket_of(ts_ns):
            return [self.book_frame(product)]
        return []

    def flush(self) -> list[dict]:
        out = [self.book_frame(p) for p, d in self._dirty.items() if d]
        self._dirty.clear()
        return out

    def book_frame(self, product: str) -> dict:
        b = self.book(product)
        sc = scale_for(product)
        self._dirty[product] = False
        bids, asks = b.top(self.depth) if b.valid else ([], [])
        bb, ba = (b.best_bid(), b.best_ask()) if b.valid else (None, None)
        both = bb is not None and ba is not None
        return {
            "v": STREAM_VERSION, "type": "book", "product": product, "release_pos": self.last_pos,
            "ts_exch_us": us(b.last_ts_exch_ns),
            "bids": [[sc.price_str(p), sc.size_str(q)] for p, q in bids],
            "asks": [[sc.price_str(p), sc.size_str(q)] for p, q in asks],
            "best_bid": sc.price_str(bb) if bb is not None else None,
            "best_ask": sc.price_str(ba) if ba is not None else None,
            # mid = (bid + ask) / 2 exactly: one extra decimal place
            "mid": from_fixed((bb + ba) * 5, sc.price_decimals + 1) if both else None,
            "spread": sc.price_str(ba - bb) if both and ba >= bb else (None if not both else "-" + sc.price_str(bb - ba)),
            "valid": b.valid,
        }

    def status_frame(self, *, playing: bool = True, speed: float = 1.0, progress: float | None = None,
                     latency_ms: float | None = None) -> dict:
        return {
            "v": STREAM_VERSION, "type": "status", "feed": self.feed, "ts_exch_us": us(self.last_ts_exch_ns),
            "release_pos": self.last_pos, "latency_ms": latency_ms, "playing": playing, "speed": speed,
            "progress": progress,
        }


def error_frame(code: str, message: str, fix: str) -> dict:
    return {"v": STREAM_VERSION, "type": "error", "code": code, "message": message, "fix": fix}
