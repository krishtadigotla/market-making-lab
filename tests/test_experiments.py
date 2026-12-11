from dataclasses import replace

import pandas as pd
import pytest

import experiments
from mmlab.sim import Params


def test_break_even_interpolates_the_zero_crossing():
    df = pd.DataFrame({"p_informed": [0.0, 0.5, 1.0], "pnl_mean": [100.0, 50.0, -50.0]})
    assert experiments.break_even(df) == pytest.approx(0.75)


def test_break_even_none_when_never_negative():
    df = pd.DataFrame({"p_informed": [0.0, 1.0], "pnl_mean": [10.0, 1.0]})
    assert experiments.break_even(df) is None


def test_e2_covers_every_spread_with_naive_mm():
    out = experiments.e2(Params(T=300), seeds=range(2))
    assert list(out["half_spread"]) == list(experiments.SPREAD_SWEEP)
    assert out["pnl_mean"].notna().all()


def test_check_targets_reports_all_three_targets():
    res = experiments.check_targets(replace(Params(), T=300), seeds=range(1), verbose=False)
    for key in ("break_even_in_sweep", "e2_interior_optimum_1_to_5", "skew_at_half_qmax_ge_1_tick"):
        assert isinstance(res[key], bool)
    assert res["skew_at_half_qmax_ge_1_tick"] is True  # calibrated gamma gives 1.5 ticks
