"""The paper market maker: strategy, per-model ledgers, limits, kill switch and gap policy.

Runs in exchange time on the release order, so a session with the same params and controls
always produces the same fills (plan "Deterministic event clock").

- **Strategy.** Fair value = microprice of the touch. Quotes join the touch, leaning away from
  inventory by ``skew_bps_per_unit`` × inventory (bps of fair value) and widening to at least
  ``min_half_spread_bps``; they never improve the touch. A quote whose wanted price changes is
  cancelled (cancel latency) and replaced (order latency).
- **Primary drives state.** Only the probabilistic model's fills set inventory, skew and limits;
  pessimistic and optimistic are shadow ledgers of the same orders (plan "Which model drives the
  bot").
- **Position limit.** A side's quote size is capped so that primary inventory plus every open
  order on that side (including ones still cancelling) stays within ``max_position``.
- **Max loss.** If any model's total PnL at ``risk_tier`` falls to −``max_loss_usd`` or below, the
  kill switch engages (by "max_loss").
- **Kill.** Halts every product; resting orders are cancelled with cancel latency and can still
  fill meanwhile. Resume (confirmed) restarts quoting at the back of the queue.
- **Feed gap.** All orders are pulled instantly (labelled exception), quoting halts; after the next
  snapshot the product waits ``settle_s`` of exchange time, then quotes again.
"""
from __future__ import annotations

import math
import tomllib
from dataclasses import dataclass, field
from fractions import Fraction
from pathlib import Path

from mmlab.feed.events import BookSnapshot, BookUpdate, Control, FeedGap, Heartbeat, Trades, replay_events
from mmlab.feed.products import Scale, scale_for, to_fixed
from mmlab.feed.session import read_meta

from .execution import MODELS, PRIMARY, ExecutionEngine, Fill

ROOT = Path(__file__).resolve().parents[2]
BOT_CONFIG = ROOT / "config" / "bot.toml"
FEES_CONFIG = ROOT / "config" / "fees.toml"


class BotConfigError(ValueError):
    """MM-BOT-001: missing or invalid bot parameter."""


@dataclass(frozen=True)
class BotParams:
    quote_size: int  # units
    max_position: int  # units
    order_latency_ns: int
    cancel_latency_ns: int
    max_loss_usd: Fraction
    risk_tier: str
    skew_bps_per_unit: Fraction
    min_half_spread_bps: Fraction
    settle_ns: int

    def public(self, scale: Scale) -> dict:
        return {
            "quote_size": scale.size_str(self.quote_size), "max_position": scale.size_str(self.max_position),
            "order_latency_ms": self.order_latency_ns / 1e6, "cancel_latency_ms": self.cancel_latency_ns / 1e6,
            "max_loss_usd": str(self.max_loss_usd), "risk_tier": self.risk_tier,
            "skew_bps_per_unit": str(self.skew_bps_per_unit), "min_half_spread_bps": str(self.min_half_spread_bps),
            "settle_s": self.settle_ns / 1e9,
        }


def load_params(product: str, overrides: dict | None = None, path: Path = BOT_CONFIG) -> BotParams:
    with open(path, "rb") as fh:
        cfg = tomllib.load(fh)
    if product not in cfg:
        raise BotConfigError(f"MM-BOT-001: no [{product}] section in {path}")
    p = {**cfg.get("defaults", {}), **cfg[product], **(overrides or {})}
    sc = scale_for(product)
    try:
        return BotParams(
            quote_size=to_fixed(str(p["quote_size"]), sc.size_decimals),
            max_position=to_fixed(str(p["max_position"]), sc.size_decimals),
            order_latency_ns=round(float(p["order_latency_ms"]) * 1e6),
            cancel_latency_ns=round(float(p["cancel_latency_ms"]) * 1e6),
            max_loss_usd=Fraction(str(p["max_loss_usd"])),
            risk_tier=str(p["risk_tier"]),
            skew_bps_per_unit=Fraction(str(p["skew_bps_per_unit"])),
            min_half_spread_bps=Fraction(str(p["min_half_spread_bps"])),
            settle_ns=round(float(p["settle_s"]) * 1e9),
        )
    except (KeyError, ValueError) as e:
        raise BotConfigError(f"MM-BOT-001: bad bot parameter for {product}: {e}") from e


def load_fee_table(session: Path | None = None, path: Path | None = None) -> dict:
    """The session's stored table (plan: replay uses the table captured at record time), unless an
    explicit file is given (labelled override)."""
    if path is not None:
        with open(path, "rb") as fh:
            t = tomllib.load(fh)
        return {**t, "override": str(path)}
    with open(FEES_CONFIG, "rb") as fh:
        current = tomllib.load(fh)
    if session is not None:
        stored = read_meta(session).get("fee_table")
        if stored:
            if stored.get("verified") or not current.get("verified"):
                return stored
            # The stored table was a placeholder; the schedule has since been verified.
            return {**current, "superseded": f"unverified table stored at record time ({stored.get('retrieved')})"}
    return current


