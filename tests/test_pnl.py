"""PnL identity, markouts and band on real recordings (BTC 2 min, ETH 5 min)."""
import json
from fractions import Fraction
from pathlib import Path

import pytest

from mmlab.engine.bot import Desk, RunResult, load_fee_table, load_params, run_session
from mmlab.engine.execution import MODELS, PRIMARY
from mmlab.feed.events import BookSnapshot, FeedGap, replay_events
from mmlab.study.pnl import COMPONENTS, HORIZONS_S, analyze_run, build_grid, mid_at, public

ROOT = Path(__file__).resolve().parents[1]
BTC = ROOT / "fixtures" / "sessions" / "btc-usd-2m"
ETH = ROOT / "fixtures" / "sessions" / "eth-usd-5m"


@pytest.fixture(scope="module", params=[BTC, ETH], ids=["btc", "eth"])
def run(request):
    r = run_session(request.param)
    return r, analyze_run(r)


def test_identity_is_exact_per_model_and_tier(run):
    r, rep = run
    st = next(iter(r.desk.products.values()))
    g = build_grid(st.mids, st.gaps)
    for m in MODELS:
        ex = rep["models"][m]["_exact"]
        assert sum(ex["components2"].values()) == ex["gross2"]
        assert ex["gross2"] == 2 * st.ledgers[m].gross(g.M[g.K])  # cash + inventory × final mid
        for t in r.desk.rates:
            assert Fraction(ex["gross2"]) - ex["fees2"][t] == 2 * st.ledgers[m].total(t, g.M[g.K])


def test_band_brackets_every_model_and_names_its_ends(run):
    r, rep = run
    for t, b in rep["band"].items():
        totals = {m: Fraction(rep["models"][m]["total_usd"][t]) for m in MODELS}
        assert Fraction(b["min"]) == min(totals.values()) and totals[b["min_model"]] == Fraction(b["min"])
        assert Fraction(b["max"]) == max(totals.values()) and totals[b["max_model"]] == Fraction(b["max"])
        assert Fraction(b["min"]) <= Fraction(b["primary"]) <= Fraction(b["max"])


def test_markout_matches_the_grid_mid_by_hand(run):
    r, rep = run
    st = next(iter(r.desk.products.values()))
    g = build_grid(st.mids, st.gaps)
    f = next(f for f in r.desk.fills if f.model == PRIMARY)
    s = 1 if f.side == "buy" else -1
    k5 = g.k(f.ts_exch_ns) + 5000 // 50
    by_hand = s * (g.M[k5] - 2 * f.price) / (2 * f.price) * 10_000
    from mmlab.study.pnl import fill_rows
    row = fill_rows(st, [f], g)[0]
    assert row["marks"][5][0] / (2 * f.price) * 10_000 == by_hand
    # the bucket mid is the last mid at or before the bucket's end
    end = g.base_ns + (k5 + 1) * g.step_ns
    assert g.M[k5] == mid_at(st.mids, end - 1)


def test_spread_capture_uses_the_mid_at_the_fill_timestamp(run):
    from mmlab.study.pnl import fill_rows
    r, rep = run
    st = next(iter(r.desk.products.values()))
    g = build_grid(st.mids, st.gaps)
    fills = [f for f in r.desk.fills if f.model == PRIMARY][:50]
    for f, row in zip(fills, fill_rows(st, fills, g)):
        expected = None
        for t, m in st.mids:  # linear scan: last mid stamped at or before the trade
            if t > f.ts_exch_ns:
                break
            expected = m
        assert row["mid2"] == expected
        s = 1 if f.side == "buy" else -1
        assert row["components"]["spread_capture"] == s * f.size * (expected - 2 * f.price)


