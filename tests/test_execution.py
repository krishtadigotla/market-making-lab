"""Execution sim invariants, on the real committed recordings (BTC 2 min, ETH 5 min).

Where a test needs an event the recordings do not happen to contain at the right moment (a
feed gap, a trade arriving after its level-2 drop), it is built from real events of the same
recording: a real trade, a drop of exactly that trade's size, the real book at that moment.
"""
import copy
from dataclasses import replace
from fractions import Fraction
from pathlib import Path

import pytest

from mmlab.engine.bot import Desk, load_fee_table, load_params, run_session
from mmlab.engine.execution import MODELS, PRIMARY, ExecutionEngine
from mmlab.feed.events import BookSnapshot, BookUpdate, FeedGap, Trades, replay_events

ROOT = Path(__file__).resolve().parents[1]
BTC = ROOT / "fixtures" / "sessions" / "btc-usd-2m"
ETH = ROOT / "fixtures" / "sessions" / "eth-usd-5m"
SESSIONS = [BTC, ETH]


def product_of(session):
    import json
    return json.loads((session / "meta.json").read_text())["products"][0]


def desk_for(session, **overrides):
    p = product_of(session)
    return Desk({p: load_params(p, overrides)}, load_fee_table(session)), p


@pytest.mark.parametrize("session", SESSIONS, ids=["btc", "eth"])
def test_queue_ahead_and_remaining_are_ordered_across_models(session):
    """optimistic <= probabilistic <= pessimistic, for every live order after every event."""
    desk, p = desk_for(session)
    checked = 0
    for ev in replay_events(session):
        desk.on_event(ev)
        for o in desk.products[p].engine.open_orders():
            if o.queue_ahead[PRIMARY] is None:  # not at the exchange yet
                continue
            qa = o.queue_ahead
            if all(o.active.values()):
                assert qa["optimistic"] <= qa["probabilistic"] <= qa["pessimistic"], (ev.pos, qa)
            r = o.remaining
            assert r["optimistic"] <= r["probabilistic"] <= r["pessimistic"], (ev.pos, r)
            checked += 1
    assert checked > 1000


@pytest.mark.parametrize("session", SESSIONS, ids=["btc", "eth"])
def test_primary_inventory_never_exceeds_max_position(session):
    desk, p = desk_for(session)
    st = desk.products[p]
    for ev in replay_events(session):
        desk.on_event(ev)
        assert abs(st.ledgers[PRIMARY].inv) <= st.params.max_position


def test_tight_limit_binds_and_holds():
    desk, p = desk_for(BTC, max_position="0.002")
    st = desk.products[p]
    for ev in replay_events(BTC):
        desk.on_event(ev)
        assert abs(st.ledgers[PRIMARY].inv) <= st.params.max_position
    assert any(a.code == "LIMIT" for a in desk.alerts)


@pytest.mark.parametrize("session", SESSIONS, ids=["btc", "eth"])
def test_fills_respect_latency_and_side(session):
    r = run_session(session)
    st = next(iter(r.desk.products.values()))
    orders = {o.order_id: o for o in st.engine.done + list(st.engine.orders.values())}
    assert r.desk.fills
    for f in r.desk.fills:
        o = orders[f.order_id]
        assert f.ts_exch_ns >= o.live_ns >= o.sent_ns + st.params.order_latency_ns
        assert f.price == o.price and f.side == o.side
        assert o.cancel_ns is None or f.ts_exch_ns <= o.cancel_ns


@pytest.mark.parametrize("session", SESSIONS, ids=["btc", "eth"])
def test_runs_are_deterministic(session):
    a, b = run_session(session), run_session(session)
    assert [(f.model, f.order_id, f.size, f.ts_exch_ns) for f in a.desk.fills] == \
           [(f.model, f.order_id, f.size, f.ts_exch_ns) for f in b.desk.fills]


@pytest.mark.parametrize("session", SESSIONS, ids=["btc", "eth"])
def test_ledger_identities_are_exact(session):
    r = run_session(session)
    st = next(iter(r.desk.products.values()))
    mid2 = st.mids[-1][1]
    for m in MODELS:
        L = st.ledgers[m]
        fills = [f for f in r.desk.fills if f.model == m]
        assert L.fills == len(fills)
        assert L.inv == sum((1 if f.side == "buy" else -1) * f.size for f in fills)
        assert L.realized + L.unrealized(mid2) == L.gross(mid2)  # exact (Fractions)
        for tier, rate in r.desk.rates.items():
            assert L.fees[tier] == sum(f.price * f.size for f in fills) * rate
            assert L.total(tier, mid2) == L.gross(mid2) - L.fees[tier]


