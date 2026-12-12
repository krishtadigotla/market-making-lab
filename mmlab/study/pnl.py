"""Time-based markout and PnL analysis of a bot run (plan "Time-based analysis layer", "PnL identity
with fees", "Markout grouping").

Exact integers throughout: mids in half-ticks (best bid + best ask), sizes in units, so money is in
"half-tick × unit" until it is printed. The identity therefore holds exactly, not to a tolerance.

Grid: the mid is sampled every ``grid_ms`` (50 ms, the measured level-2 granularity) of exchange
time; the bucket mid M_k is the last valid mid at or before the bucket's end, carried forward
through invalid stretches. A fill at exchange time t sits in bucket k(t).

Per fill (side s = +1 bought / −1 sold, size q, price p, L = 1 s, and m = the exact mid at the
fill's exchange timestamp: the last level-2 mid stamped at or before the trade. Trades reach us
~25 ms after the book, so the book at the moment the print is *released* is usually later than the
fill; using it would push part of the adverse move into "spread capture".):
    spread capture     s·q·(m − p)
    bucketing          s·q·(M_k − m)
    adverse selection  s·q·(N_{k+L} − N_k)      N = M with gap jumps removed
    later drift        s·q·(N_K − N_{k+L})      K = last bucket of the run
    gap drift          s·q·(G_K − G_k)          G = cumulative mid jumps across feed gaps
and their sum is s·q·(M_K − p), the fill's contribution to cash + inventory × final mid. So
    total[tier] = spread capture + bucketing + adverse selection + later drift + gap drift − fees[tier]
exactly, per model. A gap jump is the move from the last mid before a feed gap to the first mid
after the resnapshot; markouts whose window contains one are dropped.
"""
from __future__ import annotations

import bisect
import math
from dataclasses import dataclass
from fractions import Fraction

from mmlab.engine.execution import MODELS, PRIMARY

from .spike import block_bootstrap_ci

GRID_MS = 50
ADVERSE_S = 1
HORIZONS_S = (1, 5, 10, 30)
COMPONENTS = ("spread_capture", "adverse_selection", "later_drift", "gap_drift", "bucketing")


