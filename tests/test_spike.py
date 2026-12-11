"""Feasibility spike on the real 2-minute fixture: fill rule, determinism, position cap."""
from pathlib import Path

from mmlab.feed.events import Trades, replay_events
from mmlab.study.spike import run, tape_stats

FIX = Path(__file__).resolve().parents[1] / "fixtures" / "sessions" / "btc-usd-2m"


def test_every_fill_has_a_real_trade_printing_strictly_through_it():
    trades = [t for ev in replay_events(FIX) if isinstance(ev, Trades) for t in ev.trades]
    by_ts = {}
    for t in trades:
        by_ts.setdefault(t.ts_exch_ns, []).append(t)
    r = run(FIX, 100)
    assert r.fills
    for ts, side, price in r.fills:
        assert any(
            (side == +1 and t.aggressor == "sell" and t.price < price) or (side == -1 and t.aggressor == "buy" and t.price > price)
            for t in by_ts[ts]
        )


def test_spike_is_deterministic_and_respects_position_cap():
    a, b = run(FIX, 250, max_pos=2), run(FIX, 250, max_pos=2)
    assert a.fills == b.fills and a.markout_bps == b.markout_bps
    pos = 0
    for _ts, side, _p in a.fills:
        pos += side
        assert abs(pos) <= 2


def test_tape_stats_on_real_recording():
    s = tape_stats(FIX)
    assert s["trades"] > 1000 and 0 < s["trade_through_share"] < 1 and s["touch_bid_size_median"] > 0


def test_markout_ci_brackets_the_mean_and_is_reproducible():
    r = run(FIX, 100)
    lo, hi = r.markout_ci95_bps[5]
    assert lo <= r.markout_bps[5] <= hi
    assert run(FIX, 100).markout_ci95_bps == r.markout_ci95_bps
