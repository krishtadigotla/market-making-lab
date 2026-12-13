"""Market-maker simulator.

One market maker (MM) quotes a bid and an ask around a public reference mid
P_t that lags the true value V_t by L steps. Noise traders send market
orders at a rate that falls as the MM's quotes get worse (Avellaneda-Stoikov
arrival intensity). Informed traders see V_t before the mid does and pick
off stale quotes. That latency gap is where adverse selection comes from.

Time runs t = 1..T. t = 0 is the starting state: no fills, q = cash = 0,
and P_0 = V_0. "Mid" everywhere means P_t.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from mmlab.lob import BUY, SELL, OrderBook

MM = "mm"


@dataclass(frozen=True)
class Params:
    """Every default lives here. Values chosen by `experiments.py --calibrate`."""

    sigma: float = 1.0  # stdev of the true value's per-step move, in ticks
    jump_size: float = 4.0  # size of an occasional news jump, in ticks
    p_jump: float = 0.03  # chance of a jump each step
    latency: int = 15  # L: the public mid shows V with an L-step lag
    lam_noise: float = 1.0  # noise orders per step if quoted exactly at the mid
    k: float = 0.5  # how fast noise flow falls off per tick of quote distance
    p_informed: float = 0.3  # chance an informed trader arrives each step
    informed_size: int = 1  # lots an informed trader tries to take
    half_spread: int = 3  # ticks from the quote centre to each side (E2 optimum)
    gamma: float = 0.3  # inventory aversion; 0 means the naive MM. 0.3*1^2*5 = 1.5 ticks of skew at q = 5
    q_max: int = 10  # hard inventory limit for both strategies
    T: int = 10_000  # steps per run
    v0: float = 100.0  # starting true value, in ticks

    def __post_init__(self) -> None:
        for name in ("half_spread", "latency", "T", "q_max", "informed_size"):
            if isinstance(getattr(self, name), bool):
                raise ValueError(f"{name} must be an integer, not a bool")
        floats = (self.sigma, self.jump_size, self.p_jump, self.lam_noise, self.k,
                  self.p_informed, self.gamma, self.v0)
        if not all(math.isfinite(x) for x in floats):
            raise ValueError("float parameters must be finite")
        if not isinstance(self.half_spread, int) or self.half_spread < 1:
            raise ValueError("half_spread must be an integer >= 1 tick")
        if not isinstance(self.latency, int) or self.latency < 1:
            raise ValueError("latency must be an integer >= 1 step")
        if not isinstance(self.T, int) or self.T < 1:
            raise ValueError("T must be an integer >= 1")
        if not 0.0 <= self.p_informed <= 1.0 or not 0.0 <= self.p_jump <= 1.0:
            raise ValueError("probabilities must be in [0, 1]")
        if not isinstance(self.q_max, int) or self.q_max < 1:
            raise ValueError("q_max must be an integer >= 1")
        if not isinstance(self.informed_size, int) or self.informed_size < 1:
            raise ValueError("informed_size must be an integer >= 1")
        if self.sigma < 0 or self.lam_noise < 0 or self.k < 0 or self.gamma < 0:
            raise ValueError("sigma, lam_noise, k and gamma must be >= 0")


@dataclass
class SimResult:
    params: Params
    seed: int
    fills: pd.DataFrame  # step, side (+1 MM bought / -1 MM sold), price, qty, cpty, mid_at_fill
    steps: pd.DataFrame  # step 0..T: mid, value, q, cash, bid, ask
    lots_sent: int  # market-order lots actually sent to the book
    lots_unfilled: int  # of those, lots discarded unfilled
    extra: dict = field(default_factory=dict)


def round_tick(x: float) -> int:
    """Round half up (avoids Python's banker's rounding)."""
    return math.floor(x + 0.5)


def quote(mid: float, q: int, p: Params) -> tuple[int | None, int | None]:
    """Bid and ask for the MM. The centre is the reservation price
    r = mid - gamma * q * sigma^2: long inventory lowers both quotes so we
    sell more and buy less. gamma = 0 is the naive MM (quotes around mid)."""
    centre = round_tick(mid - p.gamma * q * p.sigma**2)
    bid: int | None = centre - p.half_spread
    ask: int | None = centre + p.half_spread
    if q >= p.q_max:
        bid = None  # buying more would grow |q| past the limit
    if q <= -p.q_max:
        ask = None
    return bid, ask


def true_value_path(p: Params, rng: np.random.Generator) -> np.ndarray:
    moves = rng.normal(0.0, p.sigma, p.T)
    jumps = (rng.random(p.T) < p.p_jump) * rng.choice((-1.0, 1.0), p.T) * p.jump_size
    return p.v0 + np.concatenate(([0.0], np.cumsum(moves + jumps)))


def run(p: Params = Params(), seed: int = 0) -> SimResult:
    rng = np.random.default_rng(seed)
    V = true_value_path(p, rng)
    L = p.latency
    P = np.array([V[t - L] if t >= L else p.v0 for t in range(p.T + 1)])

    book = OrderBook()
    q, cash = 0, 0.0
    fills: list[tuple] = []
    q_hist, cash_hist = [0], [0.0]
    bid_hist: list[float] = [np.nan]
    ask_hist: list[float] = [np.nan]
    sent = unfilled = 0
    rate_side = p.lam_noise / 2

    for t in range(1, p.T + 1):
        mid = P[t]
        book.cancel_all(MM)
        bid, ask = quote(mid, q, p)
        if bid is not None:
            book.add_limit(BUY, bid, 1, MM)
        if ask is not None:
            book.add_limit(SELL, ask, 1, MM)

        # Noise flow thins out as quotes move away from the mid. On an
        # unquoted side, orders still arrive at the half-spread rate and are
        # discarded, so the unfilled count shows the flow we are missing.
        d_ask = (ask - mid) if ask is not None else p.half_spread
        d_bid = (mid - bid) if bid is not None else p.half_spread
        arrivals = [("noise", BUY)] * rng.poisson(rate_side * math.exp(-p.k * d_ask))
        arrivals += [("noise", SELL)] * rng.poisson(rate_side * math.exp(-p.k * d_bid))
        if rng.random() < p.p_informed:
            arrivals.append(("informed", 0))
        order = rng.permutation(len(arrivals))

        for i in order:
            cpty, side = arrivals[i]
            qty = 1
            if cpty == "informed":
                side, qty = _informed_side(book, V[t]), p.informed_size
                if side == 0:
                    continue  # no edge against current quotes: sends nothing
            trades, left = book.market(side, qty, cpty)
            sent += qty
            unfilled += left
            for tr in trades:
                mm_side = -tr.aggressor_side
                fills.append((t, mm_side, tr.price, tr.qty, cpty, mid))
                q += mm_side * tr.qty
                cash -= mm_side * tr.price * tr.qty

        q_hist.append(q)
        cash_hist.append(cash)
        bid_hist.append(np.nan if bid is None else bid)
        ask_hist.append(np.nan if ask is None else ask)

    fills_df = pd.DataFrame(fills, columns=["step", "side", "price", "qty", "cpty", "mid_at_fill"])
    steps_df = pd.DataFrame(
        {"step": np.arange(p.T + 1), "mid": P, "value": V, "q": q_hist,
         "cash": cash_hist, "bid": bid_hist, "ask": ask_hist}
    )
    return SimResult(p, seed, fills_df, steps_df, sent, unfilled)


def _informed_side(book: OrderBook, value: float) -> int:
    """Buy if the true value is above the best ask, sell if below the best
    bid, otherwise do nothing. Only sides that exist are considered."""
    ask, bid = book.best_ask(), book.best_bid()
    buy_edge = value - ask if ask is not None else 0.0
    sell_edge = bid - value if bid is not None else 0.0
    if buy_edge <= 0 and sell_edge <= 0:
        return 0
    return BUY if buy_edge >= sell_edge else SELL