@dataclass
class Grid:
    base_ns: int
    step_ns: int
    M: list  # bucket mid (half-ticks)
    G: list  # cumulative gap jumps
    jump: list  # bucket k holds a gap jump (M_k − M_{k−1} crosses a gap)

    def k(self, ts_ns: int) -> int:
        return min(max((ts_ns - self.base_ns) // self.step_ns, 0), len(self.M) - 1)

    @property
    def K(self) -> int:
        return len(self.M) - 1

    def N(self, k: int) -> int:
        return self.M[k] - self.G[k]

    def crosses_gap(self, k0: int, k1: int) -> bool:
        return any(self.jump[j] for j in range(k0 + 1, k1 + 1))


def build_grid(mids: list, gaps: list, grid_ms: int = GRID_MS) -> Grid:
    """``mids``: [(ts_ns, mid2)] at every valid level-2 event, in release order.
    ``gaps``: [(ts_ns, pos)] of feed gaps."""
    if not mids:
        raise ValueError("no valid mid in the run")
    step = grid_ms * 1_000_000
    base = mids[0][0] // step * step
    K = (max(t for t, _ in mids) - base) // step
    M = [None] * (K + 1)
    for t, m in mids:  # release order; exchange time is not strictly monotone across events
        M[(t - base) // step] = m
    jump = [False] * (K + 1)
    gap_ts = sorted(t for t, _ in gaps)
    times = [t for t, _ in mids]
    for g in gap_ts:
        i = bisect.bisect_right(times, g)
        if i < len(times):
            jump[(times[i] - base) // step] = True
    G = [0] * (K + 1)
    last = M[0]
    for k in range(K + 1):
        if M[k] is None:
            M[k] = last
        if k:
            G[k] = G[k - 1] + (M[k] - M[k - 1] if jump[k] else 0)
        last = M[k]
    return Grid(base, step, M, G, jump)


def _usd(v, scale, half: bool = True) -> Fraction:
    return Fraction(v, (2 if half else 1) * 10 ** (scale.price_decimals + scale.size_decimals))


def dec(v: Fraction | int | None, places: int = 6) -> str | None:
    if v is None:
        return None
    q = round(Fraction(v) * 10**places)
    sign = "-" if q < 0 else ""
    whole, frac = divmod(abs(q), 10**places)
    return f"{sign}{whole}.{str(frac).rjust(places, '0')}"


def terciles(sizes: list) -> tuple[int, int]:
    s = sorted(sizes)
    return s[len(s) // 3], s[2 * len(s) // 3]


def size_bucket(size: int, cuts: tuple[int, int]) -> str:
    return "small" if size <= cuts[0] else ("medium" if size <= cuts[1] else "large")


def mid_at(mids: list, ts_ns: int) -> int | None:
    """Last valid mid stamped at or before ``ts_ns`` (``mids`` sorted by time)."""
    i = bisect.bisect_right(mids, (ts_ns, float("inf"))) - 1
    return mids[i][1] if i >= 0 else None


def fill_rows(st, fills: list, grid: Grid) -> list[dict]:
    """Per fill: exact components (half-tick·unit ints) and markouts."""
    Lb = math.ceil(ADVERSE_S * 1000 / (grid.step_ns / 1e6))
    cuts = terciles(st.trade_sizes) if st.trade_sizes else (0, 0)
    rows = []
    for f in fills:
        s = 1 if f.side == "buy" else -1
        q, p2 = f.size, 2 * f.price
        k = grid.k(f.ts_exch_ns)
        m = mid_at(st.mids, f.ts_exch_ns)
        if m is None:
            m = f.mid2 if f.mid2 is not None else grid.M[k]
        a = min(k + Lb, grid.K)
        comp = {
            "spread_capture": s * q * (m - p2),
            "bucketing": s * q * (grid.M[k] - m),
            "adverse_selection": s * q * (grid.N(a) - grid.N(k)),
            "later_drift": s * q * (grid.N(grid.K) - grid.N(a)),
            "gap_drift": s * q * (grid.G[grid.K] - grid.G[k]),
        }
        marks = {}
        for h in HORIZONS_S:
            kh = k + math.ceil(h * 1000 / (grid.step_ns / 1e6))
            if kh > grid.K or grid.crosses_gap(k, kh):
                marks[h] = None
            else:
                marks[h] = (s * (grid.M[kh] - p2), grid.M[kh])
        rows.append({"fill": f, "s": s, "k": k, "mid2": m, "components": comp, "marks": marks,
                     "bucket": size_bucket(f.trade_size, cuts), "adverse_matured": k + Lb <= grid.K})
    return rows


def _mtm_series(fills, grid: Grid, rates: dict, step_s: int = 1) -> dict:
    """MTM PnL per tier at each ``step_s`` boundary of exchange time (half-tick·unit)."""
    per = step_s * 1_000_000_000 // grid.step_ns
    fs = sorted(fills, key=lambda f: f.ts_exch_ns)
    out = {t: [] for t in rates}
    inv = cash2 = 0
    fees = {t: Fraction(0) for t in rates}
    i = 0
    for k in range(0, grid.K + 1, per):
        end = grid.base_ns + (k + 1) * grid.step_ns
        while i < len(fs) and fs[i].ts_exch_ns < end:
            f = fs[i]
            s = 1 if f.side == "buy" else -1
            inv += s * f.size
            cash2 -= 2 * s * f.size * f.price
            for t, r in rates.items():
                fees[t] += 2 * f.size * f.price * r
            i += 1
        for t in rates:
            out[t].append(cash2 + inv * grid.M[k] - fees[t])
    return out


def _mean(xs):
    return sum(xs) / len(xs) if xs else None


def analyze_run(result, product: str | None = None) -> dict:
    """The full report of one run: per model PnL with components and band, markouts, desk metrics."""
    desk = result.desk
    product = product or next(iter(desk.products))
    st = desk.products[product]
    sc = st.scale
    grid = build_grid(st.mids, st.gaps)
    rates = desk.rates
    minutes = st.valid_ns / 60e9 if st.valid_ns else None
    models = {}
    rows_by_model = {}
    for m in MODELS:
        fills = [f for f in desk.fills if f.model == m and f.product == product]
        rows = fill_rows(st, fills, grid)
        rows_by_model[m] = rows
        L = st.ledgers[m]
        comp = {c: sum(r["components"][c] for r in rows) for c in COMPONENTS}
        gross2 = sum(comp.values())
        fees2 = {t: 2 * L.fees[t] for t in rates}
        total = {t: _usd(gross2 - fees2[t], sc) for t in rates}
        volume = _usd(L.volume, sc, half=False)
        mtm = _mtm_series(fills, grid, rates)
        desk_m = {}
        for t in rates:
            series = [_usd(v, sc) for v in mtm[t]]
            diffs = [float(b - a) for a, b in zip(series, series[1:])]
            sd = (sum((d - sum(diffs) / len(diffs)) ** 2 for d in diffs) / (len(diffs) - 1)) ** 0.5 if len(diffs) > 1 else 0
            peak, mdd = Fraction(0), Fraction(0)
            for v in series:
                peak = max(peak, v)
                mdd = max(mdd, peak - v)
            desk_m[t] = {
                "fees_bps": float(_usd(fees2[t], sc) / volume * 10_000) if volume else None,
                "pnl_per_1m": float(total[t] / volume * 1_000_000) if volume else None,
                "sharpe_1s": (sum(diffs) / len(diffs)) / sd if sd else None,
                "max_drawdown_usd": dec(mdd),
            }
        mk = {}
        for h in HORIZONS_S:
            vals = [(r["fill"].ts_exch_ns, r["marks"][h][0] / (2 * r["fill"].price) * 10_000)
                    for r in rows if r["marks"][h] is not None]
            mk[str(h)] = {
                "n": len(vals),
                "mean_bps": round(_mean([v for _, v in vals]), 4) if len(vals) >= 5 else None,
                "ci95_bps": [round(x, 4) for x in block_bootstrap_ci(vals)] if len(vals) >= 5 and block_bootstrap_ci(vals) else None,
                "dropped": sum(1 for r in rows if r["marks"][h] is None),
            }
        models[m] = {
            "fills": L.fills,
            "inventory": dec(Fraction(L.inv, 10 ** sc.size_decimals), sc.size_decimals),
            "volume_usd": dec(volume),
            "components_usd": {c: dec(_usd(v, sc)) for c, v in comp.items()},
            "gross_usd": dec(_usd(gross2, sc)),
            "fees_usd": {t: dec(_usd(v, sc)) for t, v in fees2.items()},
            "total_usd": {t: dec(v) for t, v in total.items()},
            "realized_usd": dec(_usd(L.realized, sc, half=False)),
            "breakeven_maker_bps": float(_usd(gross2, sc) / volume * 10_000) if volume else None,
            "markouts": mk,
            "fill_rate_per_min": L.fills / minutes if minutes else None,
            "desk": desk_m,
            "_exact": {"gross2": gross2, "fees2": fees2, "components2": comp},
        }
    band = {}
    for t in rates:
        vals = {m: Fraction(models[m]["_exact"]["gross2"] - models[m]["_exact"]["fees2"][t]) for m in MODELS}
        lo = min(vals, key=vals.get)
        hi = max(vals, key=vals.get)
        band[t] = {"min": dec(_usd(vals[lo], sc)), "min_model": lo, "max": dec(_usd(vals[hi], sc)),
                   "max_model": hi, "primary": dec(_usd(vals[PRIMARY], sc))}
    groups = {}
    for b in ("small", "medium", "large"):
        rows = [r for r in rows_by_model[PRIMARY] if r["bucket"] == b]
        groups[b] = {}
        for h in HORIZONS_S:
            vals = [r["marks"][h][0] / (2 * r["fill"].price) * 10_000 for r in rows if r["marks"][h] is not None]
            groups[b][str(h)] = {"n": len(vals), "mean_bps": round(_mean(vals), 4) if len(vals) >= 5 else None}
    return {
        "session": result.session,
        "product": product,
        "params": st.params.public(sc),
        "fee_table": {k: desk.fee_table.get(k) for k in ("verified", "retrieved", "source", "override", "superseded")},
        "fee_rates_bps": {t: float(r * 10_000) for t, r in rates.items()},
        "grid_ms": grid.step_ns // 1_000_000,
        "valid_minutes": minutes,
        "two_sided_uptime": st.two_sided_ns / st.valid_ns if st.valid_ns else None,
        "gaps": len(st.gaps),
        "kill": {**desk.kill},
        "alerts": {code: sum(n for (c, _), n in desk.alert_counts.items() if c == code)
                   for code in sorted({c for c, _ in desk.alert_counts})},
        "alerts_shown": len(desk.alerts),
        "models": models,
        "band": band,
        "vs_published_tiers": _vs_tiers(desk.fee_table, models),
        "markouts_by_aggressor_size": groups,
    }


def _vs_tiers(fee_table: dict, models: dict) -> dict | None:
    """Breakeven maker fee against the published ladder: the gap to the best real tier
    (negative = it would take a rebate no tier offers) and which tiers break even."""
    from mmlab.engine.bot import best_tier, tiers_at_or_below

    best = best_tier(fee_table)
    if best is None:
        return None
    out = {"best_tier": best["name"], "best_maker_bps": best["maker_bps"], "verified": bool(fee_table.get("verified")),
           "models": {}}
    for m, r in models.items():
        be = r["breakeven_maker_bps"]
        out["models"][m] = {"gap_to_best_bps": None if be is None else be - best["maker_bps"],
                            "tiers_breaking_even": tiers_at_or_below(fee_table, be)}
    return out


def public(report: dict) -> dict:
    """The report without exact internals (JSON-safe)."""
    out = {**report, "models": {m: {k: v for k, v in r.items() if not k.startswith("_")}
                                for m, r in report["models"].items()}}
    return out
