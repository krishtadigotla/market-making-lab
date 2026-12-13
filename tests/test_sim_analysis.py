from dataclasses import replace

import numpy as np
import pandas as pd
import pytest

from mmlab.analysis import analyze, analyze_sim, markouts, rebuild_positions
from mmlab.lob import BUY, SELL, OrderBook
from mmlab.sim import Params, _informed_side, quote, run

SMALL = Params(T=2000)


# ---- Params validation ---------------------------------------------------
@pytest.mark.parametrize(
    "bad",
    [dict(half_spread=0), dict(half_spread=1.5), dict(latency=0), dict(T=0),
     dict(p_informed=1.2), dict(p_informed=-0.1), dict(q_max=0), dict(gamma=-1.0)],
)
def test_invalid_params_rejected(bad):
    with pytest.raises(ValueError):
        Params(**bad)


# ---- quoting ---------------------------------------------------------------
@pytest.mark.parametrize("mid", [99.5, 100.0, 100.49, 100.51, 87.3])
@pytest.mark.parametrize("q", [-7, 0, 4])
def test_quotes_never_touch_or_cross(mid, q):
    bid, ask = quote(mid, q, replace(Params(), half_spread=1))
    assert bid < ask


def test_naive_is_gamma_zero_and_quotes_around_mid():
    p = replace(Params(), gamma=0.0, half_spread=2)
    assert quote(100.2, 0, p) == quote(100.2, 8, p) == (98, 102)


def test_skew_moves_quotes_at_least_one_tick_at_half_qmax():
    p = Params()  # calibrated defaults
    q = p.q_max // 2
    naive_bid, _ = quote(100.0, q, replace(p, gamma=0.0))
    skew_bid, _ = quote(100.0, q, p)
    assert naive_bid - skew_bid >= 1  # long inventory lowers our quotes


def test_inventory_limit_stops_the_growing_side():
    p = Params()
    assert quote(100.0, p.q_max, p)[0] is None
    assert quote(100.0, -p.q_max, p)[1] is None


# ---- simulator invariants ---------------------------------------------------
def test_same_seed_same_result_different_seed_differs():
    a, b, c = run(SMALL, 3), run(SMALL, 3), run(SMALL, 4)
    pd.testing.assert_frame_equal(a.fills, b.fills)
    pd.testing.assert_frame_equal(a.steps, b.steps)
    assert not a.fills.equals(c.fills)


def test_warm_up_mid_is_v0_before_latency():
    r = run(SMALL, 1)
    L = SMALL.latency
    assert (r.steps["mid"].iloc[: L + 1] == SMALL.v0).all()
    np.testing.assert_array_equal(r.steps["mid"].iloc[L:].to_numpy(), r.steps["value"].iloc[: -L].to_numpy())


@pytest.mark.parametrize("gamma", [0.0, 0.3])
def test_inventory_never_exceeds_limit(gamma):
    p = replace(SMALL, gamma=gamma, p_informed=0.8)
    r = run(p, 2)
    assert r.steps["q"].abs().max() <= p.q_max


def test_noise_fills_fall_as_spread_widens():
    def noise_fills_per_step(hs):
        n = 0
        for seed in range(20):
            r = run(replace(SMALL, half_spread=hs, p_informed=0.0), seed)
            n += len(r.fills)
        return n / (20 * SMALL.T)

    rates = [noise_fills_per_step(hs) for hs in (1, 3, 5)]
    assert rates[0] > rates[1] > rates[2]


# ---- analysis ----------------------------------------------------------------
GRID = [(seed, gamma, pi) for seed in (1, 2, 3) for gamma in (0.0, 0.3) for pi in (0.0, 0.3)]


@pytest.mark.parametrize("seed,gamma,p_informed", GRID)
def test_pnl_identity_is_exact(seed, gamma, p_informed):
    r = run(replace(SMALL, gamma=gamma, p_informed=p_informed), seed)
    rep = analyze_sim(r)
    assert rep.total_pnl == pytest.approx(rep.spread_capture + rep.inventory_pnl, abs=1e-9)


@pytest.mark.parametrize("seed", [1, 2, 3])
def test_rebuilt_positions_match_simulator(seed):
    r = run(SMALL, seed)
    q, cash = rebuild_positions(r.fills, SMALL.T)
    np.testing.assert_array_equal(q, r.steps["q"].to_numpy())
    np.testing.assert_allclose(cash, r.steps["cash"].to_numpy(), rtol=0, atol=1e-9)


def test_external_log_path_matches_sim_path():
    r = run(SMALL, 5)
    from_sim = analyze_sim(r)
    from_log = analyze(r.fills, r.steps[["step", "mid"]], SMALL.latency)
    assert from_log.total_pnl == pytest.approx(from_sim.total_pnl, abs=1e-9)
    assert from_log.inventory_pnl == pytest.approx(from_sim.inventory_pnl, abs=1e-9)


