"""Builds stream-format v1 frames (see the v2 plan, "Backend → UI stream format v1").

``FrameBuilder`` is pure: events in, frames out. Pacing, sockets and control live in server.py.
Conflation (trailing): a product's book is sent once per ``conflation_ms`` bucket of exchange time
in which it changed, when that product's level2 exchange time moves past the bucket (or on flush()).
Trades are never conflated.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from mmlab.engine.book import Book
from mmlab.feed.events import BookSnapshot, BookUpdate, Event, FeedGap, Heartbeat, Trades
from mmlab.feed.products import from_fixed, scale_for

STREAM_VERSION = 1
BOOK_DEPTH = 25
CONFLATION_MS = 50


def us(ns: int | None) -> int | None:
    return None if ns is None else ns // 1000


@dataclass
class FrameBuilder:
    depth: int = BOOK_DEPTH
    conflation_ms: int = CONFLATION_MS
    books: dict[str, Book] = field(default_factory=dict)
    _bucket: dict[str, int] = field(default_factory=dict)
    _dirty: dict[str, bool] = field(default_factory=dict)
    last_pos: int = -1
    last_ts_exch_ns: int | None = None
    feed: str = "replay"
    source: str = "replay"  # what feed returns to after a gap: "replay" or "live"

    def _bucket_of(self, ts_ns: int) -> int:
        return ts_ns // (self.conflation_ms * 1_000_000)

    def book(self, product: str) -> Book:
        if product not in self.books:
            self.books[product] = Book(product)
        return self.books[product]

    def apply(self, ev: Event) -> list[dict]:
        """Update state with one event; return the frames to send now."""
        out: list[dict] = []
        self.last_pos = ev.pos
        ts = getattr(ev, "ts_exch_ns", None)
        if ts is not None and not isinstance(ev, Heartbeat):
            self.last_ts_exch_ns = max(ts, self.last_ts_exch_ns or ts)
        if isinstance(ev, (BookSnapshot, BookUpdate)) and ev.ts_exch_ns is not None:
            out += self._flush_due(ev.product, ev.ts_exch_ns)

        if isinstance(ev, BookSnapshot):
            self.book(ev.product).apply_snapshot(ev.bids, ev.asks, ev.ts_exch_ns, ev.pos)
            if self.feed in ("gap", "connecting"):
                self.feed = self.source
                out.append(self.status_frame())
            self._mark(ev.product, ev.ts_exch_ns)
        elif isinstance(ev, BookUpdate):
            b = self.book(ev.product)
            b.apply_changes(ev.changes, ev.ts_exch_ns, ev.pos)
            if b.valid:  # updates between a gap and its snapshot change nothing visible
                self._mark(ev.product, ev.ts_exch_ns)
        elif isinstance(ev, Trades):
            sc = scale_for(ev.product)
            out.append({
                "v": STREAM_VERSION, "type": "trades", "product": ev.product, "release_pos": ev.pos,
                "ts_exch_us": us(ev.ts_exch_ns),
                "trades": [
                    {"id": t.trade_id, "ts_exch_us": us(t.ts_exch_ns), "price": sc.price_str(t.price),
                     "size": sc.size_str(t.size), "aggressor": t.aggressor}
                    for t in ev.trades
                ],
            })
        elif isinstance(ev, FeedGap):
            for b in self.books.values():
                b.invalidate(ev.pos)
            self._dirty.clear()
            out.append({"v": STREAM_VERSION, "type": "gap", "release_pos": ev.pos,
                        "ts_exch_us": us(self.last_ts_exch_ns), "reason": ev.reason})
            self.feed = "gap"
            out.append(self.status_frame())
            out += [self.book_frame(p) for p in self.books]  # valid: false until the next snapshot
        elif isinstance(ev, Heartbeat):
            pass
        return out

    def _mark(self, product: str, ts_ns: int | None) -> None:
        self._dirty[product] = True
        if ts_ns is not None:
            self._bucket[product] = self._bucket_of(ts_ns)

    def _flush_due(self, product: str, ts_ns: int) -> list[dict]:
        """Send a changed book once its bucket has closed. Only that product's own level2 events
        close a bucket: their exchange times are monotonic, while heartbeat (send-time) stamps run
        ahead and trade stamps run behind."""
        if self._dirty.get(product) and self._bucket.get(product, self._bucket_of(ts_ns)) < self._bucket_of(ts_ns):
            return [self.book_frame(product)]
        return []

    def flush(self) -> list[dict]:
        out = [self.book_frame(p) for p, d in self._dirty.items() if d]
        self._dirty.clear()
        return out

    def book_frame(self, product: str) -> dict:
        """The product's book, sent now: a pending conflated update is no longer due."""
        self._dirty[product] = False
        return self.book_snapshot(product)

    def book_snapshot(self, product: str) -> dict:
        """The product's book without marking it sent (for a viewer joining mid-stream)."""
        b = self.book(product)
        sc = scale_for(product)
        bids, asks = b.top(self.depth) if b.valid else ([], [])
        bb, ba = (b.best_bid(), b.best_ask()) if b.valid else (None, None)
        both = bb is not None and ba is not None
        return {
            "v": STREAM_VERSION, "type": "book", "product": product, "release_pos": self.last_pos,
            "ts_exch_us": us(b.last_ts_exch_ns),
            "bids": [[sc.price_str(p), sc.size_str(q)] for p, q in bids],
            "asks": [[sc.price_str(p), sc.size_str(q)] for p, q in asks],
            "best_bid": sc.price_str(bb) if bb is not None else None,
            "best_ask": sc.price_str(ba) if ba is not None else None,
            # mid = (bid + ask) / 2 exactly: one extra decimal place
            "mid": from_fixed((bb + ba) * 5, sc.price_decimals + 1) if both else None,
            "spread": sc.price_str(ba - bb) if both and ba >= bb else (None if not both else "-" + sc.price_str(bb - ba)),
            "valid": b.valid,
        }

    def status_frame(self, *, playing: bool = True, speed: float = 1.0, progress: float | None = None,
                     latency_ms: float | None = None) -> dict:
        return {
            "v": STREAM_VERSION, "type": "status", "feed": self.feed, "ts_exch_us": us(self.last_ts_exch_ns),
            "release_pos": self.last_pos, "latency_ms": latency_ms, "playing": playing, "speed": speed,
            "progress": progress,
        }


