"""The verified fee schedule and how replay picks a table."""
import json
import shutil
from pathlib import Path

from mmlab.engine.bot import FEES_CONFIG, best_tier, load_fee_table, tiers_at_or_below

FIX = Path(__file__).resolve().parents[1] / "fixtures" / "sessions" / "btc-usd-2m"


def test_config_is_the_verified_published_ladder():
    t = load_fee_table()
    assert t["verified"] is True and "coinbase.com/advanced-portfolio/fees" in t["source"]
    assert t["tiers"]["retail"] == {"maker_bps": 50.0, "taker_bps": 90.0}  # Intro
    assert t["tiers"]["top"] == {"maker_bps": 0.0, "taker_bps": 2.0}       # VIP 8
    names = [x["name"] for x in t["ladder"]]
    assert names[0] == "VIP 8" and names[-1] == "Intro" and len(names) == 12
    makers = [x["maker_bps"] for x in t["ladder"]]
    assert makers == sorted(makers) and min(makers) == 0.0  # no published rebate


def test_best_tier_and_which_tiers_break_even():
    t = load_fee_table()
    assert best_tier(t)["name"] == "VIP 8"
    assert tiers_at_or_below(t, -0.77) == []
    assert tiers_at_or_below(t, 1.0) == ["VIP 8", "VIP 7", "VIP 6", "VIP 5", "VIP 4", "VIP 3"]
    assert tiers_at_or_below(t, None) == []


def _session_with(tmp_path, stored):
    s = tmp_path / "s"
    shutil.copytree(FIX, s)
    meta = json.loads((s / "meta.json").read_text())
    meta["fee_table"] = stored
    (s / "meta.json").write_text(json.dumps(meta))
    return s


def test_an_unverified_stored_table_is_superseded_by_the_verified_config(tmp_path):
    s = _session_with(tmp_path, {"retrieved": "old", "verified": False, "tiers": {"retail": {"maker_bps": 1.0, "taker_bps": 2.0}}})
    t = load_fee_table(s)
    assert t["verified"] is True and "old" in t["superseded"] and t["tiers"]["retail"]["maker_bps"] == 50.0


def test_a_verified_stored_table_is_kept(tmp_path):
    stored = {"retrieved": "then", "verified": True, "tiers": {"retail": {"maker_bps": 7.0, "taker_bps": 9.0}}}
    assert load_fee_table(_session_with(tmp_path, stored)) == stored


def test_lab_reports_the_gap_to_the_best_tier(capsys):
    from mmlab.cli import main
    assert main(["lab", str(FIX), "--latency-ms", "100", "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["best_tier"] == {"name": "VIP 8", "maker_bps": 0.0}
    for r in out["grid"]:
        assert r["gap_to_best_tier_bps"] == r["breakeven_maker_bps"] - 0.0
        assert r["tiers_breaking_even"] == [x for x in ["VIP 8", "VIP 7", "VIP 6", "VIP 5", "VIP 4"] if r["breakeven_maker_bps"] >= 0] + \
            (["VIP 3"] if r["breakeven_maker_bps"] >= 1 else []) or r["tiers_breaking_even"] == []