def test_report_is_json_and_labels_fee_verification(run):
    r, rep = run
    out = json.loads(json.dumps(public(rep)))
    assert out["fee_table"]["verified"] is True and out["fee_table"]["superseded"]
    assert set(out["models"]) == set(MODELS)
    assert set(out["models"][PRIMARY]["components_usd"]) == set(COMPONENTS)
    assert set(out["models"][PRIMARY]["markouts"]) == {str(h) for h in HORIZONS_S}
    assert out["grid_ms"] == 50


def test_breakeven_maker_fee_zeroes_the_total(run):
    r, rep = run
    m = rep["models"][PRIMARY]
    st = next(iter(r.desk.products.values()))
    volume2 = 2 * st.ledgers[PRIMARY].volume  # same half-tick·unit scale as gross2
    rate = Fraction(m["_exact"]["gross2"], volume2)  # maker fee rate at which total = 0
    assert m["_exact"]["gross2"] - volume2 * rate == 0
    assert m["breakeven_maker_bps"] == float(rate * 10_000)


def test_gap_jump_goes_to_gap_drift_and_drops_markouts():
    """A feed gap spliced into the real ETH stream; the resnapshot is the real book 60 s later."""
    events = list(replay_events(ETH))
    p = "ETH-USD"
    desk = Desk({p: load_params(p)}, load_fee_table(ETH))
    st = desk.products[p]
    cut = len(events) // 3
    for ev in events[:cut]:
        desk.on_event(ev)
    assert st.ledgers[PRIMARY].inv != 0 or any(o for o in st.engine.open_orders())
    desk.on_event(FeedGap(events[cut].pos, events[cut].recv_ns, "test splice"))
    # skip ~60 s of tape while disconnected, then resnapshot from the real book at that point
    from mmlab.engine.book import Book
    shadow = Book(p)
    t_gap = st.engine.now_ns
    resume = None
    for i, ev in enumerate(events):
        if isinstance(ev, BookSnapshot):
            shadow.apply_snapshot(ev.bids, ev.asks, ev.ts_exch_ns, ev.pos)
        elif hasattr(ev, "changes"):
            shadow.apply_changes(ev.changes, ev.ts_exch_ns, ev.pos)
            if i > cut and ev.ts_exch_ns > t_gap + 60_000_000_000:
                resume = i
                break
    desk.on_event(BookSnapshot(events[resume].pos, events[resume].recv_ns, p, shadow.last_ts_exch_ns,
                               tuple(shadow.bids.items()), tuple(shadow.asks.items())))
    for ev in events[resume + 1:]:
        desk.on_event(ev)
    rep = analyze_run(RunResult(str(ETH), desk, 0))
    g = build_grid(st.mids, st.gaps)
    assert sum(g.jump) == 1
    for m in MODELS:
        ex = rep["models"][m]["_exact"]
        assert sum(ex["components2"].values()) == ex["gross2"] == 2 * st.ledgers[m].gross(g.M[g.K])
    inv_at_gap = sum((1 if f.side == "buy" else -1) * f.size for f in desk.fills
                     if f.model == PRIMARY and f.ts_exch_ns <= t_gap)
    jump = g.G[g.K]
    assert rep["models"][PRIMARY]["_exact"]["components2"]["gap_drift"] == inv_at_gap * jump
    assert rep["models"][PRIMARY]["markouts"]["30"]["dropped"] > 0


def test_cli_sim_and_lab(capsys):
    from mmlab.cli import main
    assert main(["sim", str(ETH), "--json", "--latency-ms", "50"]) == 0
    sim = json.loads(capsys.readouterr().out)
    assert sim["params"]["order_latency_ms"] == 50.0 and sim["product"] == "ETH-USD"
    assert main(["lab", str(ETH), "--json", "--latency-ms", "50", "--latency-ms", "500"]) == 0
    lab = json.loads(capsys.readouterr().out)
    assert [(r["latency_ms"], r["model"]) for r in lab["grid"]] == [(lat, m) for lat in (50, 500) for m in MODELS]
    assert main(["sim", str(ROOT / "fixtures" / "sessions" / "missing")]) == 1
