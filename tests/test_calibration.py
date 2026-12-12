"""Fill-model calibration on the real fixtures."""
import json
from pathlib import Path

import pytest

from mmlab.study.calibration import calibrate

FIX = Path(__file__).resolve().parents[1] / "fixtures" / "sessions"


@pytest.fixture(scope="module", params=["btc-usd-2m", "eth-usd-5m"])
def cal(request):
    return calibrate(FIX / request.param, tolerances_ms=(5, 100))


def test_cancel_attribution_is_ordered_and_bounded(cal):
    s = cal["cancels"]["share_ahead"]
    assert 0 <= s["pessimistic"] <= s["probabilistic"] <= s["optimistic"] <= 1
    assert cal["cancels"]["ambiguous_share"] == pytest.approx(s["optimistic"] - s["pessimistic"], abs=1e-4)
    assert cal["cancels"]["drops_at_our_levels"] > 100


def test_a_too_tight_matching_window_misses_late_trades(cal):
    late = {t["tolerance_ms"]: float(t["late_matched"]) for t in cal["tolerance_ms"]}
    assert late[5] < late[100]


def test_fill_counts_are_ordered_by_model(cal):
    f = {m: v["fills"] for m, v in cal["models"].items()}
    assert f["pessimistic"] <= f["probabilistic"] <= f["optimistic"]


def test_cli_calibrate(capsys):
    from mmlab.cli import main
    assert main(["calibrate", str(FIX / "btc-usd-2m"), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["product"] == "BTC-USD"
