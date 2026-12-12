"""Fill-model calibration on real recordings: how wide is the queue-model band, and why.

Coinbase level-2 is aggregated by price (no order ids), so no recording says where a real order
stood in the queue. What the data *does* fix is how far each assumption can go:

- Under price-time priority, a size drop that is not a trade is a cancel somewhere in the level.
  It can only be behind us if there is visible size behind us, and only ahead of us if there is
  size ahead of us. The pessimistic model puts every cancel behind us until the size behind is used
  up (then the rest is *forced* ahead); the optimistic model puts it ahead until queue-ahead is
  zero (then the rest is forced behind). These are the two extremes the data allows, so for every
  order the true queue ahead and the true remaining size lie between optimistic and pessimistic at
  every moment (``test_queue_ahead_and_remaining_are_ordered_across_models`` checks the ordering).
- PnL is *not* bracketed: the same order filled earlier or later meets a different mid, and the
  shadow books fill different subsets of the same orders.

This module measures, on a real session, for cancel volume at the levels where the bot rests:
    forced ahead  = what even the pessimistic model must put ahead,
    primary ahead = what the probabilistic model puts ahead,
    max ahead     = what the optimistic model puts ahead,
plus the volume matched to trades (and matched late), and how fills move with the trade/level-2
matching tolerance. The ambiguous share (max − forced) is the band's real width.
"""
from __future__ import annotations

from pathlib import Path

from mmlab.engine.bot import run_session
from mmlab.engine.execution import MODELS

from .pnl import analyze_run

TOLERANCES_MS = (5, 25, 100, 250)


def cancel_attribution(result) -> dict:
    st = next(iter(result.desk.products.values()))
    s = st.engine.stats
    u = s["unmatched"]
    share = (lambda v: round(v / u, 4) if u else None)
    sc = st.scale
    return {
        "drops_at_our_levels": s["drops_at_ours"],
        "matched_to_trades": sc.size_str(s["matched"]),
        "late_matched": sc.size_str(s["late_matched"]),
        "unmatched_cancels": sc.size_str(u),
        "share_ahead": {m: share(s[f"ahead_{m}"]) for m in ("pessimistic", "probabilistic", "optimistic")},
        "ambiguous_share": share(s["ahead_optimistic"] - s["ahead_pessimistic"]),
    }


def calibrate(session: str | Path, tolerances_ms=TOLERANCES_MS) -> dict:
    base = run_session(session)
    rep = analyze_run(base)
    out = {
        "session": str(session),
        "product": rep["product"],
        "valid_minutes": rep["valid_minutes"],
        "cancels": cancel_attribution(base),
        "models": {m: {"fills": rep["models"][m]["fills"],
                       "breakeven_maker_bps": rep["models"][m]["breakeven_maker_bps"],
                       "edge_5s_bps": rep["models"][m]["markouts"]["5"]["mean_bps"],
                       "edge_5s_ci95_bps": rep["models"][m]["markouts"]["5"]["ci95_bps"],
                       "total_usd": rep["models"][m]["total_usd"]} for m in MODELS},
        "tolerance_ms": [],
    }
    for tol in tolerances_ms:
        r = run_session(session, match_tolerance_ns=int(tol * 1e6))
        a = analyze_run(r)
        out["tolerance_ms"].append({
            "tolerance_ms": tol,
            "late_matched": cancel_attribution(r)["late_matched"],
            "unmatched_cancels": cancel_attribution(r)["unmatched_cancels"],
            "fills": {m: a["models"][m]["fills"] for m in MODELS},
            "breakeven_maker_bps": {m: a["models"][m]["breakeven_maker_bps"] for m in MODELS},
        })
    return out