def test_retail_fees_from_the_stored_table():
    r = run_session(ETH)
    assert r.desk.rates == {"retail": Fraction(50, 10_000), "top": Fraction(0)}


def test_kill_cancels_with_latency_and_stops_quoting():
    events = list(replay_events(ETH))
    kill_pos = events[len(events) // 2].pos
    r = run_session(ETH, controls=[(kill_pos, {"action": "kill"})])
    d = r.desk
    st = d.products["ETH-USD"]
    assert d.kill["engaged"] and d.kill["by"] == "user"
    kill_ns = d.kill["since_ns"]
    assert not st.engine.open_orders()
    for o in st.engine.done:
        assert o.sent_ns <= kill_ns  # nothing new after the kill
    late = [f for f in d.fills if f.ts_exch_ns > kill_ns]
    assert all(f.ts_exch_ns <= kill_ns + st.params.cancel_latency_ns for f in late)
    assert [a.code for a in d.alerts if a.level == "halt"] == ["KILL"]


def test_resume_requires_kill_and_restarts_quoting():
    events = list(replay_events(ETH))
    k, res = events[len(events) // 3].pos, events[len(events) // 2].pos
    r = run_session(ETH, controls=[(k, {"action": "kill"}), (res, {"action": "resume"})])
    d = r.desk
    assert not d.kill["engaged"]
    codes = [a.code for a in d.alerts]
    assert codes.index("KILL") < codes.index("RESUME")
    resume_ns = next(a.ts_exch_ns for a in d.alerts if a.code == "RESUME")
    assert any(o.sent_ns >= resume_ns for o in d.products["ETH-USD"].engine.done)


def test_max_loss_kills_on_the_worst_model():
    r = run_session(ETH, overrides={"max_loss_usd": "0.5", "risk_tier": "retail"})
    d = r.desk
    assert d.kill["engaged"] and d.kill["by"] == "max_loss"
    assert [a.code for a in d.alerts if a.level == "halt"] == ["MAX_LOSS"]


def test_feed_gap_pulls_instantly_halts_and_settles_after_resnapshot():
    """A gap spliced into the real ETH stream; the resnapshot is the real book at that moment."""
    desk, p = desk_for(ETH)
    st = desk.products[p]
    events = list(replay_events(ETH))
    cut = len(events) // 2
    for ev in events[:cut]:
        desk.on_event(ev)
    assert st.engine.open_orders()
    desk.on_event(FeedGap(events[cut].pos, events[cut].recv_ns, "test splice"))
    assert not st.engine.open_orders() and st.halted == "feed_gap"
    assert {o.end_reason for o in st.engine.done[-2:]} == {"pulled"}
    book = st.engine.book
    snap = BookSnapshot(events[cut].pos, events[cut].recv_ns, p, st.engine.now_ns,
                        tuple(book.bids.items()), tuple(book.asks.items()))
    desk.on_event(snap)
    assert st.halted == "settle"
    resumed = None
    for ev in events[cut:]:
        fills = desk.on_event(ev)
        if st.halted is not None:
            assert not st.engine.open_orders() and not fills
        elif resumed is None:
            resumed = st.engine.now_ns
    assert resumed is not None and resumed >= st.settle_until_ns
    assert [a.code for a in desk.alerts if a.code in ("FEED_GAP", "SETTLE")] == ["FEED_GAP", "SETTLE"]


def _engine_with_order_at_real_trade(session):
    """Real book and a real sell-aggressor trade at a bid level where we rest an order.

    Trades reach us ~25 ms after the book, so the trade is re-stamped to just after we joined:
    a trade from before we joined correctly never touches our queue."""
    p = product_of(session)
    eng = ExecutionEngine(p, 0, 0)
    for ev in replay_events(session):
        if isinstance(ev, BookSnapshot):
            eng.on_snapshot(ev)
        elif isinstance(ev, BookUpdate):
            eng.on_update(ev)
        elif isinstance(ev, Trades):
            for t in ev.trades:
                level = eng.book.bids.get(t.price, 0)
                if t.aggressor == "sell" and level > 2 * t.size and eng.book.valid:
                    o = eng.place("buy", t.price, 1)
                    assert o.state == "live" and o.queue_ahead[PRIMARY] == level
                    return eng, o, replace(t, ts_exch_ns=eng.now_ns + 1), level
    raise AssertionError("no suitable real trade in fixture")


@pytest.mark.parametrize("session", SESSIONS, ids=["btc", "eth"])
def test_late_trade_match_equals_in_order(session):
    """Size joins behind us, part of the level cancels, then a trade and its level-2 drop arrive
    in either order: every model ends at the same queue ahead."""
    eng, o, t, level = _engine_with_order_at_real_trade(session)
    s, c = t.size, t.size // 2 + 1
    behind = 3 * s
    # the cancel is 300 ms before the trade, outside the 100 ms matching window, so the trade
    # can only explain its own drop
    p, ts = t.price, t.ts_exch_ns + 300_000_000
    t = replace(t, ts_exch_ns=ts)
    eng.on_update(BookUpdate(10**9, 0, eng.product, ts - 300_000_001, (("bid", p, level + behind),)))
    eng.on_update(BookUpdate(10**9, 0, eng.product, ts - 300_000_000, (("bid", p, level + behind - c),)))
    trades = Trades(10**9, 0, eng.product, ts, (t,))
    drop = BookUpdate(10**9, 0, eng.product, ts + 30_000_000, (("bid", p, level + behind - c - s),))

    in_order = copy.deepcopy(eng)
    in_order.on_trades(trades)
    in_order.on_update(drop)
    late = copy.deepcopy(eng)
    late.on_update(drop)
    late.on_trades(trades)

    a, b = in_order.orders[o.order_id].queue_ahead, late.orders[o.order_id].queue_ahead
    assert a == b
    assert a["pessimistic"] == level - s
    assert a["optimistic"] == level - c - s
    assert a["probabilistic"] == level - c * level // (level + behind) - s


def test_trade_beyond_our_price_fills_fully():
    eng, o, t, level = _engine_with_order_at_real_trade(ETH)
    through = replace(t, price=t.price - 1, size=1, trade_id="through")
    fills = eng.on_trades(Trades(10**9, 0, eng.product, t.ts_exch_ns, (through,)))
    assert {f.model for f in fills} == set(MODELS)
    assert all(f.cause == "trade_through" and f.size == o.size for f in fills)
    assert o.state == "done" and o.end_reason == "filled"


def test_trade_before_we_joined_never_touches_our_queue():
    eng, o, t, level = _engine_with_order_at_real_trade(ETH)
    early = replace(t, ts_exch_ns=o.live_ns - 1, size=level + 1)
    assert eng.on_trades(Trades(10**9, 0, eng.product, early.ts_exch_ns, (early,))) == []
    assert o.queue_ahead[PRIMARY] == level


def test_order_crossing_when_it_goes_live_is_rejected():
    p = product_of(ETH)
    eng = ExecutionEngine(p, 50_000_000, 0)
    for ev in replay_events(ETH):
        if isinstance(ev, BookSnapshot):
            eng.on_snapshot(ev)
            break
    o = eng.place("buy", eng.book.best_ask(), 1)
    eng.advance(eng.now_ns + 50_000_000)
    assert o.end_reason == "rejected" and eng.rejects == 1


def test_order_cancelled_before_it_lands_still_rests_until_the_cancel_lands():
    """Regression: an order cancelled while in flight never went live, so it could never fill
    in the window between reaching the exchange and its cancel reaching the exchange."""
    eng = ExecutionEngine(product_of(ETH), 100_000_000, 100_000_000)
    for ev in replay_events(ETH):
        if isinstance(ev, BookSnapshot):
            eng.on_snapshot(ev)
            break
    o = eng.place("buy", eng.book.best_bid(), 1)
    eng.advance(eng.now_ns + 10_000_000)
    eng.cancel(o)
    eng.advance(o.live_ns)
    assert o.state == "cancelling" and o.queue_ahead[PRIMARY] == eng.book.bids[o.price]
    eng.advance(o.cancel_ns)
    assert o.end_reason == "cancelled"
