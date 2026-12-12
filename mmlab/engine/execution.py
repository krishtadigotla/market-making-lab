"""Paper execution against a real level-2 book: latency, three queue models, fees.

Plan sections implemented here: "Fill model", "Trade / size-drop reconciliation", "Three queue
models, one band", "Latency resolution" (matching tolerance + late-match undo).

Everything is integer: prices in ticks, sizes in units (see products.py), simulated time in
exchange-time nanoseconds. The engine never places a real order.

Rules, in one place:
- **Latency.** An order sent at simulated time t goes live at t + order latency; a cancel sent at
  t takes effect at t + cancel latency, and the order can still fill until then ("cancelling").
  Simulated time is the largest exchange timestamp released so far.
- **Joining.** A live order joins at the back of the visible size at its price (our size is never
  added to the visible level). Post-only: an order that would cross when it goes live is
  rejected.
- **Trades.** A trade at our price advances the queue ahead first; size beyond it fills us
  (partial fills allowed). A trade printing beyond our price fills our remaining size fully.
  A sell-aggressor trade consumes bids, a buy-aggressor trade consumes asks. An order fills from
  a trade only if the trade's exchange time is at or after the order went live.
- **Size drops.** A level-2 size drop at a price is first netted against trade size printed at
  that price within the matching tolerance (exchange time); only the remainder is an unmatched
  drop, i.e. a cancel of unknown position:
    pessimistic   - behind us (queue ahead only clamps to the new visible size);
    probabilistic - ahead of us in proportion queue_ahead / level size (primary model);
    optimistic    - ahead of us.
- **Late match.** A trade arriving after its drop was already treated as a cancel undoes each
  model's queue effect of that drop for the matched size, then applies as a normal trade; queue
  ahead ends where in-order processing would have put it. Fills already made stand.
- **Shadow copies.** Every order exists in all three models with its own remaining size and
  queue ahead. A model's copy ends when it is filled, cancelled, or when the primary copy ends
  (the bot's decisions follow the primary, plan "Which model drives the bot").
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field

from .book import Book

MODELS = ("probabilistic", "pessimistic", "optimistic")
PRIMARY = "probabilistic"
MATCH_TOLERANCE_NS = 100_000_000  # first-recording finding: trade/level2 lag p90 81 ms


@dataclass
class Order:
    order_id: int
    product: str
    side: str  # 'buy' | 'sell'
    price: int
    size: int
    sent_ns: int
    live_ns: int
    state: str = "pending"  # pending | live | cancelling | done
    cancel_ns: int | None = None
    end_reason: str | None = None  # filled | cancelled | pulled | rejected
    remaining: dict[str, int] = field(default_factory=dict)
    queue_ahead: dict[str, int | None] = field(default_factory=dict)
    active: dict[str, bool] = field(default_factory=dict)  # per model: still able to fill

    @property
    def book_side(self) -> str:
        return "bid" if self.side == "buy" else "ask"


@dataclass(frozen=True)
class Fill:
    fill_id: int
    model: str
    product: str
    order_id: int
    side: str  # 'buy' | 'sell' (ours)
    price: int
    size: int
    ts_exch_ns: int
    pos: int
    cause: str  # 'at_price' | 'trade_through'
    trade_id: str
    trade_size: int  # size of the market trade that filled us (markout grouping)
    mid2: int | None  # best bid + best ask at the fill (mid in half-ticks), None if one-sided
    queue_ahead_before: dict


@dataclass
class _Debit:
    ts_ns: int
    size: int  # unmatched drop size still open to a late match
    orig: int
    reductions: dict  # (order_id, model) -> queue reduction applied


class ExecutionEngine:
    """Paper orders for one product against that product's real book."""

    def __init__(self, product: str, order_latency_ns: int, cancel_latency_ns: int,
                 match_tolerance_ns: int = MATCH_TOLERANCE_NS):
        self.product = product
        self.book = Book(product)
        self.order_latency_ns = order_latency_ns
        self.cancel_latency_ns = cancel_latency_ns
        self.tol = match_tolerance_ns
        self.now_ns = 0
        self.pos = 0
        self.orders: dict[int, Order] = {}  # not yet done
        self.done: list[Order] = []
        self.rejects = 0
        self._next_order = 1
        self._next_fill = 1
        self._credits: dict[tuple[str, int], deque] = {}  # (book side, price) -> [ts, size]
        self._debits: dict[tuple[str, int], deque] = {}
        self.changed = False  # our orders or their queue positions changed since last checked
        # calibration counters (study/calibration.py), size units, summed over our resting orders
        self.stats = {"drops_at_ours": 0, "unmatched": 0, "matched": 0, "late_matched": 0,
                      **{f"ahead_{m}": 0 for m in MODELS}}

    # ---- clock -------------------------------------------------------------------------
    def advance(self, ts_ns: int | None, pos: int | None = None) -> None:
        if pos is not None:
            self.pos = pos
        if ts_ns is not None and ts_ns > self.now_ns:
            self.now_ns = ts_ns
        for o in list(self.orders.values()):
            # an order cancelled before it reached the exchange still rests from live_ns until
            # its cancel lands (cancel_ns >= live_ns when both latencies are equal)
            if o.queue_ahead[PRIMARY] is None and o.live_ns <= self.now_ns and o.state in ("pending", "cancelling"):
                self._go_live(o)
            if o.state == "cancelling" and o.cancel_ns <= self.now_ns:
                self._end(o, "cancelled")

    def _go_live(self, o: Order) -> None:
        bb, ba = self.book.best_bid(), self.book.best_ask()
        crosses = (o.side == "buy" and ba is not None and o.price >= ba) or \
                  (o.side == "sell" and bb is not None and o.price <= bb)
        if crosses or not self.book.valid:
            self.rejects += 1
            self._end(o, "rejected")
            return
        levels = self.book.bids if o.side == "buy" else self.book.asks
        visible = levels.get(o.price, 0)
        if o.state == "pending":
            o.state = "live"
        for m in MODELS:
            o.queue_ahead[m] = visible
        self.changed = True

    def _end(self, o: Order, reason: str) -> None:
        o.state = "done"
        o.end_reason = reason
        for m in MODELS:
            o.active[m] = False
        self.orders.pop(o.order_id, None)
        self.done.append(o)
        self.changed = True

    # ---- orders ------------------------------------------------------------------------
    def place(self, side: str, price: int, size: int) -> Order:
        o = Order(self._next_order, self.product, side, price, size, self.now_ns,
                  self.now_ns + self.order_latency_ns)
        self._next_order += 1
        for m in MODELS:
            o.remaining[m] = size
            o.queue_ahead[m] = None
            o.active[m] = True
        self.orders[o.order_id] = o
        self.changed = True
        if self.order_latency_ns == 0:
            self.advance(None)
        return o

    def cancel(self, o: Order) -> None:
        if o.state in ("pending", "live"):
            o.state = "cancelling"
            o.cancel_ns = self.now_ns + self.cancel_latency_ns
            self.changed = True
            if self.cancel_latency_ns == 0:
                self.advance(None)

    def pull_all(self) -> None:
        """Instant removal (feed gap: the book is unknown, so this is the labelled exception)."""
        for o in list(self.orders.values()):
            self._end(o, "pulled")

    def open_orders(self, side: str | None = None) -> list[Order]:
        return [o for o in self.orders.values() if side is None or o.side == side]

    # ---- market events -----------------------------------------------------------------
    def on_snapshot(self, ev) -> None:
        self.advance(ev.ts_exch_ns, ev.pos)
        self.book.apply_snapshot(ev.bids, ev.asks, ev.ts_exch_ns, ev.pos)
        self._credits.clear()
        self._debits.clear()

    def on_gap(self, ev) -> None:
        self.pos = ev.pos
        self.book.invalidate(ev.pos)
        self.pull_all()
        self._credits.clear()
        self._debits.clear()

    def on_update(self, ev) -> None:
        self.advance(ev.ts_exch_ns, ev.pos)
        self._prune()
        for side, price, new in ev.changes:
            levels = self.book.bids if side == "bid" else self.book.asks
            old = levels.get(price, 0)
            if new < old:
                self._on_drop(side, price, old, new, ev.ts_exch_ns)
        self.book.apply_changes(ev.changes, ev.ts_exch_ns, ev.pos)

    def _ours_at(self, book_side: str, price: int) -> list[Order]:
        return [o for o in self.orders.values()
                if o.book_side == book_side and o.price == price and o.state in ("live", "cancelling")]

    def _on_drop(self, side: str, price: int, old: int, new: int, ts_ns: int) -> None:
        drop = old - new
        matched = 0
        q = self._credits.get((side, price))
        while q and drop - matched > 0:
            c = q[0]
            if abs(c[0] - ts_ns) > self.tol:
                q.popleft()
                continue
            take = min(c[1], drop - matched)
            c[1] -= take
            matched += take
            if c[1] == 0:
                q.popleft()
        unmatched = drop - matched
        ours = self._ours_at(side, price)
        if not ours:
            return
        for o in ours:
            if o.active[PRIMARY]:
                self.stats["drops_at_ours"] += 1
                self.stats["unmatched"] += unmatched
                self.stats["matched"] += matched
        level_before = old - matched  # the trade part was already applied to queue ahead
        reductions = {}
        for o in ours:
            for m in MODELS:
                qa = o.queue_ahead[m]
                if not o.active[m] or qa is None:
                    continue
                if unmatched > 0 and m == "optimistic":
                    cut = min(qa, unmatched)
                elif unmatched > 0 and m == "probabilistic" and level_before > 0:
                    cut = min(qa, unmatched, unmatched * qa // level_before)
                else:
                    cut = 0
                cut = max(cut, qa - new)  # every model: queue ahead never exceeds the visible size
                if o.active[PRIMARY] and all(o.active[x] for x in MODELS):
                    self.stats[f"ahead_{m}"] += min(cut, unmatched)
                if cut > 0:
                    o.queue_ahead[m] = qa - cut
                    reductions[(o.order_id, m)] = cut
                    self.changed = True
        if unmatched > 0:
            self._debits.setdefault((side, price), deque()).append(_Debit(ts_ns, unmatched, unmatched, reductions))

    def on_trades(self, ev) -> list[Fill]:
        fills: list[Fill] = []
        self.pos = ev.pos
        for t in ev.trades:
            self.advance(t.ts_exch_ns)
            fills += self._on_trade(t)
        return fills

    def _on_trade(self, t) -> list[Fill]:
        side = "bid" if t.aggressor == "sell" else "ask"
        # late match: this trade explains a drop already treated as a cancel
        late = 0
        q = self._debits.get((side, t.price))
        while q and t.size - late > 0:
            d = q[0]
            if abs(d.ts_ns - t.ts_exch_ns) > self.tol:
                q.popleft()
                continue
            take = min(d.size, t.size - late)
            self.stats["late_matched"] += take
            for key, cut in d.reductions.items():
                oid, m = key
                # the cut that stays is rounded up, so the models keep their order
                stays = -(-cut * (d.size - take) // d.size)
                o = self.orders.get(oid)
                if o is not None and o.active[m] and o.queue_ahead[m] is not None:
                    o.queue_ahead[m] += cut - stays
                d.reductions[key] = stays
            d.size -= take
            late += take
            if d.size == 0:
                q.popleft()
        if t.size - late > 0:
            self._credits.setdefault((side, t.price), deque()).append([t.ts_exch_ns, t.size - late])

        fills: list[Fill] = []
        our_side = "buy" if side == "bid" else "sell"
        for o in list(self.orders.values()):
            if o.side != our_side or o.state not in ("live", "cancelling") or t.ts_exch_ns < o.live_ns:
                continue
            through = (o.price > t.price) if our_side == "buy" else (o.price < t.price)
            if not through and o.price != t.price:
                continue
            before = dict(o.queue_ahead)
            for m in MODELS:
                if not o.active[m]:
                    continue
                if through:
                    size = o.remaining[m]
                    o.queue_ahead[m] = 0
                else:
                    qa = o.queue_ahead[m]
                    size = min(o.remaining[m], max(0, t.size - qa))
                    o.queue_ahead[m] = max(0, qa - t.size)
                self.changed = True
                if size > 0:
                    o.remaining[m] -= size
                    if o.remaining[m] == 0:
                        o.active[m] = False
                    fills.append(self._fill(m, o, size, t, "trade_through" if through else "at_price", before))
            if not o.active[PRIMARY]:
                self._end(o, "filled")
        return fills

    def _fill(self, model, o, size, t, cause, before) -> Fill:
        bb, ba = self.book.best_bid(), self.book.best_ask()
        f = Fill(self._next_fill, model, self.product, o.order_id, o.side, o.price, size,
                 t.ts_exch_ns, self.pos, cause, t.trade_id, t.size,
                 bb + ba if bb is not None and ba is not None else None, before)
        self._next_fill += 1
        return f

    def _prune(self) -> None:
        cutoff = self.now_ns - 2 * self.tol
        for store in (self._credits, self._debits):
            for k in [k for k, q in store.items() if not q or (q[-1][0] if isinstance(q[-1], list) else q[-1].ts_ns) < cutoff]:
                del store[k]
