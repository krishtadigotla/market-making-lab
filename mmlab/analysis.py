"""Fill analysis toolkit: markouts, PnL decomposition, adverse selection.

Works on any fill log that meets this schema:
  fills: step, side (+1 bought / -1 sold), price, qty, cpty, mid_at_fill
  mids:  step, mid -- one row per integer step 0..T (dense)
plus the latency horizon L used for the adverse-selection carve-out.

PnL identity (exact up to float rounding):
  cash_T + q_T * mid_T  =  spread capture  +  inventory PnL
  spread capture = sum over fills of side * (mid_at_fill - price) * qty
  inventory PnL  = sum over t = 0..T-1 of q_t * (mid_{t+1} - mid_t)
where q_t is inventory after step t's fills. Because q starts at 0,
inventory PnL also equals sum over fills of side * qty * (mid_T - mid_t), which
splits exactly into two parts:
  adverse selection = sum side * qty * (mid_{min(t+L,T)} - mid_t)  (first L steps)
  later drift       = sum side * qty * (mid_T - mid_{min(t+L,T)})  (the rest)
The two can have opposite signs, so adverse selection is not bounded by
inventory PnL.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
import pandas as pd

HORIZONS = (1, 5, 10, 30, 60)
REQUIRED_COLUMNS = {"step", "side", "price", "qty", "cpty", "mid_at_fill"}


@dataclass
class Report:
    total_pnl: float
    spread_capture: float
    inventory_pnl: float
    adverse_selection: float  # inventory_pnl = adverse_selection + later_drift
    later_drift: float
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
    groups = [("all", fills)] + [(c, g) for c, g in fills.groupby("cpty", dropna=False)] if len(fills) else []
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
    if isinstance(L, bool) or not isinstance(L, (int, np.integer)) or L < 1:
        raise ValueError("L must be an integer >= 1 step")
    mids = mids.sort_values("step")
    if len(mids) < 2 or not np.array_equal(mids["step"].to_numpy(), np.arange(len(mids))):
        raise ValueError("mids must have exactly one row per step 0..T, with T >= 1")
    mid = mids["mid"].to_numpy(dtype=float)
    if not np.isfinite(mid).all():
        raise ValueError("mids must all be finite")
    T = len(mid) - 1
    fills = _validate_fills(fills, mid)
    if (q is None) != (cash is None):
        raise ValueError("pass both q and cash, or neither")
    if q is None:  # external log: rebuild from fills
        q, cash = rebuild_positions(fills, T)
    else:
        q_fills, cash_fills = rebuild_positions(fills, T)
        if len(q) != T + 1 or len(cash) != T + 1:
            raise ValueError("q and cash need one value per step 0..T")
        if not (np.array_equal(q, q_fills) and np.allclose(cash, cash_fills, rtol=0, atol=1e-6)):
            raise ValueError("q and cash must match the positions implied by the fills")

    side = fills["side"].to_numpy(dtype=float)
    qty = fills["qty"].to_numpy(dtype=float)
    steps = fills["step"].to_numpy(dtype=int)  # empty logs arrive as object dtype
    spread = math.fsum(side * (fills["mid_at_fill"].to_numpy(dtype=float) - fills["price"].to_numpy(dtype=float)) * qty)
    inventory = math.fsum(q[:-1] * np.diff(mid))
    after_L = mid[np.minimum(steps + L, T)]
    adverse = math.fsum(side * qty * (after_L - mid[steps]))
    later = math.fsum(side * qty * (mid[-1] - after_L))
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
        later_drift=later,
        markouts=markouts(fills, mid),
        fill_rate=fill_rate,
        avg_spread=avg_spread,
        max_abs_q=int(np.abs(q).max()),
        sharpe=sharpe,
        mtm=mtm,
    )


def _validate_fills(fills: pd.DataFrame, mid: np.ndarray) -> pd.DataFrame:
    """Check an external fill log against the schema; return it with numeric columns."""
    missing = REQUIRED_COLUMNS - set(fills.columns)
    if missing:
        raise ValueError(f"fill log is missing columns: {sorted(missing)}")
    if not len(fills):
        return fills
    T = len(mid) - 1
    step = fills["step"].to_numpy(dtype=float)
    if not (np.isfinite(step).all() and (step == np.round(step)).all() and ((0 <= step) & (step <= T)).all()):
        raise ValueError("every fill step must be an integer within the mids' 0..T range")
    if not fills["side"].isin([1, -1]).all():
        raise ValueError("fill side must be +1 (bought) or -1 (sold)")
    qty = fills["qty"].to_numpy(dtype=float)
    if not (np.isfinite(qty) & (qty > 0) & (qty == np.round(qty)) & (qty < 2**53)).all():
        raise ValueError("fill qty must be a positive integer")
    price = fills["price"].to_numpy(dtype=float)
    at_fill = fills["mid_at_fill"].to_numpy(dtype=float)
    if not (np.isfinite(price).all() and np.isfinite(at_fill).all()):
        raise ValueError("fill price and mid_at_fill must be finite")
    if not np.allclose(at_fill, mid[step.astype(int)], rtol=0, atol=1e-9):
        raise ValueError("mid_at_fill must equal the mid at the fill's step")
    return fills.assign(step=step.astype(int), side=fills["side"].astype(int), qty=qty.astype(int),
                        price=price, mid_at_fill=at_fill)


def analyze_sim(result) -> Report:
    """Convenience wrapper for a SimResult: uses the simulator's own q/cash."""
    s = result.steps
    return analyze(
        result.fills, s[["step", "mid"]], result.params.latency,
        q=s["q"].to_numpy(), cash=s["cash"].to_numpy(),
        lots_sent=result.lots_sent, quotes=s[["bid", "ask"]],
    )
