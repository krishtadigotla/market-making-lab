"""The README research note quotes only committed results.

Every row of the three per-product result tables, the headline ranges and the
calibration shares are re-derived from results/v2/*.json (written by
`mmlab lab --json`, `mmlab calibrate --json` and `mmlab measure --json` on the
recorded sessions) and compared with the README text, rounded as printed.
"""
import json
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
RESULTS = ROOT / "results" / "v2"
README = (ROOT / "README.md").read_text()
PRODUCTS = {"eth": "ETH-USD", "sol": "SOL-USD", "btc": "BTC-USD"}
SECTION = {"eth": "### Result: ETH-USD", "sol": "### Result: SOL-USD", "btc": "### Result: BTC-USD"}


def load(kind, key):
    return json.loads((RESULTS / f"{kind}-{key}.json").read_text())


def cell(grid, lat, model):
    (row,) = [r for r in grid if r["latency_ms"] == lat and r["model"] == model]
    return row


def bps(x):
    """Breakeven as printed in the tables: sign always shown for positives, '-' for negatives."""
    v = round(float(x), 2)
    return f"{v:.2f}" if v < 0 else f"+{v:.2f}"


def usd(x):
    return f"${float(x):.2f}"


def table_rows(key):
    start = README.index(SECTION[key])
    end = README.index("\n### ", start + 1)
    rows = {}
    for line in README[start:end].splitlines():
        m = re.match(r"\| (\d+) ms \|(.*)\|$", line)
        if m:
            rows[int(m.group(1))] = [c.strip() for c in m.group(2).split("|")]
    return rows


@pytest.mark.parametrize("key", list(PRODUCTS))
def test_result_tables_match_lab_output(key):
    lab = load("lab", key)
    assert lab["product"] == PRODUCTS[key]
    assert lab["fee_table"]["verified"] is True
    rows = table_rows(key)
    lats = sorted({r["latency_ms"] for r in lab["grid"]})
    assert sorted(rows) == lats
    for lat in lats:
        p = cell(lab["grid"], lat, "probabilistic")
        pe = cell(lab["grid"], lat, "pessimistic")
        o = cell(lab["grid"], lat, "optimistic")
        lo, hi = p["edge_5s_ci95_bps"]
        expect = [
            f"{p['fill_rate_per_min']:.1f}",
            f"{bps(pe['breakeven_maker_bps'])} · **{bps(p['breakeven_maker_bps'])}** · {bps(o['breakeven_maker_bps'])}",
            f"{bps(p['edge_5s_bps'])} [{bps(lo)}, {bps(hi)}]",
            f"{usd(p['total_usd']['top'])} · {usd(p['total_usd']['retail'])}",
        ]
        assert rows[lat] == expect, (key, lat)


def headline_range(product):
    line = next(l for l in README.splitlines() if l.startswith(f"| {product} |"))
    m = re.search(r"\| (−[\d.]+) to (−[\d.]+) bps", line)
    return tuple(float(x.replace("−", "-")) for x in m.groups())


@pytest.mark.parametrize("key", list(PRODUCTS))
def test_headline_range_is_the_primary_range(key):
    lab = load("lab", key)
    prim = [round(r["breakeven_maker_bps"], 2) for r in lab["grid"] if r["model"] == "probabilistic"]
    a, b = headline_range(PRODUCTS[key])
    assert {a, b} == {max(prim), min(prim)}
    assert all(r["tiers_breaking_even"] == [] for r in lab["grid"] if r["model"] == "probabilistic")
    assert lab["best_tier"] == {"name": "VIP 8", "maker_bps": 0.0}


def test_ambiguous_cancel_shares_match_calibration():
    m = re.search(r"\*\*([\d.]+)% on ETH, ([\d.]+)% on BTC and ([\d.]+)% on SOL\*\*", README)
    got = dict(zip(["eth", "btc", "sol"], (float(x) for x in m.groups())))
    for key, pct in got.items():
        assert round(load("calibrate", key)["cancels"]["ambiguous_share"] * 100, 1) == pct


def test_eth_50ms_components_match():
    p = cell(load("lab", "eth")["grid"], 50, "probabilistic")
    c = p["components_usd"]
    for name, val in [("spread", c["spread_capture"]), ("bucket", c["bucketing"]),
                      ("adverse", c["adverse_selection"]), ("later", c["later_drift"])]:
        assert f"${abs(float(val)):.2f}" in README, name
    assert "Gross: −$%.2f" % abs(float(p["total_usd"]["top"])) in README


def test_matching_window_sweeps_match_calibration():
    for key, unit in [("btc", "BTC"), ("eth", "ETH")]:
        late = [round(float(t["late_matched"])) for t in load("calibrate", key)["tolerance_ms"]]
        assert " → ".join(str(x) for x in late) + f" {unit} at 5 / 25 / 100 / 250 ms" in README


@pytest.mark.parametrize("key", ["eth", "sol"])
def test_data_table_message_counts_match_measure(key):
    m = load("measure", key)
    l2, tr = m["messages"]["l2_data"], m["messages"]["market_trades"]
    assert m["gap_markers"] == 0 and m["sequence_num"]["breaks"] == 0
    line = next(l for l in README.splitlines() if l.startswith(f"| `{m['session']}`"))
    assert f"{l2:,}" in line and f"{tr:,}" in line
