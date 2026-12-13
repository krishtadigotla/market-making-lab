"""Reproducible experiments for the README.

  python experiments.py --calibrate   # check the defaults meet the targets
  python experiments.py               # run E1-E3, write PNGs to results/

E1: naive (gamma = 0) vs inventory-aware MM as informed flow rises.
E2: PnL vs half-spread (the spread / fill-rate trade-off).
E3: markout curves by counterparty type.
"""

from __future__ import annotations

import argparse
import itertools
from dataclasses import replace
from pathlib import Path

import numpy as np
import pandas as pd

from mmlab.analysis import analyze_sim
from mmlab.sim import Params, run

RESULTS = Path(__file__).parent / "results"
P_INFORMED_SWEEP = (0.0, 0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.8, 1.0)
SPREAD_SWEEP = (1, 2, 3, 4, 5, 6)


def pnl_stats(p: Params, seeds) -> dict:
    """Mean/std of final PnL across seeds, plus mean Sharpe and inventory risk."""
    totals, sharpes, maxq, qstd = [], [], [], []
    for s in seeds:
        r = run(p, seed=s)
        rep = analyze_sim(r)
        totals.append(rep.total_pnl)
        sharpes.append(rep.sharpe or 0.0)
        maxq.append(rep.max_abs_q)
        qstd.append(float(r.steps["q"].std()))
    return {
        "pnl_mean": float(np.mean(totals)), "pnl_std": float(np.std(totals)),
        "sharpe": float(np.mean(sharpes)), "max_abs_q": float(np.mean(maxq)),
        "q_std": float(np.mean(qstd)),
    }


def e1(base: Params, seeds=range(20)) -> pd.DataFrame:
    rows = []
    for name, gamma in (("naive", 0.0), ("inventory", base.gamma)):
        for pi in P_INFORMED_SWEEP:
            rows.append({"strategy": name, "p_informed": pi,
                         **pnl_stats(replace(base, gamma=gamma, p_informed=pi), seeds)})
    return pd.DataFrame(rows)


def e2(base: Params, seeds=range(10)) -> pd.DataFrame:
    rows = []
    for hs in SPREAD_SWEEP:
        rows.append({"half_spread": hs, **pnl_stats(replace(base, gamma=0.0, half_spread=hs), seeds)})
    return pd.DataFrame(rows)


def e3(base: Params, seed=0) -> pd.DataFrame:
    rep = analyze_sim(run(replace(base, T=50_000), seed=seed))
    return rep.markouts.pivot(index="horizon", columns="cpty", values="markout")


def break_even(df: pd.DataFrame) -> float | None:
    """First p_informed where mean PnL turns negative (linear interpolation)."""
    x, y = df["p_informed"].to_numpy(), df["pnl_mean"].to_numpy()
    for i in range(1, len(x)):
        if y[i - 1] > 0 >= y[i]:
            return float(x[i - 1] + (x[i] - x[i - 1]) * y[i - 1] / (y[i - 1] - y[i]))
    return None


def check_targets(p: Params, seeds=range(5), verbose=True) -> dict:
    naive = pd.DataFrame([{"p_informed": pi, **pnl_stats(replace(p, gamma=0.0, p_informed=pi), seeds)}
                          for pi in P_INFORMED_SWEEP])
    spread = e2(p, seeds)
    be = break_even(naive)
    best_hs = int(spread.loc[spread["pnl_mean"].idxmax(), "half_spread"])
    skew_ticks = p.gamma * p.sigma**2 * (p.q_max / 2)
    ok = {
        "break_even_in_sweep": be is not None,
        "e2_interior_optimum_1_to_5": 1 <= best_hs <= 5 and best_hs not in (SPREAD_SWEEP[0], SPREAD_SWEEP[-1]),
        "skew_at_half_qmax_ge_1_tick": skew_ticks >= 1,
    }
    if verbose:
        print(f"naive break-even p_informed: {be}")
        print(f"E2 best half_spread: {best_hs} ticks")
        print(f"skew at q = Q_max/2: {skew_ticks:.2f} ticks")
        for name, passed in ok.items():
            print(f"  {'PASS' if passed else 'FAIL'}  {name}")
    return {"break_even": be, "best_half_spread": best_hs, "skew_ticks": skew_ticks, **ok}


