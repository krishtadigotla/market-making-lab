"""Fill analysis toolkit: markouts, PnL decomposition, adverse selection.

Works on any fill log that meets this schema:
  fills: step, side (+1 bought / -1 sold), price, qty, cpty, mid_at_fill
  mids:  step, mid -- one row per integer step 0..T (dense)
plus the latency horizon L used for the adverse-selection carve-out.

PnL identity (exact up to float rounding):
  cash_T + q_T * mid_T  =  spread capture  +  inventory PnL
  spread capture = sum over fills of side * (mid_at_fill - price) * qty
  inventory PnL  = sum over t = 0..T-1 of q_t * (mid_{t+1} - mid_t)
where q_t is inventory after step t's fills. Adverse selection is reported
as the part of inventory PnL earned in the L steps right after each fill.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
import pandas as pd

HORIZONS = (1, 5, 10, 30, 60)


@dataclass
class Report:
    total_pnl: float
    spread_capture: float
    inventory_pnl: float
    adverse_selection: float  # part of inventory_pnl, not an extra term
    markouts: pd.DataFrame  # horizon, cpty, markout (mean per lot)
    fill_rate: float | None
    avg_spread: float | None
    max_abs_q: int
    sharpe: float | None  # mean / std of per-step MTM change, unannualized
    mtm: np.ndarray  # MTM PnL at each step 0..T


def rebuild_positions(fills: pd.DataFrame, T: int) -> tuple[np.ndarray, np.ndarray]:
    """Inventory and cash after each step 0..T, starting from zero."""
    dq = np.zeros(T + 1)
    dcash = np.zeros(T + 1)
    if len(fills):
        steps = fills["step"].to_numpy()
        signed = (fills["side"] * fills["qty"]).to_numpy()
        np.add.at(dq, steps, signed)
        np.add.at(dcash, steps, -signed * fills["price"].to_numpy())
    return np.cumsum(dq).astype(int), np.cumsum(dcash)


def markouts(fills: pd.DataFrame, mid: np.ndarray, horizons=HORIZONS) -> pd.DataFrame:
    """Mean of side * (mid_{t+h} - price) per lot, measured from the fill
    price. A fill that earned the half-spread starts near +half_spread;
    toxic flow drifts below zero. Horizons past the end use mid_T."""
    T = len(mid) - 1
    rows = []
    groups = [("all", fills)] + [(c, g) for c, g in fills.groupby("cpty")] if len(fills) else []
    for cpty, g in groups:
        steps = g["step"].to_numpy()
        side, price, qty = g["side"].to_numpy(), g["price"].to_numpy(), g["qty"].to_numpy()
        for h in horizons:
            later = mid[np.minimum(steps + h, T)]
            value = float(np.sum(side * (later - price) * qty) / np.sum(qty))
            rows.append((h, cpty, value))
    return pd.DataFrame(rows, columns=["horizon", "cpty", "markout"])


def analyze(
    fills: pd.DataFrame,
    mids: pd.DataFrame,
    L: int,
    q: np.ndarray | None = None,
    cash: np.ndarray | None = None,
    lots_sent: int | None = None,
    quotes: pd.DataFrame | None = None,
) -> Report:
    mids = mids.sort_values("step")
    if not np.array_equal(mids["step"].to_numpy(), np.arange(len(mids))):
        raise ValueError("mids must have exactly one row per step 0..T")
    mid = mids["mid"].to_numpy(dtype=float)
    T = len(mid) - 1
    if len(fills) and not fills["step"].between(0, T).all():
        raise ValueError("every fill step must lie within the mids' 0..T range")
    if q is None or cash is None:  # external log: rebuild from fills
        q, cash = rebuild_positions(fills, T)

    side = fills["side"].to_numpy()
    qty = fills["qty"].to_numpy()
    steps = fills["step"].to_numpy()
    spread = math.fsum(side * (fills["mid_at_fill"].to_numpy() - fills["price"].to_numpy()) * qty)
    inventory = math.fsum(q[:-1] * np.diff(mid))
    adverse = math.fsum(side * qty * (mid[np.minimum(steps + L, T)] - mid[steps]))
    total = float(cash[-1] + q[-1] * mid[-1])

    mtm = cash + q * mid
    dmtm = np.diff(mtm)
    sharpe = float(dmtm.mean() / dmtm.std()) if len(dmtm) and dmtm.std() > 0 else None
    fill_rate = float(qty.sum() / lots_sent) if lots_sent else None
    avg_spread = None
    if quotes is not None:
        both = quotes.dropna(subset=["bid", "ask"])
        avg_spread = float((both["ask"] - both["bid"]).mean()) if len(both) else None

    return Report(
        total_pnl=total,
        spread_capture=spread,
        inventory_pnl=inventory,
        adverse_selection=adverse,
        markouts=markouts(fills, mid),
        fill_rate=fill_rate,
        avg_spread=avg_spread,
        max_abs_q=int(np.abs(q).max()),
        sharpe=sharpe,
        mtm=mtm,
    )


def analyze_sim(result) -> Report:
    """Convenience wrapper for a SimResult: uses the simulator's own q/cash."""
    s = result.steps
    return analyze(
        result.fills, s[["step", "mid"]], result.params.latency,
        q=s["q"].to_numpy(), cash=s["cash"].to_numpy(),
        lots_sent=result.lots_sent, quotes=s[["bid", "ask"]],
    )