def error_frame(code: str, message: str, fix: str) -> dict:
    return {"v": STREAM_VERSION, "type": "error", "code": code, "message": message, "fix": fix}


# ---- stream format v1.1: the bot ----------------------------------------------------------
STREAM_MINOR = 1
CI_REFRESH_NS = 10_000_000_000  # markouts CIs are recomputed at most every 10 s of exchange time
FILL_BOOK_DEPTH = 10


class _Grid:
    """The 50 ms analysis grid of study/pnl.py, built as mids arrive. Bucket i is final once a
    later bucket holds a mid (level-2 exchange times are monotone)."""

    def __init__(self, step_ns: int):
        self.step = step_ns
        self.base = None
        self.M: list = []
        self.G: list = []
        self.jump: list = []
        self.gap_pending = False

    def idx(self, ts_ns: int) -> int:
        return min(max(ts_ns // self.step - self.base, 0), len(self.M) - 1)

    def add(self, ts_ns: int, mid2: int) -> None:
        kabs = ts_ns // self.step
        if self.base is None:
            self.base = kabs
        i = kabs - self.base
        while len(self.M) <= i:
            self.M.append(self.M[-1] if self.M else mid2)
            self.G.append(self.G[-1] if self.G else 0)
            self.jump.append(False)
        if self.gap_pending:
            self.jump[i] = True
            self.gap_pending = False
        self.M[i] = mid2
        if i and self.jump[i]:
            self.G[i] = self.G[i - 1] + self.M[i] - self.M[i - 1]

    @property
    def closed(self) -> int:
        """Index of the last final bucket (−1 if none)."""
        return len(self.M) - 2

    def N(self, i: int) -> int:
        return self.M[i] - self.G[i]


class _ModelPnl:
    """Running components for one model, identical to study/pnl.py evaluated at the last closed
    bucket (or at the last bucket after ``close_all``)."""

    def __init__(self, Lb: int):
        self.Lb = Lb
        self.open: list = []      # fills whose bucket is not final: (s, q, k, m)
        self.young: list = []     # bucket final, younger than L: (s, q, k)
        self.sc = 0               # spread capture (all fills)
        self.b = 0                # bucketing (fills with a final bucket)
        self.q_closed = 0         # Σ s·q over fills with a final bucket
        self.s_g = 0              # Σ s·q·G_k
        self.as_mat = 0           # adverse selection of matured fills
        self.q_mat = 0            # Σ s·q matured
        self.s_na = 0             # Σ s·q·N_{k+L} matured

    def add(self, s: int, q: int, k: int, m: int, p2: int, ts: int) -> None:
        """``m`` is the mid known when the fill is sent; it is settled when the bucket closes."""
        self.open.append((s, q, k, m, p2, ts))

    def advance(self, g: _Grid, K: int, mids: list, mid_at, final: bool = False) -> None:
        still = []
        for s, q, k, m, p2, ts in self.open:
            if final:
                k = min(k, K)  # a fill stamped after the last mid sits in the last bucket (study/pnl.py)
            if k <= K:
                # every level-2 mid stamped at or before the fill has arrived by now (monotone)
                exact = mid_at(mids, ts)
                m = exact if exact is not None else m
                self.sc += s * q * (m - p2)
                self.b += s * q * (g.M[k] - m)
                self.q_closed += s * q
                self.s_g += s * q * g.G[k]
                self.young.append((s, q, k))
            else:
                still.append((s, q, k, m, p2, ts))
        self.open = still
        young = []
        for s, q, k in self.young:
            if k + self.Lb <= K:
                self.as_mat += s * q * (g.N(k + self.Lb) - g.N(k))
                self.q_mat += s * q
                self.s_na += s * q * g.N(k + self.Lb)
            else:
                young.append((s, q, k))
        self.young = young

    def components(self, g: _Grid, K: int) -> dict:
        MK, NK, GK = g.M[K], g.N(K), g.G[K]
        as_young = sum(s * q * (NK - g.N(k)) for s, q, k in self.young)
        return {
            "spread_capture": self.sc + sum(s * q * (m - p2) for s, q, _, m, p2, _ in self.open),
            "bucketing": self.b + sum(s * q * (MK - m) for s, q, _, m, _, _ in self.open),
            "adverse_selection": self.as_mat + as_young,
            "later_drift": NK * self.q_mat - self.s_na,
            "gap_drift": GK * self.q_closed - self.s_g,
        }


class BotFrames:
    """v1.1 frames for a Desk running on the same events as a FrameBuilder. Pure: events in, frames out."""

    def __init__(self, desk, session_summary: dict | None = None):
        import math

        from mmlab.study import pnl as P

        self.P = P
        self.desk = desk
        self.Lb = math.ceil(P.ADVERSE_S * 1000 / P.GRID_MS)
        self.hb = {h: math.ceil(h * 1000 / P.GRID_MS) for h in P.HORIZONS_S}
        self.grids = {p: _Grid(P.GRID_MS * 1_000_000) for p in desk.products}
        self.pnl = {p: {m: _ModelPnl(self.Lb) for m in self._models()} for p in desk.products}
        self.pending_marks = {p: [] for p in desk.products}  # [fill_id, model, s, p2, q, k, h, size, price]
        self.marks = {p: [] for p in desk.products}  # primary: (ts_ns, h, bps, trade_size)
        self._fill_seen = 0
        self._alert_seen = 0
        self._last_second = None
        self._risk_key = None
        self._ci_cache = {p: (None, None) for p in desk.products}
        self._mtm = {p: [] for p in desk.products}  # risk-tier MTM (USD Fraction) per second
        self._mid_1s = {p: [] for p in desk.products}
        self._next_fill_id = 1
        self._mids_seen = {p: 0 for p in desk.products}
        self._inv = {(p, m): 0 for p in desk.products for m in self._models()}

    def _models(self):
        from mmlab.engine.execution import MODELS
        return MODELS

    # ---- hello --------------------------------------------------------------------------
    def hello(self) -> dict:
        d = self.desk
        st = next(iter(d.products.values()))
        ft = d.fee_table
        return {
            "products": list(d.products), "primary_model": "probabilistic", "models": list(self._models()),
            "fee_tiers": list(d.rates),
            "fee_table": {"verified": bool(ft.get("verified")), "retrieved": ft.get("retrieved"), "source": ft.get("source"),
                          "override": ft.get("override"), "superseded": ft.get("superseded"),
                          "ladder": ft.get("ladder")},
            "latency_ms": {"order": st.params.order_latency_ns / 1e6, "cancel": st.params.cancel_latency_ns / 1e6},
            "params": {p: s.params.public(s.scale) for p, s in d.products.items()},
            "markout_horizons_s": list(self.P.HORIZONS_S), "adverse_horizon_s": self.P.ADVERSE_S,
            "analysis_grid_ms": self.P.GRID_MS,
        }

    # ---- per event ----------------------------------------------------------------------
    def apply(self, ev, book_frames: list[dict], quiet: bool = False) -> list[dict]:
        """Run the desk on ``ev`` and return the bot frames to send after ``book_frames`` (the
        FrameBuilder's output for the same event, used to pace ``quotes`` with ``book``).
        ``quiet`` updates state only (used to rebuild the bot when seeking)."""
        from mmlab.feed.events import BookSnapshot, BookUpdate, FeedGap

        d = self.desk
        d.on_event(ev)
        out: list[dict] = []
        if isinstance(ev, FeedGap):
            for g in self.grids.values():
                g.gap_pending = True
        if isinstance(ev, (BookSnapshot, BookUpdate)) and ev.product in d.products:
            st = d.products[ev.product]
            for t, m in st.mids[self._mids_seen[ev.product]:]:
                self.grids[ev.product].add(t, m)
            self._mids_seen[ev.product] = len(st.mids)
        new_fills = d.fills[self._fill_seen:]
        self._fill_seen = len(d.fills)
        for f in new_fills:
            out.append(self._fill_frame(f))
        if quiet:
            for p in d.products:
                self._mature_marks(p, final=False)
                st = d.products[p]
                st.engine.changed = False
            self._alert_seen = len(d.alerts)
            sec = d.now_ns // 1_000_000_000
            if self._last_second is None:
                self._last_second = sec
            elif sec > self._last_second:
                self._last_second = sec
                for p in d.products:
                    self._sample_second(p)
            return []
        for b in book_frames:
            if b.get("type") == "book" and b["product"] in d.products:
                q = self._quotes_frame(b["product"])
                if q is not None:
                    out.append(q)
        for p in d.products:
            out += self._mature_marks(p, final=False)
        if new_fills:
            for p in {f.product for f in new_fills}:
                out.append(self.pnl_frame(p))
        for a in d.alerts[self._alert_seen:]:
            out.append(self._alert_frame(a))
        self._alert_seen = len(d.alerts)
        risk = self.risk_frame()
        key = (risk["kill"]["engaged"], tuple((p, r["halted"], r["quoting"]["bid"], r["quoting"]["ask"], r["inventory"]["probabilistic"])
                                             for p, r in risk["products"].items()))
        sec = d.now_ns // 1_000_000_000
        if key != self._risk_key:
            self._risk_key = key
            out.append(risk)
        if self._last_second is None:
            self._last_second = sec
        elif sec > self._last_second:
            self._last_second = sec
            for p in d.products:
                self._sample_second(p)
                out.append(self.pnl_frame(p))
                out.append(self.markouts_frame(p))
                out.append(self.desk_frame(p))
            out.append(risk)
        return out

    def after_control(self) -> list[dict]:
        """Frames for a kill/resume applied between events: alerts, quotes now cancelling, risk."""
        out = [self._alert_frame(a) for a in self.desk.alerts[self._alert_seen:]]
        self._alert_seen = len(self.desk.alerts)
        for p in self.desk.products:
            q = self._quotes_frame(p)
            if q is not None:
                out.append(q)
        out.append(self.risk_frame())
        return out

    def after_seek(self) -> list[dict]:
        """Frames for a bot rebuilt at a seek target: every panel restated at the target, so a
        paused screen never keeps showing the position it seeked away from."""
        out = []
        for p, st in self.desk.products.items():
            st.engine.changed = True  # the quiet rebuild cleared it; the client's quotes are stale
            q = self._quotes_frame(p)
            if q is not None:
                out.append(q)
            out += [self.pnl_frame(p), self.markouts_frame(p), self.desk_frame(p)]
        self._alert_seen = len(self.desk.alerts)
        out.append(self.risk_frame())
        return out

    def flush(self) -> list[dict]:
        """End of the stream: every bucket is final; the last pnl frame equals the offline report."""
        out = []
        for p in self.desk.products:
            out += self._mature_marks(p, final=True)
            out.append(self.pnl_frame(p, final=True))
            out.append(self.markouts_frame(p, force_ci=True))
            out.append(self.desk_frame(p))
        out.append(self.risk_frame())
        return out

    # ---- frames -------------------------------------------------------------------------
    def _usd(self, st, v, half=True) -> str:
        return self.P.dec(self.P._usd(v, st.scale, half))

    def _fill_frame(self, f) -> dict:
        d = self.desk
        st = d.products[f.product]
        sc = st.scale
        g = self.grids[f.product]
        s = 1 if f.side == "buy" else -1
        m = self.P.mid_at(st.mids, f.ts_exch_ns)
        if m is None:
            m = f.mid2 if f.mid2 is not None else (g.M[-1] if g.M else 2 * f.price)
        k = max(f.ts_exch_ns // g.step - g.base, 0) if g.M else 0  # raw bucket; clamped only at the end
        self.pnl[f.product][f.model].add(s, f.size, k, m, 2 * f.price, f.ts_exch_ns)
        fid = self._next_fill_id
        self._next_fill_id += 1
        for h, hb in self.hb.items():
            self.pending_marks[f.product].append([fid, f.model, s, 2 * f.price, f.size, k, h, hb, f.ts_exch_ns, f.trade_size])
        book = None
        if f.model == "probabilistic":
            bids, asks = st.engine.book.top(FILL_BOOK_DEPTH)
            book = {"bids": [[sc.price_str(p), sc.size_str(q)] for p, q in bids],
                    "asks": [[sc.price_str(p), sc.size_str(q)] for p, q in asks]}
        self._inv[(f.product, f.model)] += s * f.size
        inv = self._inv[(f.product, f.model)]
        notional = f.price * f.size
        return {
            "v": STREAM_VERSION, "type": "fill", "product": f.product, "release_pos": f.pos,
            "ts_exch_us": us(f.ts_exch_ns), "fill_id": fid, "model": f.model, "order_id": f.order_id,
            "side": f.side, "price": sc.price_str(f.price), "size": sc.size_str(f.size), "cause": f.cause,
            "trade_id": f.trade_id, "mid": from_fixed(m * 5, sc.price_decimals + 1),
            "fee": {t: self._usd(st, notional * r, half=False) for t, r in d.rates.items()},
            "inventory_after": self.P.dec(self._inv_frac(st, inv), sc.size_decimals),
            "queue_ahead_before": {k2: (sc.size_str(v) if v is not None else None) for k2, v in f.queue_ahead_before.items()},
            "book": book,
        }

    @staticmethod
    def _inv_frac(st, units: int):
        from fractions import Fraction
        return Fraction(units, 10 ** st.scale.size_decimals)

    def snapshot(self) -> list[dict]:
        """The bot's current state for a viewer joining mid-stream (live). Read-only: it leaves the frame state
        (quotes-changed flag, alert cursor, markout CI cache) alone, so the viewers already watching receive
        exactly what they would have without the newcomer (live = replay of its own recording)."""
        out = []
        for p in self.desk.products:
            out += [self._quotes_body(p), self.pnl_frame(p), self.markouts_frame(p, store_ci=False), self.desk_frame(p)]
        out.append(self.risk_frame())
        return out

    def _quotes_frame(self, product: str) -> dict | None:
        eng = self.desk.products[product].engine
        if not eng.changed:
            return None
        eng.changed = False
        return self._quotes_body(product)

    def _quotes_body(self, product: str) -> dict:
        st = self.desk.products[product]
        eng = st.engine
        sc = st.scale
        side_out = {}
        for side, key in (("buy", "bid"), ("sell", "ask")):
            orders = [o for o in eng.open_orders(side)]
            if not orders:
                side_out[key] = None
                continue
            # the order the bot wants (pending/live) beats one still cancelling
            o = sorted(orders, key=lambda o: (o.state == "cancelling", -o.order_id))[0]
            side_out[key] = {
                "order_id": o.order_id, "price": sc.price_str(o.price), "size": sc.size_str(o.size),
                "remaining": sc.size_str(o.remaining["probabilistic"]), "state": o.state,
                "queue_ahead": {m: (sc.size_str(v) if v is not None else None) for m, v in o.queue_ahead.items()},
            }
        return {"v": STREAM_VERSION, "type": "quotes", "product": product, "release_pos": eng.pos,
                "ts_exch_us": us(eng.now_ns), **side_out}

    def _mature_marks(self, product: str, final: bool) -> list[dict]:
        g = self.grids[product]
        if not g.M:
            return []
        K = len(g.M) - 1 if final else g.closed
        st = self.desk.products[product]
        out, keep = [], []
        for fid, model, s, p2, q, k, h, hb, ts, tsize in self.pending_marks[product]:
            if final:
                k = min(k, K)
            kh = k + hb
            if kh > K:
                if final:
                    out.append(self._mark_frame(product, fid, model, h, None, None, None, True))
                else:
                    keep.append([fid, model, s, p2, q, k, h, hb, ts, tsize])
                continue
            dropped = any(g.jump[j] for j in range(k + 1, kh + 1))
            if dropped:
                out.append(self._mark_frame(product, fid, model, h, None, None, None, True))
                continue
            mk = g.M[kh]
            usd = self.P._usd(s * q * (mk - p2), st.scale)
            bps = s * (mk - p2) / p2 * 10_000
            if model == "probabilistic":
                self.marks[product].append((ts, h, bps, tsize))
            out.append(self._mark_frame(product, fid, model, h, from_fixed(mk * 5, st.scale.price_decimals + 1),
                                        self.P.dec(usd), round(bps, 4), False))
        self.pending_marks[product] = keep
        return out

    def _mark_frame(self, product, fid, model, h, mid, usd, bps, dropped) -> dict:
        return {"v": STREAM_VERSION, "type": "markout", "product": product, "release_pos": self.desk.pos,
                "fill_id": fid, "model": model, "horizon_s": h, "mid": mid, "markout_usd": usd,
                "markout_bps": bps, "dropped": dropped}

    def pnl_frame(self, product: str, final: bool = False) -> dict:
        from fractions import Fraction

        d = self.desk
        st = d.products[product]
        g = self.grids[product]
        out_models = {}
        totals = {}
        if not g.M or (g.closed < 0 and not final):
            K = None
        else:
            K = len(g.M) - 1 if final else g.closed
        for m, acc in self.pnl[product].items():
            L = st.ledgers[m]
            if K is None:
                comp = {c: 0 for c in self.P.COMPONENTS}
                mark2 = None
            else:
                acc.advance(g, K, st.mids, self.P.mid_at, final)
                comp = acc.components(g, K)
                mark2 = g.M[K]
            fees2 = {t: 2 * L.fees[t] for t in d.rates}
            gross2 = sum(comp.values())
            totals[m] = {t: Fraction(gross2) - fees2[t] for t in d.rates}
            out_models[m] = {
                "inventory": self.P.dec(self._inv_frac(st, L.inv), st.scale.size_decimals),
                "cash": self._usd(st, L.cash, half=False),
                "fills": L.fills,
                "volume_usd": self._usd(st, L.volume, half=False),
                "fees": {t: self._usd(st, v) for t, v in fees2.items()},
                "realized": {t: self._usd(st, 2 * L.realized - fees2[t]) for t in d.rates},
                "unrealized": self._usd(st, 2 * L.unrealized(mark2) if mark2 is not None else 0),
                "total": {t: self._usd(st, v) for t, v in totals[m].items()},
                "components": {c: self._usd(st, v) for c, v in comp.items()},
            }
        band = {}
        for t in d.rates:
            vals = {m: totals[m][t] for m in totals}
            lo, hi = min(vals, key=vals.get), max(vals, key=vals.get)
            band[t] = {"min": self._usd(st, vals[lo]), "min_model": lo, "max": self._usd(st, vals[hi]),
                       "max_model": hi, "primary": self._usd(st, vals["probabilistic"])}
        young = len(self.pnl[product]["probabilistic"].young) + len(self.pnl[product]["probabilistic"].open)
        return {"v": STREAM_VERSION, "type": "pnl", "product": product, "release_pos": d.pos,
                "ts_exch_us": us(d.now_ns),
                "mark_mid": from_fixed(g.M[K] * 5, st.scale.price_decimals + 1) if K is not None else None,
                "models": out_models, "band": band, "adverse_pending": young}

    def markouts_frame(self, product: str, force_ci: bool = False, store_ci: bool = True) -> dict:
        P = self.P
        st = self.desk.products[product]
        cuts = P.terciles(st.trade_sizes) if st.trade_sizes else (0, 0)
        last_ci, cached = self._ci_cache[product]
        refresh = force_ci or last_ci is None or self.desk.now_ns - last_ci >= CI_REFRESH_NS
        buckets = {}
        for b in ("all", "small", "medium", "large"):
            mean, ci = {}, {}
            n = 0
            for h in P.HORIZONS_S:
                vals = [(ts, bps) for ts, hh, bps, tsz in self.marks[product]
                        if hh == h and (b == "all" or P.size_bucket(tsz, cuts) == b)]
                n = max(n, len(vals))
                mean[str(h)] = round(sum(v for _, v in vals) / len(vals), 4) if len(vals) >= 5 else None
                if refresh:
                    c = P.block_bootstrap_ci(vals) if len(vals) >= 5 else None
                    ci[str(h)] = [round(x, 4) for x in c] if c else None
                else:
                    ci[str(h)] = (cached or {}).get(b, {}).get(str(h))
            buckets[b] = {"n": n, "mean_bps": mean, "ci95_bps": ci}
        if refresh and store_ci:
            self._ci_cache[product] = (self.desk.now_ns, {b: v["ci95_bps"] for b, v in buckets.items()})
        return {"v": STREAM_VERSION, "type": "markouts", "product": product, "release_pos": self.desk.pos,
                "model": "probabilistic", "grouping": "aggressor_size", "buckets": buckets}

    def _sample_second(self, product: str) -> None:
        st = self.desk.products[product]
        mid2 = st.mid2
        if mid2 is None:
            return
        L = st.ledgers["probabilistic"]
        k = 10 ** (st.scale.price_decimals + st.scale.size_decimals)
        self._mtm[product].append(L.total(st.params.risk_tier, mid2) / k)
        self._mid_1s[product].append(mid2)

    def desk_frame(self, product: str) -> dict:
        import math
        from fractions import Fraction

        st = self.desk.products[product]
        L = st.ledgers["probabilistic"]
        tier = st.params.risk_tier
        sc = st.scale
        k = 10 ** (sc.price_decimals + sc.size_decimals)
        vol_usd = Fraction(L.volume, k)
        five = [bps for _, h, bps, _ in self.marks[product] if h == 5]
        series = self._mtm[product]
        diffs = [float(b - a) for a, b in zip(series, series[1:])]
        sharpe = None
        if len(diffs) > 1:
            mu = sum(diffs) / len(diffs)
            sd = (sum((x - mu) ** 2 for x in diffs) / (len(diffs) - 1)) ** 0.5
            sharpe = mu / sd if sd else None
        peak, mdd = Fraction(0), Fraction(0)
        for v in series:
            peak = max(peak, v)
            mdd = max(mdd, peak - v)
        mids = self._mid_1s[product][-61:]
        rets = [math.log(b / a) for a, b in zip(mids, mids[1:])]
        rv = None
        if len(rets) > 1:
            mu = sum(rets) / len(rets)
            rv = round((sum((x - mu) ** 2 for x in rets) / (len(rets) - 1)) ** 0.5 * 10_000, 4)
        total = L.total(tier, st.mid2) / k if st.mid2 is not None else None
        minutes = st.valid_ns / 60e9
        return {
            "v": STREAM_VERSION, "type": "desk", "product": product, "release_pos": self.desk.pos,
            "model": "probabilistic", "tier": tier, "fills": L.fills,
            "fill_rate_per_min": round(L.fills / minutes, 4) if minutes else None,
            "edge_per_fill_bps": round(sum(five) / len(five), 4) if len(five) >= 5 else None,
            "two_sided_uptime": round(st.two_sided_ns / st.valid_ns, 4) if st.valid_ns else None,
            "fees_bps": round(float(L.fees[tier] / L.volume * 10_000), 4) if L.volume else None,
            "pnl_per_1m": round(float(total / vol_usd * 1_000_000), 4) if L.volume and total is not None else None,
            "sharpe_1s": round(sharpe, 6) if sharpe is not None else None,
            "max_drawdown_usd": self.P.dec(mdd),
            "realized_vol_bps": rv,
            "alert_counts": {c: n for (c, p), n in sorted(self.desk.alert_counts.items()) if p in (product, None)},
        }

    def risk_frame(self) -> dict:
        d = self.desk
        products = {}
        for p, st in d.products.items():
            sc = st.scale
            mid2 = st.mid2
            k = 10 ** (sc.price_decimals + sc.size_decimals)
            pnl_min = min(L.total(st.params.risk_tier, mid2) for L in st.ledgers.values()) / k if mid2 is not None else None
            live = {o.side for o in st.engine.open_orders() if o.state in ("pending", "live")}
            halted = "kill" if d.kill["engaged"] else st.halted
            if halted is None and not st.engine.book.valid:
                halted = "book_invalid"
            inv = st.ledgers["probabilistic"].inv
            products[p] = {
                "inventory": {m: self.P.dec(self._inv_frac(st, L.inv), sc.size_decimals) for m, L in st.ledgers.items()},
                "max_position": sc.size_str(st.params.max_position),
                "notional_usd": self.P.dec(self.P._usd(abs(inv) * mid2, sc)) if mid2 is not None else None,
                "pnl_min": self.P.dec(pnl_min),
                "quoting": {"bid": "buy" in live, "ask": "sell" in live},
                "halted": halted,
            }
        k = d.kill
        return {"v": STREAM_VERSION, "type": "risk", "ts_exch_us": us(d.now_ns), "release_pos": d.pos,
                "kill": {"engaged": k["engaged"], "reason": k["reason"], "since_us": us(k["since_ns"]), "by": k["by"]},
                "products": products}

    def _alert_frame(self, a) -> dict:
        return {"v": STREAM_VERSION, "type": "alert", "ts_exch_us": us(a.ts_exch_ns), "release_pos": a.pos,
                "level": a.level, "code": a.code, "product": a.product, "message": a.message, "repeats": a.repeats}