def calibrate() -> None:
    """Small grid over the flow parameters; prints settings that meet all targets."""
    base = Params()
    print("Defaults:", base)
    check_targets(base)
    print("\nGrid search (5 seeds each):")
    hits = []
    for k, p_jump, lam in itertools.product((0.3, 0.5, 0.8), (0.01, 0.03), (0.8, 1.0)):
        p = replace(base, k=k, p_jump=p_jump, lam_noise=lam)
        res = check_targets(p, verbose=False)
        passed = all(res[n] for n in ("break_even_in_sweep", "e2_interior_optimum_1_to_5", "skew_at_half_qmax_ge_1_tick"))
        print(f"  k={k} p_jump={p_jump} lam_noise={lam}: break-even={res['break_even']} "
              f"best_hs={res['best_half_spread']} -> {'OK' if passed else '-'}")
        if passed:
            hits.append(p)
    print(f"\n{len(hits)} settings meet all targets.")


def plots(base: Params) -> None:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    RESULTS.mkdir(exist_ok=True)

    d1 = e1(base)
    d1.to_csv(RESULTS / "e1.csv", index=False)
    fig, (a, b) = plt.subplots(1, 2, figsize=(11, 4))
    for name, g in d1.groupby("strategy"):
        a.plot(g["p_informed"], g["pnl_mean"], marker="o", label=name)
        a.fill_between(g["p_informed"], g["pnl_mean"] - g["pnl_std"], g["pnl_mean"] + g["pnl_std"], alpha=0.2)
        b.plot(g["p_informed"], g["sharpe"], marker="o", label=name)
    a.axhline(0, color="grey", lw=0.8)
    a.set(xlabel="share of steps with an informed trader", ylabel="final PnL (ticks), mean ± std over 20 seeds",
          title="E1: PnL as informed flow rises")
    b.set(xlabel="share of steps with an informed trader", ylabel="per-step Sharpe", title="E1: risk-adjusted")
    a.legend(); b.legend(); fig.tight_layout(); fig.savefig(RESULTS / "e1.png", dpi=130); plt.close(fig)

    d2 = e2(base)
    d2.to_csv(RESULTS / "e2.csv", index=False)
    fig, ax = plt.subplots(figsize=(6, 4))
    ax.errorbar(d2["half_spread"], d2["pnl_mean"], yerr=d2["pnl_std"], marker="o", capsize=3)
    ax.set(xlabel="half-spread (ticks)", ylabel="final PnL (ticks)", title="E2: the spread trade-off (naive MM)")
    fig.tight_layout(); fig.savefig(RESULTS / "e2.png", dpi=130); plt.close(fig)

    d3 = e3(base)
    d3.to_csv(RESULTS / "e3.csv")
    fig, ax = plt.subplots(figsize=(6, 4))
    for col in d3.columns:
        ax.plot(d3.index, d3[col], marker="o", label=col)
    ax.axhline(0, color="grey", lw=0.8)
    ax.axvline(base.latency, color="grey", ls=":", lw=0.8)
    ax.set(xscale="log", xlabel="steps after fill", ylabel="markout per lot (ticks)", title="E3: who is toxic?")
    ax.legend(); fig.tight_layout(); fig.savefig(RESULTS / "e3.png", dpi=130); plt.close(fig)

    print("E1\n", d1.round(3).to_string(index=False))
    print("naive break-even:", break_even(d1[d1.strategy == "naive"]))
    print("inventory break-even:", break_even(d1[d1.strategy == "inventory"]))
    print("\nE2\n", d2.round(3).to_string(index=False))
    print("\nE3\n", d3.round(3).to_string())


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--calibrate", action="store_true")
    args = ap.parse_args()
    calibrate() if args.calibrate else plots(Params())
