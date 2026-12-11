"""Price-time-priority limit order book.

Prices are integer ticks. Each price level is a FIFO queue, so at the same
price the order that arrived first fills first (time priority), and better
prices always fill before worse ones (price priority).

Sides: +1 = buy, -1 = sell.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass

BUY = 1
SELL = -1


@dataclass
class Order:
    id: int
    side: int
    price: int
    qty: int
    owner: str


@dataclass(frozen=True)
class Trade:
    price: int
    qty: int
    aggressor_side: int  # side of the incoming order that took liquidity
    maker_id: int  # id of the resting order that was hit
    maker_owner: str
    taker_owner: str


class OrderBook:
    def __init__(self) -> None:
        self._levels: dict[int, dict[int, deque[Order]]] = {BUY: {}, SELL: {}}
        self._orders: dict[int, Order] = {}
        self._next_id = 1

    # ---- queries -------------------------------------------------------
    def best_bid(self) -> int | None:
        bids = self._levels[BUY]
        return max(bids) if bids else None

    def best_ask(self) -> int | None:
        asks = self._levels[SELL]
        return min(asks) if asks else None

    def depth(self, side: int) -> list[tuple[int, int]]:
        """(price, total qty) per level, best price first."""
        levels = self._levels[side]
        prices = sorted(levels, reverse=(side == BUY))
        return [(p, sum(o.qty for o in levels[p])) for p in prices]

    def orders_at(self, side: int, price: int) -> list[Order]:
        """Resting orders at one level, in queue (time-priority) order."""
        return list(self._levels[side].get(price, ()))

    # ---- order entry ---------------------------------------------------
    def add_limit(self, side: int, price: int, qty: int, owner: str) -> tuple[int | None, list[Trade]]:
        """Add a limit order. Any part that crosses the book trades immediately;
        the rest rests at `price`. Returns (resting order id or None, trades)."""
        _check(side, qty)
        if not isinstance(price, int):
            raise TypeError("price must be an integer number of ticks")
        trades, remaining = self._match(side, qty, owner, limit=price)
        if remaining == 0:
            return None, trades
        order = Order(self._next_id, side, price, remaining, owner)
        self._next_id += 1
        self._levels[side].setdefault(price, deque()).append(order)
        self._orders[order.id] = order
        return order.id, trades

    def market(self, side: int, qty: int, owner: str) -> tuple[list[Trade], int]:
        """Market order: trades against the best prices until filled or the
        opposite side is empty. Unfilled quantity is discarded, never rests.
        Returns (trades, unfilled qty)."""
        _check(side, qty)
        return self._match(side, qty, owner, limit=None)

    def cancel(self, order_id: int) -> bool:
        order = self._orders.pop(order_id, None)
        if order is None:
            return False
        queue = self._levels[order.side][order.price]
        queue.remove(order)
        if not queue:
            del self._levels[order.side][order.price]
        return True

    def cancel_all(self, owner: str) -> int:
        ids = [oid for oid, o in self._orders.items() if o.owner == owner]
        for oid in ids:
            self.cancel(oid)
        return len(ids)

    # ---- matching ------------------------------------------------------
    def _match(self, side: int, qty: int, owner: str, limit: int | None) -> tuple[list[Trade], int]:
        opposite = self._levels[-side]
        trades: list[Trade] = []
        remaining = qty
        while remaining and opposite:
            best = min(opposite) if side == BUY else max(opposite)
            if limit is not None and (best > limit if side == BUY else best < limit):
                break  # the rest of the book is worse than our limit
            queue = opposite[best]
            maker = queue[0]  # front of the queue = earliest order at this price
            fill = min(remaining, maker.qty)
            trades.append(Trade(best, fill, side, maker.id, maker.owner, owner))
            remaining -= fill
            maker.qty -= fill  # a partial fill keeps its place at the front
            if maker.qty == 0:
                queue.popleft()
                del self._orders[maker.id]
                if not queue:
                    del opposite[best]
        return trades, remaining


def _check(side: int, qty: int) -> None:
    if side not in (BUY, SELL):
        raise ValueError("side must be +1 (buy) or -1 (sell)")
    if not isinstance(qty, int) or qty <= 0:
        raise ValueError("qty must be a positive integer")