def best_tier(fee_table: dict) -> dict | None:
    """The published tier with the lowest maker fee (first listed wins a tie)."""
    ladder = fee_table.get("ladder") or []
    return min(ladder, key=lambda t: t["maker_bps"]) if ladder else None


def tiers_at_or_below(fee_table: dict, breakeven_bps: float | None) -> list[str]:
    """Published tiers whose maker fee is low enough to break even at ``breakeven_bps``."""
    if breakeven_bps is None:
        return []
    return [t["name"] for t in fee_table.get("ladder") or [] if t["maker_bps"] <= breakeven_bps]


# ---- money -----------------------------------------------------------------------------
# Money is exact: Fraction in "price tick × size unit" (USD × 10^(price_decimals+size_decimals)).

@dataclass
class Ledger:
    tiers: dict  # tier -> maker fee rate (Fraction, e.g. 50 bps -> 1/200)
    inv: int = 0
    cash: int = 0
    volume: int = 0
    fills: int = 0
    fees: dict = field(default_factory=dict)
    realized: Fraction = Fraction(0)
    cost: Fraction = Fraction(0)  # cost basis of the open position (signed)

    def __post_init__(self):
        self.fees = {t: Fraction(0) for t in self.tiers}

    def apply(self, f: Fill) -> None:
        s = 1 if f.side == "buy" else -1
        notional = f.price * f.size
        self.cash -= s * notional
        self.volume += notional
        self.fills += 1
        for t, rate in self.tiers.items():
            self.fees[t] += notional * rate
        # average-cost realized PnL
        q = s * f.size
        if self.inv == 0 or (self.inv > 0) == (q > 0):
            self.cost += q * f.price
        else:
            closed = min(abs(q), abs(self.inv))
            avg = self.cost / self.inv
            self.realized += closed * (f.price - avg) * (1 if self.inv > 0 else -1)
            self.cost -= avg * closed * (1 if self.inv > 0 else -1)
            rest = abs(q) - closed
            if rest:
                self.cost = Fraction(s * rest * f.price)
        self.inv += q

    def gross(self, mid2: int) -> Fraction:
        return self.cash + Fraction(self.inv * mid2, 2)

    def total(self, tier: str, mid2: int) -> Fraction:
        return self.gross(mid2) - self.fees[tier]

    def unrealized(self, mid2: int) -> Fraction:
        return Fraction(self.inv * mid2, 2) - self.cost


def fee_rates(fee_table: dict) -> dict:
    return {t: Fraction(str(v["maker_bps"])) / 10_000 for t, v in fee_table["tiers"].items()}


@dataclass
class Alert:
    ts_exch_ns: int
    pos: int
    level: str  # info | warn | halt
    code: str
    product: str | None
    message: str
    repeats: int = 0  # occurrences folded into this alert since the previous one of its kind


# Codes that can fire many times a minute. One alert per (code, product) per window of exchange time;
# the rest are counted (Desk.alert_counts, desk frames) and folded into the next alert's ``repeats``.
NOISY_ALERTS = frozenset({"LIMIT", "POST_ONLY_REJECT"})
ALERT_WINDOW_NS = 60 * 1_000_000_000


@dataclass
class ProductState:
    product: str
    scale: Scale
    params: BotParams
    engine: ExecutionEngine
    ledgers: dict
    halted: str | None = None  # None | feed_gap | settle
    settle_until_ns: int = 0
    limit_hit: dict = field(default_factory=lambda: {"buy": False, "sell": False})
    mids: list = field(default_factory=list)  # (ts_ns, mid2) at each valid level2 event
    gaps: list = field(default_factory=list)  # (ts of gap, pos)
    trade_sizes: list = field(default_factory=list)  # every market trade's size (markout terciles)
    valid_ns: int = 0
    two_sided_ns: int = 0
    _last_ns: int | None = None

    @property
    def mid2(self) -> int | None:
        b = self.engine.book
        bb, ba = b.best_bid(), b.best_ask()
        return bb + ba if b.valid and bb is not None and ba is not None else None


