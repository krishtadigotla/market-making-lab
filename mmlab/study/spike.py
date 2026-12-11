"""Feasibility spike (plan Next Steps 2): is BTC-USD's latency-vs-PnL curve worth headlining?

Deliberately crude and pessimistic. It runs on a real recording and is NOT the execution sim:
- We quote one lot at the best bid and the best ask. When the touch moves, we decide a new
  price at that event's exchange time, and the order rests from decision + latency onward.
  Until then the old quote, if any, still rests (a stale quote is exactly what latency costs).
- **Fill on trade-through only:** a resting bid fills only when a sell-aggressor trade prints
  strictly below our price (an ask: buy-aggressor strictly above). Trades *at* our price never
  fill us, so queue position never has to be modelled. This is the pessimistic queue bound.
- The position is capped at ±``max_pos`` lots; at the cap we stop quoting that side.
- PnL per fill is the markout: side × (mid at fill time + h − fill price), for h in HORIZONS.
  Fees are not subtracted. The output reports the breakeven maker fee, i.e. the mean 5 s
  markout in bps.

Also reported, from the tape alone: touch queue depth vs traded size per second, and the
trade-through rate (share of trades that print strictly beyond the touch at their arrival).
"""
from __future__ import annotations

import bisect
from dataclasses import dataclass, field
from pathlib import Path

from mmlab.engine.book import Book
from mmlab.feed.events import BookSnapshot, BookUpdate, FeedGap, Trades, replay_events
from mmlab.feed.products import scale_for

HORIZONS_S = (1, 5, 30)


@dataclass
class Quote:
    price: int
    live_from_ns: int


@dataclass
class SideState:
    resting: Quote | None = None      # the order that is live (or will be, from live_from_ns)
    pending: Quote | None = None      # replacement in flight


@dataclass
class SpikeResult:
    latency_ms: float
    fills: list[tuple[int, int, int]] = field(default_factory=list)  # (ts_ns, side ±1, price)
    markout_bps: dict[int, float | None] = field(default_factory=dict)
    markout_ci95_bps: dict[int, tuple[float, float] | None] = field(default_factory=dict)
    fills_per_min: float = 0.0
    breakeven_maker_fee_bps: float | None = None


def _mid_series(session: Path):
    ts, mids = [], []
    b = Book("BTC-USD")
    for ev in replay_events(session):
        if isinstance(ev, BookSnapshot):
            b = Book(ev.product)
            b.apply_snapshot(ev.bids, ev.asks, ev.ts_exch_ns, ev.pos)
        elif isinstance(ev, BookUpdate):
            b.apply_changes(ev.changes, ev.ts_exch_ns, ev.pos)
        elif isinstance(ev, FeedGap):
            b.invalidate(ev.pos)
            continue
        else:
            continue
        bb, ba = b.best_bid(), b.best_ask()
        if b.valid and bb is not None and ba is not None and ev.ts_exch_ns is not None:
            ts.append(ev.ts_exch_ns)
            mids.append((bb + ba) / 2)
    return ts, mids


def _mid_at(ts, mids, t):
    i = bisect.bisect_right(ts, t) - 1
    return mids[i] if i >= 0 else None


