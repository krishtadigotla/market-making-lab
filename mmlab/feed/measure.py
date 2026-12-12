"""First-recording measurements (plan: Latency resolution / E2 / E8).

Reads one session and reports the facts later design decisions depend on:
- level2 update spacing in exchange time (sets the analysis grid, ≤ 100 ms);
- exchange-timestamp precision;
- feed latency, local receive time minus exchange time (needs an NTP-synced clock);
- ``sequence_num`` scope: whether it rises by exactly 1 across all channels on a connection;
- trade / level2 alignment: the share of trades with a level2 size drop at the same price and
  identical exchange timestamp, plus the exchange-time and arrival-time gaps to the nearest drop;
- trade ``side`` semantics: whether BUY prints happen at the ask (i.e. side = aggressor);
- storage cost per hour.
"""
from __future__ import annotations

import bisect
import heapq
import json
from collections import defaultdict
from pathlib import Path

from .coinbase import parse_ts_ns
from .session import MESSAGES, iter_records, read_meta

MATCH_WINDOW_NS = 1_000_000_000  # search ±1 s for the nearest same-price drop


def _pct(values: list[float], qs=(0.0, 0.5, 0.9, 0.99, 1.0)) -> dict | None:
    if not values:
        return None
    v = sorted(values)
    out = {}
    for q in qs:
        i = min(len(v) - 1, max(0, round(q * (len(v) - 1))))
        out[{0.0: "min", 1.0: "max"}.get(q, f"p{int(q * 100)}")] = v[i]
    out["n"] = len(v)
    return out


def _frac_digits(ts: str) -> int:
    body = ts[:-1]
    _, _, frac = body.partition(".")
    return len(frac)


