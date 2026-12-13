"""Level-2 order book built from Coinbase snapshots and absolute-size updates.

Integer state only: prices in ticks of 10^-price_decimals, sizes in units of 10^-size_decimals.
Integrity:
- ``valid`` is False until the first snapshot and after any gap, until the next snapshot;
- a crossed or locked book after a batch (best bid >= best ask) is counted and reported, not hidden.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from sortedcontainers import SortedDict


@dataclass
class Book:
    product: str
    bids: SortedDict = field(default_factory=SortedDict)  # price -> size
    asks: SortedDict = field(default_factory=SortedDict)
    valid: bool = False
    crossed_batches: int = 0
    last_ts_exch_ns: int | None = None
    last_pos: int | None = None

    def apply_snapshot(self, bids, asks, ts_exch_ns: int | None, pos: int) -> None:
        self.bids = SortedDict({p: q for p, q in bids if q > 0})
        self.asks = SortedDict({p: q for p, q in asks if q > 0})
        self.valid = True
        self._after_batch(ts_exch_ns, pos)

    def apply_changes(self, changes, ts_exch_ns: int | None, pos: int) -> None:
        """``changes``: iterable of (side, price, size) with side 'bid' or 'ask'; size 0 removes the level."""
        for side, price, size in changes:
            levels = self.bids if side == "bid" else self.asks
            if size > 0:
                levels[price] = size
            else:
                levels.pop(price, None)
        self._after_batch(ts_exch_ns, pos)

    def invalidate(self, pos: int) -> None:
        self.valid = False
        self.last_pos = pos

    def _after_batch(self, ts_exch_ns, pos) -> None:
        self.last_pos = pos
        if ts_exch_ns is not None:
            self.last_ts_exch_ns = ts_exch_ns
        bb, ba = self.best_bid(), self.best_ask()
        if bb is not None and ba is not None and bb >= ba:
            self.crossed_batches += 1

    def best_bid(self) -> int | None:
        return self.bids.peekitem(-1)[0] if self.bids else None

    def best_ask(self) -> int | None:
        return self.asks.peekitem(0)[0] if self.asks else None

    def top(self, depth: int) -> tuple[list[tuple[int, int]], list[tuple[int, int]]]:
        """Best ``depth`` levels per side, best first."""
        n_b = len(self.bids)
        bids = [self.bids.peekitem(n_b - 1 - i) for i in range(min(depth, n_b))]
        asks = [self.asks.peekitem(i) for i in range(min(depth, len(self.asks)))]
        return bids, asks

    @property
    def crossed(self) -> bool:
        bb, ba = self.best_bid(), self.best_ask()
        return bb is not None and ba is not None and bb >= ba