def block_bootstrap_ci(samples: list[tuple[int, float]], block_ns: int = 60_000_000_000,
                       n_boot: int = 2000, seed: int = 0) -> tuple[float, float] | None:
    """95% CI of the mean of (ts_ns, value) samples, resampling whole 1-minute blocks so that
    serial correlation inside a minute is kept. Deterministic for a given seed."""
    import random

    blocks: dict[int, list[float]] = {}
    for t, v in samples:
        blocks.setdefault(t // block_ns, []).append(v)
    groups = list(blocks.values())
    if len(groups) < 2:
        return None
    rng = random.Random(seed)
    means = []
    for _ in range(n_boot):
        pick = [groups[rng.randrange(len(groups))] for _ in groups]
        n = sum(len(g) for g in pick)
        means.append(sum(sum(g) for g in pick) / n)
    means.sort()
    return round(means[int(0.025 * n_boot)], 4), round(means[int(0.975 * n_boot) - 1], 4)


def run(session: str | Path, latency_ms: float, max_pos: int = 5) -> SpikeResult:
    session = Path(session)
    lat = int(latency_ms * 1e6)
    book = None
    sides = {+1: SideState(), -1: SideState()}  # +1 bid, -1 ask
    pos = 0
    res = SpikeResult(latency_ms)
    first_ts = last_ts = None

    def promote(st: SideState, now: int) -> None:
        if st.pending is not None and st.pending.live_from_ns <= now:
            st.resting, st.pending = st.pending, None

    for ev in replay_events(session):
        if isinstance(ev, FeedGap):
            if book is not None:
                book.invalidate(ev.pos)
            for st in sides.values():
                st.resting = st.pending = None  # pulled on a gap
            continue
        if isinstance(ev, BookSnapshot):
            book = Book(ev.product)
            book.apply_snapshot(ev.bids, ev.asks, ev.ts_exch_ns, ev.pos)
        elif isinstance(ev, BookUpdate) and book is not None:
            book.apply_changes(ev.changes, ev.ts_exch_ns, ev.pos)
        elif isinstance(ev, Trades) and book is not None and book.valid:
            for t in ev.trades:
                for side, st in sides.items():
                    promote(st, t.ts_exch_ns)
                    q = st.resting
                    if q is None or q.live_from_ns > t.ts_exch_ns:
                        continue
                    through = (side == +1 and t.aggressor == "sell" and t.price < q.price) or (
                        side == -1 and t.aggressor == "buy" and t.price > q.price
                    )
                    if through and abs(pos + side) <= max_pos:
                        res.fills.append((t.ts_exch_ns, side, q.price))
                        pos += side
                        st.resting = None  # one lot per order; requoted on the next book event
            continue
        else:
            continue

        if not book.valid or ev.ts_exch_ns is None:
            continue
        now = ev.ts_exch_ns
        first_ts = first_ts if first_ts is not None else now
        last_ts = now
        targets = {+1: book.best_bid(), -1: book.best_ask()}
        for side, st in sides.items():
            promote(st, now)
            want = targets[side]
            if want is None or abs(pos + side) > max_pos:
                st.pending = None
                continue
            current = st.pending or st.resting
            if current is None or current.price != want:
                st.pending = Quote(want, now + lat)

    ts, mids = _mid_series(session)
    minutes = ((last_ts or 0) - (first_ts or 0)) / 6e10
    res.fills_per_min = round(len(res.fills) / minutes, 3) if minutes > 0 else 0.0
    for h in HORIZONS_S:
        vals = []
        for t, side, price in res.fills:
            m = _mid_at(ts, mids, t + h * 1_000_000_000)
            if m is not None and t + h * 1_000_000_000 <= ts[-1]:
                vals.append((t, side * (m - price) / price * 1e4))
        res.markout_bps[h] = round(sum(v for _, v in vals) / len(vals), 4) if vals else None
        res.markout_ci95_bps[h] = block_bootstrap_ci(vals)
    res.breakeven_maker_fee_bps = res.markout_bps.get(5)
    return res


def tape_stats(session: str | Path) -> dict:
    """Touch depth vs traded size per second, and how often trades print through the touch."""
    session = Path(session)
    book = None
    touch_samples = []  # (best_bid_size, best_ask_size) after each book batch
    traded = 0
    through = 0
    n_trades = 0
    first = last = None
    product = None
    for ev in replay_events(session):
        if isinstance(ev, BookSnapshot):
            book = Book(ev.product)
            product = ev.product
            book.apply_snapshot(ev.bids, ev.asks, ev.ts_exch_ns, ev.pos)
        elif isinstance(ev, BookUpdate) and book is not None:
            book.apply_changes(ev.changes, ev.ts_exch_ns, ev.pos)
        elif isinstance(ev, FeedGap) and book is not None:
            book.invalidate(ev.pos)
            continue
        elif isinstance(ev, Trades) and book is not None and book.valid:
            bb, ba = book.best_bid(), book.best_ask()
            for t in ev.trades:
                n_trades += 1
                traded += t.size
                if (t.aggressor == "sell" and bb is not None and t.price < bb) or (
                    t.aggressor == "buy" and ba is not None and t.price > ba
                ):
                    through += 1
            continue
        else:
            continue
        if book.valid and ev.ts_exch_ns is not None:
            first = first if first is not None else ev.ts_exch_ns
            last = ev.ts_exch_ns
            bb, ba = book.best_bid(), book.best_ask()
            if bb is not None and ba is not None:
                touch_samples.append((book.bids[bb], book.asks[ba]))
    sc = scale_for(product or "BTC-USD")
    secs = ((last or 0) - (first or 0)) / 1e9
    unit = 10**sc.size_decimals
    med = lambda xs: sorted(xs)[len(xs) // 2] / unit if xs else None
    return {
        "seconds": round(secs, 1),
        "trades": n_trades,
        "traded_per_s": round(traded / unit / secs, 6) if secs > 0 else None,
        "touch_bid_size_median": med([b for b, _ in touch_samples]),
        "touch_ask_size_median": med([a for _, a in touch_samples]),
        "trade_through_share": round(through / n_trades, 4) if n_trades else None,
    }