def measure(path: str | Path, conns: set[int] | None = None) -> dict:
    """``conns`` restricts the measurement to those connection numbers (e.g. the clean awake
    segment of a recording that spans a host sleep)."""
    path = Path(path)
    meta = read_meta(path)

    counts: dict[str, int] = defaultdict(int)
    env_latency_ms: list[float] = []
    event_latency_ms: list[float] = []
    l2_times: list[int] = []
    digits = {"envelope": defaultdict(int), "event_time": defaultdict(int), "trade_time": defaultdict(int)}
    seq_checked = 0
    seq_breaks = 0
    gap_markers = 0
    first_recv = last_recv = None

    book: dict[tuple[str, float], float] = {}  # (side, price) -> size, reset per connection
    bid_heap: list[float] = []  # negated prices; stale entries removed lazily
    ask_heap: list[float] = []
    best = {"bid": None, "ask": None}
    drops: dict[float, list[tuple[int, int]]] = defaultdict(list)  # price -> [(event_ns, recv_ns)]
    trades: list[tuple[int, int, str, str, float | None, float | None]] = []
    cur_conn = None
    last_seq: dict[int, int] = {}

    def refresh_best() -> None:
        while bid_heap and book.get(("bid", -bid_heap[0]), 0.0) <= 0:
            heapq.heappop(bid_heap)
        while ask_heap and book.get(("offer", ask_heap[0]), 0.0) <= 0:
            heapq.heappop(ask_heap)
        best["bid"] = -bid_heap[0] if bid_heap else None
        best["ask"] = ask_heap[0] if ask_heap else None

    delayed = 0  # market-data messages received > 1 s after their exchange send time
    for rec in iter_records(path):
        if conns is not None and rec["conn"] not in conns:
            continue
        recv = rec["recv_ns"]
        first_recv = recv if first_recv is None else first_recv
        last_recv = recv
        if "marker" in rec:
            if rec["marker"] == "gap":
                gap_markers += 1
            continue
        if rec["conn"] != cur_conn:
            cur_conn = rec["conn"]
            book.clear()
            bid_heap.clear()
            ask_heap.clear()
        msg = json.loads(rec["raw"])
        ch = msg.get("channel", "")
        counts[ch] += 1
        seq = msg.get("sequence_num")
        if seq is not None:
            prev = last_seq.get(rec["conn"])
            if prev is not None:
                seq_checked += 1
                seq_breaks += seq != prev + 1
            last_seq[rec["conn"]] = seq
        ts = msg.get("timestamp")
        if isinstance(ts, str):
            digits["envelope"][_frac_digits(ts)] += 1
            if ch in ("l2_data", "market_trades"):
                lat_ms = (recv - parse_ts_ns(ts)) / 1e6
                env_latency_ms.append(lat_ms)
                delayed += lat_ms > 1000

        for ev in msg.get("events", []):
            if ch == "l2_data":
                is_snapshot = ev.get("type") == "snapshot"
                touched = False
                for u in ev.get("updates", []):
                    side, price, qty = u["side"], u["price_level"], float(u["new_quantity"])
                    et = u["event_time"]
                    key = (side, float(price))
                    old = book.get(key, 0.0)
                    book[key] = qty
                    if qty > 0 and old <= 0:
                        heapq.heappush(bid_heap if side == "bid" else ask_heap, -key[1] if side == "bid" else key[1])
                    touched = True
                    if is_snapshot:
                        continue
                    digits["event_time"][_frac_digits(et)] += 1
                    et_ns = parse_ts_ns(et)
                    l2_times.append(et_ns)
                    event_latency_ms.append((recv - et_ns) / 1e6)
                    if qty < old:
                        drops[float(price)].append((et_ns, recv))
                if touched:
                    refresh_best()
            elif ch == "market_trades" and ev.get("type") == "update":
                for t in ev.get("trades", []):
                    digits["trade_time"][_frac_digits(t["time"])] += 1
                    t_ns = parse_ts_ns(t["time"])
                    event_latency_ms.append((recv - t_ns) / 1e6)
                    trades.append((t_ns, recv, t["price"], t["side"], best["bid"], best["ask"]))

    # level2 update spacing: gaps between distinct exchange event times
    uniq = sorted(set(l2_times))
    spacing_ms = [(b - a) / 1e6 for a, b in zip(uniq, uniq[1:])]

    # trade / level2 alignment
    for lst in drops.values():
        lst.sort()
    exact = 0
    dt_exch_ms: list[float] = []
    dt_arrival_ms: list[float] = []
    no_drop = 0
    for t_ns, t_recv, price, _side, _bb, _ba in trades:
        lst = drops.get(float(price))
        if not lst:
            no_drop += 1
            continue
        i = bisect.bisect_left(lst, (t_ns - MATCH_WINDOW_NS, -1))
        best_d = None
        while i < len(lst) and lst[i][0] <= t_ns + MATCH_WINDOW_NS:
            d = lst[i]
            if best_d is None or abs(d[0] - t_ns) < abs(best_d[0] - t_ns):
                best_d = d
            i += 1
        if best_d is None:
            no_drop += 1
            continue
        if best_d[0] == t_ns:
            exact += 1
        dt_exch_ms.append((best_d[0] - t_ns) / 1e6)
        dt_arrival_ms.append((best_d[1] - t_recv) / 1e6)

    # Where each print sits against the book at its arrival: at/above the ask, at/below the bid, or inside.
    place = {"BUY": [0, 0, 0], "SELL": [0, 0, 0]}
    for _t, _r, price, side, bb, ba in trades:
        p = float(price)
        c = place.setdefault(side, [0, 0, 0])
        if ba is not None and p >= ba:
            c[0] += 1
        elif bb is not None and p <= bb:
            c[1] += 1
        else:
            c[2] += 1

    def share(side: str, k: int) -> float | None:
        n = sum(place.get(side, [0, 0, 0]))
        return round(place[side][k] / n, 4) if n else None

    maker_votes = place["BUY"][1] + place["SELL"][0]
    aggressor_votes = place["BUY"][0] + place["SELL"][1]
    convention = None
    if maker_votes + aggressor_votes:
        convention = "maker" if maker_votes > 2 * aggressor_votes else "aggressor" if aggressor_votes > 2 * maker_votes else "unclear"

    hours = ((last_recv or 0) - (first_recv or 0)) / 3.6e12
    size_bytes = (path / MESSAGES).stat().st_size

    return {
        "session": path.name,
        "status": meta.get("status"),
        "products": meta.get("products"),
        "duration_h": round(hours, 4),
        "messages": dict(counts),
        "gap_markers": gap_markers,
        "storage": {"bytes": size_bytes,
                    "mb_per_hour": round(size_bytes / 1e6 / hours, 2) if hours > 0 and conns is None else None},
        "level2_update_spacing_ms": _pct(spacing_ms),
        "timestamp_fraction_digits": {k: dict(v) for k, v in digits.items()},
        "connections": sorted(conns) if conns is not None else "all",
        "feed_latency_ms": {"envelope": _pct(env_latency_ms), "event": _pct(event_latency_ms)},
        "delayed_delivery": {"messages_over_1s": delayed,
                             "share": round(delayed / len(env_latency_ms), 4) if env_latency_ms else None},
        "sequence_num": {
            "checked": seq_checked,
            "breaks": seq_breaks,
            "spans_all_channels_by_one": seq_checked > 0 and seq_breaks == 0,
        },
        "trade_level2_alignment": {
            "trades": len(trades),
            "with_drop_within_1s": len(dt_exch_ms),
            "exact_timestamp_share": round(exact / len(trades), 4) if trades else None,
            "no_drop_within_1s": no_drop,
            "exchange_dt_ms": _pct(dt_exch_ms),
            "arrival_dt_ms": _pct(dt_arrival_ms),
        },
        "trade_side": {
            "buy_at_ask_share": share("BUY", 0),
            "buy_at_bid_share": share("BUY", 1),
            "sell_at_bid_share": share("SELL", 1),
            "sell_at_ask_share": share("SELL", 0),
            "side_means": convention,
        },
    }