def test_markouts_on_hand_built_log():
    mid = np.array([100.0, 100, 101, 103, 103, 103])  # steps 0..5
    fills = pd.DataFrame(
        [(1, +1, 99, 1, "noise", 100.0),   # bought 1 below mid; mid rises -> good
         (2, -1, 102, 2, "informed", 101.0),  # sold 2; mid rises -> toxic
         (4, +1, 102, 1, "noise", 103.0)],
        columns=["step", "side", "price", "qty", "cpty", "mid_at_fill"],
    )
    m = markouts(fills, mid, horizons=(1, 10)).set_index(["horizon", "cpty"])["markout"]
    # noise h=1: fill@1: +1*(101-99)=2 ; fill@4: +1*(103-102)=1 -> mean 1.5
    assert m[(1, "noise")] == pytest.approx(1.5)
    # informed h=1: -1*(103-102)*2 / 2 = -1
    assert m[(1, "informed")] == pytest.approx(-1.0)
    # h=10 is past the end, so mid_T = 103 is used: informed -1*(103-102) = -1
    assert m[(10, "informed")] == pytest.approx(-1.0)
    # all h=1: (2*1 + -1*2 + 1*1) / 4 lots = 0.25
    assert m[(1, "all")] == pytest.approx(0.25)


def test_adverse_selection_shape_noise_vs_informed():
    p = replace(Params(T=20_000), p_informed=0.3)
    m = analyze_sim(run(p, 0)).markouts.set_index(["horizon", "cpty"])["markout"]
    assert m[(1, "noise")] == pytest.approx(p.half_spread, abs=0.6)
    assert m[(30, "informed")] < 0 < m[(1, "noise")]


def test_fill_rate_counts_only_lots_sent():
    r = run(SMALL, 1)
    rep = analyze_sim(r)
    assert rep.fill_rate == pytest.approx(r.fills["qty"].sum() / r.lots_sent)
    assert r.lots_sent - r.lots_unfilled == r.fills["qty"].sum()


def test_external_log_with_gap_in_mids_is_rejected():
    r = run(SMALL, 1)
    gappy = r.steps[["step", "mid"]].drop(index=10)
    with pytest.raises(ValueError, match="one row per step"):
        analyze(r.fills, gappy, SMALL.latency)


def test_external_fill_past_last_mid_is_rejected():
    r = run(SMALL, 1)
    fills = r.fills.copy()
    fills.loc[fills.index[-1], "step"] = SMALL.T + 5
    with pytest.raises(ValueError, match="fill step"):
        analyze(fills, r.steps[["step", "mid"]], SMALL.latency)


# Generated by /gstack-ship test coverage audit.
# Value: protects=analyze() on a hand-built external log returns exact spread, inventory,
#   adverse-selection (L horizon, clamped at T) and total PnL; fails_when=a component's sign,
#   the L offset or the T clamp changes; why_new=existing tests check only the identity sum,
#   never adverse_selection's value; seam=none; no_claim=none beyond protects
def test_analyze_components_on_hand_built_log():
    mids = pd.DataFrame({"step": range(6), "mid": [100.0, 100, 101, 103, 103, 103]})
    fills = pd.DataFrame(
        [(1, +1, 99, 1, "noise", 100.0),
         (2, -1, 102, 2, "informed", 101.0),
         (4, +1, 102, 1, "noise", 103.0)],
        columns=["step", "side", "price", "qty", "cpty", "mid_at_fill"],
    )
    rep = analyze(fills, mids, L=2)
    assert rep.spread_capture == pytest.approx(4.0)  # 1 + 2 + 1
    assert rep.inventory_pnl == pytest.approx(-1.0)  # q = 0,1,-1,-1,0 against dmid = 0,1,2,0,0
    assert rep.total_pnl == pytest.approx(3.0)  # cash 3, flat at the end
    # +1*(103-100) - 2*(103-101) + 1*(mid_5 - mid_4) with step 4 + 2 clamped to T = 5
    assert rep.adverse_selection == pytest.approx(-1.0)
    assert rep.max_abs_q == 1
    assert rep.fill_rate is None and rep.avg_spread is None


# Generated by /gstack-ship test coverage audit.
# Value: protects=a valid run with zero fills (no flow) analyzes to a flat report instead of
#   crashing; fails_when=empty fill logs index mids with object-dtype steps (IndexError at HEAD);
#   why_new=every existing sim test has fills; seam=none; no_claim=none beyond protects
def test_run_with_no_fills_analyzes_to_flat_report():
    r = run(Params(T=50, lam_noise=0.0, p_informed=0.0), 0)
    assert len(r.fills) == 0
    for rep in (analyze_sim(r), analyze(r.fills, r.steps[["step", "mid"]], r.params.latency)):
        assert rep.total_pnl == 0.0 and rep.spread_capture == 0.0
        assert rep.inventory_pnl == 0.0 and rep.adverse_selection == 0.0
        assert rep.max_abs_q == 0 and rep.sharpe is None and rep.markouts.empty