class Desk:
    """Every product the bot quotes, one shared kill switch."""

    def __init__(self, params: dict, fee_table: dict, match_tolerance_ns: int | None = None):
        self.fee_table = fee_table
        self.rates = fee_rates(fee_table)
        self.products: dict[str, ProductState] = {}
        for product, p in params.items():
            if p.risk_tier not in self.rates:
                raise BotConfigError(f"MM-BOT-001: risk_tier {p.risk_tier!r} not in fee table {sorted(self.rates)}")
            self.products[product] = ProductState(
                product, scale_for(product), p,
                ExecutionEngine(product, p.order_latency_ns, p.cancel_latency_ns,
                                **({"match_tolerance_ns": match_tolerance_ns} if match_tolerance_ns is not None else {})),
                {m: Ledger(self.rates) for m in MODELS})
        self.kill = {"engaged": False, "reason": None, "since_ns": None, "by": None}
        self.fills: list[Fill] = []
        self.alerts: list[Alert] = []  # what is shown (noisy codes aggregated)
        self.alert_counts: dict[tuple, int] = {}  # (code, product) -> every occurrence
        self._alert_last: dict[tuple, int] = {}
        self._alert_held: dict[tuple, int] = {}
        self.now_ns = 0
        self.pos = 0

    # ---- controls ----------------------------------------------------------------------
    def engage_kill(self, by: str, reason: str) -> None:
        if self.kill["engaged"]:
            return
        self.kill = {"engaged": True, "reason": reason, "since_ns": self.now_ns, "by": by}
        for st in self.products.values():
            for o in st.engine.open_orders():
                st.engine.cancel(o)
        self._alert("halt", "MAX_LOSS" if by == "max_loss" else "KILL", None, f"quoting halted: {reason}")

    def resume(self) -> None:
        if not self.kill["engaged"]:
            return
        self.kill = {"engaged": False, "reason": None, "since_ns": None, "by": None}
        self._alert("info", "RESUME", None, "quoting resumed; orders rejoin at the back of the queue")

    def control(self, action: dict) -> None:
        a = action.get("action")
        if a == "kill":
            self.engage_kill("user", "kill switch")
        elif a == "resume":
            self.resume()

    # ---- events ------------------------------------------------------------------------
    def on_event(self, ev) -> list[Fill]:
        """Apply one market event; returns the fills it caused (all models)."""
        if isinstance(ev, Heartbeat):
            return []
        self.pos = ev.pos
        if isinstance(ev, Control):  # recorded in live mode; replays identically
            self.control({"action": ev.action})
            return []
        if isinstance(ev, FeedGap):
            for st in self.products.values():
                st.engine.on_gap(ev)
                st.halted = "feed_gap"
                st.gaps.append((self.now_ns, ev.pos))
                self._alert("warn", "FEED_GAP", st.product, f"feed gap ({ev.reason}): orders pulled instantly, quoting halted")
            return []
        st = self.products.get(ev.product)
        if st is None:
            return []
        fills: list[Fill] = []
        if isinstance(ev, BookSnapshot):
            st.engine.on_snapshot(ev)
            if st.halted == "feed_gap" or st.gaps:
                st.halted = "settle"
                st.settle_until_ns = st.engine.now_ns + st.params.settle_ns
        elif isinstance(ev, BookUpdate):
            st.engine.on_update(ev)
        elif isinstance(ev, Trades):
            st.trade_sizes += [t.size for t in ev.trades]
            fills = st.engine.on_trades(ev)
            for f in fills:
                st.ledgers[f.model].apply(f)
            self.fills += fills
        self.now_ns = max(self.now_ns, st.engine.now_ns)
        self._account_time(st)
        if isinstance(ev, (BookSnapshot, BookUpdate)) and st.mid2 is not None:
            # level-2 exchange times are monotone (first-recording finding), so this list is sorted
            st.mids.append((ev.ts_exch_ns if ev.ts_exch_ns is not None else st.engine.now_ns, st.mid2))
        if st.halted == "settle" and st.engine.now_ns >= st.settle_until_ns and st.engine.book.valid:
            st.halted = None
            self._alert("info", "SETTLE", st.product, "book resnapshotted and settled: quoting resumes")
        self._check_loss()
        if isinstance(ev, (BookSnapshot, BookUpdate)) or fills:
            self._quote(st)
        return fills

    def _account_time(self, st: ProductState) -> None:
        now = st.engine.now_ns
        if st._last_ns is not None and now > st._last_ns and st.engine.book.valid:
            dt = now - st._last_ns
            st.valid_ns += dt
            live = {o.side for o in st.engine.open_orders() if o.state == "live"}
            if live == {"buy", "sell"}:
                st.two_sided_ns += dt
        st._last_ns = now

    def _check_loss(self) -> None:
        if self.kill["engaged"]:
            return
        for st in self.products.values():
            mid2 = st.mid2
            if mid2 is None:
                continue
            limit = st.params.max_loss_usd * 10 ** (st.scale.price_decimals + st.scale.size_decimals)
            worst = min(st.ledgers[m].total(st.params.risk_tier, mid2) for m in MODELS)
            if worst <= -limit:
                self.engage_kill("max_loss", f"{st.product} PnL reached -{st.params.max_loss_usd} USD "
                                             f"at {st.params.risk_tier} fees (min across models)")
                return

    # ---- strategy ----------------------------------------------------------------------
    def wanted(self, st: ProductState) -> dict:
        """Price and size wanted per side (None = do not quote)."""
        out = {"buy": None, "sell": None}
        b = st.engine.book
        if self.kill["engaged"] or st.halted or not b.valid:
            return out
        bb, ba = b.best_bid(), b.best_ask()
        if bb is None or ba is None or bb >= ba:
            return out
        qb, qa = b.bids[bb], b.asks[ba]
        fair = Fraction(bb * qa + ba * qb, qa + qb)  # microprice, ticks
        p = st.params
        inv = st.ledgers[PRIMARY].inv
        shift = Fraction(inv, 10 ** st.scale.size_decimals) * p.skew_bps_per_unit * fair / 10_000
        half = p.min_half_spread_bps * fair / 10_000
        bid = min(bb, math.floor(fair - half - shift), ba - 1)
        ask = max(ba, math.ceil(fair + half - shift), bb + 1)
        for side, price in (("buy", bid), ("sell", ask)):
            sign = 1 if side == "buy" else -1
            others = sum(o.remaining[PRIMARY] for o in st.engine.open_orders(side) if o.active[PRIMARY])
            room = p.max_position - sign * inv - others
            # an order already resting at the wanted price keeps its place: count its size as room
            keep = [o for o in st.engine.open_orders(side) if o.state in ("pending", "live") and o.price == price]
            room += sum(o.remaining[PRIMARY] for o in keep)
            size = min(p.quote_size, room)
            limited = size < p.quote_size
            if limited != st.limit_hit[side]:
                st.limit_hit[side] = limited
                if limited:
                    self._alert("warn", "LIMIT", st.product, f"{side} quote capped by max position {st.scale.size_str(p.max_position)}")
            out[side] = (price, size) if size > 0 else None
        return out

    def _quote(self, st: ProductState) -> None:
        want = self.wanted(st)
        for side in ("buy", "sell"):
            w = want[side]
            active = [o for o in st.engine.open_orders(side) if o.state in ("pending", "live")]
            keep = None
            for o in active:
                if w is not None and keep is None and o.price == w[0]:
                    keep = o
                else:
                    st.engine.cancel(o)
            if w is not None and keep is None:
                st.engine.place(side, w[0], w[1])
        rejects = st.engine.rejects
        if rejects and rejects != getattr(st, "_rejects_seen", 0):
            st._rejects_seen = rejects
            self._alert("info", "POST_ONLY_REJECT", st.product, "an order would have crossed when it went live and was rejected")

    def _alert(self, level, code, product, message) -> None:
        key = (code, product)
        self.alert_counts[key] = self.alert_counts.get(key, 0) + 1
        if code in NOISY_ALERTS:
            last = self._alert_last.get(key)
            if last is not None and self.now_ns - last < ALERT_WINDOW_NS:
                self._alert_held[key] = self._alert_held.get(key, 0) + 1
                return
            self._alert_last[key] = self.now_ns
            held = self._alert_held.pop(key, 0)
            if held:
                message += f" ({held} more since the last {code} alert)"
            self.alerts.append(Alert(self.now_ns, self.pos, level, code, product, message, held))
            return
        self.alerts.append(Alert(self.now_ns, self.pos, level, code, product, message))


@dataclass
class RunResult:
    session: str
    desk: Desk
    events: int


def run_session(session: str | Path, overrides: dict | None = None, controls: list | None = None,
                fee_table_path: Path | None = None, max_pos: int | None = None,
                match_tolerance_ns: int | None = None) -> RunResult:
    """Run the bot over a recorded session. ``controls``: [(release_pos, {"action": ...}), ...]."""
    session = Path(session)
    meta = read_meta(session)
    params = {p: load_params(p, overrides) for p in meta["products"]}
    desk = Desk(params, load_fee_table(session, fee_table_path), match_tolerance_ns)
    pending = sorted(controls or [], key=lambda c: c[0])
    n = 0
    for ev in replay_events(session):
        if max_pos is not None and ev.pos > max_pos:
            break
        while pending and pending[0][0] <= ev.pos:
            desk.control(pending.pop(0)[1])
        desk.on_event(ev)
        n += 1
    return RunResult(str(session), desk, n)
