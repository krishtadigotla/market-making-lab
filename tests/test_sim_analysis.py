from dataclasses import replace

import numpy as np
import pandas as pd
import pytest

from mmlab.analysis import analyze, analyze_sim, markouts, rebuild_positions
from mmlab.sim import Params, quote, run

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