# Generated by /gstack-ship test coverage audit.
# Value: protects=informed traders buy only a stale ask below value, sell only a stale bid above
#   it, and send nothing without edge, incl. one-sided books; fails_when=a missing side counts as
#   edge or the edge sign/comparison flips; why_new=only statistical markout tests reach it;
#   seam=none; no_claim=arrival timing in run() (calls the module helper directly on a real book)
@pytest.mark.parametrize(
    "resting,value,expected",
    [([(SELL, 100)], 101.5, BUY),       # only an ask, below value: buy it
     ([(SELL, 100)], 99.0, 0),          # only an ask, above value: no edge
     ([(BUY, 100)], 105.0, 0),          # only a bid: never buys, even with value far above
     ([(BUY, 100)], 98.5, SELL),        # only a bid, above value: sell into it
     ([], 100.0, 0),                    # empty book
     ([(BUY, 98), (SELL, 102)], 100.0, 0),   # value inside the spread
     ([(BUY, 98), (SELL, 102)], 103.0, BUY),
     ([(BUY, 98), (SELL, 102)], 97.0, SELL)],
)
def test_informed_trader_trades_only_with_edge(resting, value, expected):
    book = OrderBook()
    for side, price in resting:
        book.add_limit(side, price, 1, "mm")
    assert _informed_side(book, value) == expected


@pytest.mark.parametrize("seed,gamma,p_informed", GRID[:4])
def test_inventory_pnl_splits_exactly_into_adverse_and_later_drift(seed, gamma, p_informed):
    rep = analyze_sim(run(replace(SMALL, gamma=gamma, p_informed=p_informed), seed))
    assert rep.inventory_pnl == pytest.approx(rep.adverse_selection + rep.later_drift, abs=1e-6)


def _log(**overrides):
    row = dict(step=1, side=1, price=99, qty=1, cpty="noise", mid_at_fill=100.0) | overrides
    return pd.DataFrame([row])


MIDS4 = pd.DataFrame({"step": range(4), "mid": [100.0, 100, 101, 101]})


@pytest.mark.parametrize(
    "fill,match",
    [(dict(step=1.5), "integer"), (dict(side=5), "side"), (dict(qty=0), "qty"),
     (dict(qty=-1), "qty"), (dict(mid_at_fill=50.0), "mid_at_fill"), (dict(price=float("nan")), "finite")],
)
def test_bad_external_fill_rows_are_rejected(fill, match):
    with pytest.raises(ValueError, match=match):
        analyze(_log(**fill), MIDS4, 1)


def test_nan_or_too_short_mids_are_rejected():
    with pytest.raises(ValueError, match="finite"):
        analyze(_log(), MIDS4.assign(mid=[100.0, np.nan, 101, 101]), 1)
    with pytest.raises(ValueError, match="T >= 1"):
        analyze(_log().iloc[:0], MIDS4.iloc[:1], 1)


def test_q_without_cash_is_rejected():
    with pytest.raises(ValueError, match="both q and cash"):
        analyze(_log(), MIDS4, 1, q=np.zeros(4))


def test_fills_with_missing_cpty_get_their_own_markout_row():
    m = markouts(_log(cpty=None), MIDS4["mid"].to_numpy(), horizons=(1,))
    assert len(m) == 2  # "all" plus the missing-cpty group


@pytest.mark.parametrize("bad", [dict(sigma=float("nan")), dict(gamma=float("inf")), dict(T=True), dict(half_spread=True)])
def test_nan_and_bool_params_rejected(bad):
    with pytest.raises(ValueError):
        Params(**bad)


@pytest.mark.parametrize("qty", [float("inf"), 1e20])
def test_infinite_or_huge_qty_rejected(qty):
    with pytest.raises(ValueError, match="qty"):
        analyze(_log(qty=qty), MIDS4, 1)


@pytest.mark.parametrize("L", [0, -1, True, 1.5])
def test_invalid_latency_horizon_rejected(L):
    with pytest.raises(ValueError, match="L must be"):
        analyze(_log(), MIDS4, L)


def test_missing_column_rejected_even_when_empty():
    with pytest.raises(ValueError, match="missing columns"):
        analyze(_log().drop(columns="cpty"), MIDS4, 1)
    with pytest.raises(ValueError, match="missing columns"):
        analyze(pd.DataFrame(), MIDS4, 1)


def test_string_numbers_in_log_are_accepted_as_numbers():
    rep = analyze(_log(qty="1", price="99"), MIDS4, 1)
    assert rep.spread_capture == pytest.approx(1.0)


def test_q_inconsistent_with_fills_rejected():
    with pytest.raises(ValueError, match="match the positions"):
        analyze(_log(), MIDS4, 1, q=np.array([5, 7, 7, 7]), cash=np.zeros(4))
