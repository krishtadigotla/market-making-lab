"""Coinbase Advanced Trade public market-data feed: subscriptions and timestamp parsing.

Public channels only (no auth): level2, market_trades, heartbeats. Message shapes were
confirmed against the live feed on 2026-12-11:
- every message carries a connection-wide ``sequence_num`` that increments by 1 across
  all channels, and an envelope ``timestamp`` with nanosecond digits;
- level2 updates (channel ``l2_data``) carry per-update ``event_time`` and trades carry
  ``time``, both with microsecond digits;
- the first level2 snapshot is a single multi-megabyte message.
"""
from __future__ import annotations

import json
from functools import lru_cache
from dataclasses import dataclass
from datetime import datetime, timezone

WS_URL = "wss://advanced-trade-ws.coinbase.com"
CHANNELS = ("heartbeats", "level2", "market_trades")


def subscribe_messages(products: list[str]) -> list[str]:
    """One subscribe frame per channel. Heartbeats first so a quiet book never idles out."""
    return [json.dumps({"type": "subscribe", "product_ids": list(products), "channel": ch}) for ch in CHANNELS]


def parse_ts_ns(ts: str) -> int:
    """Parse an RFC 3339 UTC timestamp with up to 9 fractional digits into integer ns.

    ``datetime`` keeps only microseconds, so the fraction is parsed separately.
    Raises ValueError on anything that is not ``YYYY-MM-DDTHH:MM:SS[.f{1,9}]Z``.
    """
    if not ts.endswith("Z"):
        raise ValueError(f"timestamp not UTC 'Z': {ts!r}")
    body = ts[:-1]
    whole, _, frac = body.partition(".")
    if frac and (not frac.isdigit() or len(frac) > 9):
        raise ValueError(f"bad fractional seconds: {ts!r}")
    return _whole_seconds(whole) * 1_000_000_000 + int((frac or "0").ljust(9, "0"))


@lru_cache(maxsize=4096)
def _whole_seconds(whole: str) -> int:
    """Epoch seconds of ``YYYY-MM-DDTHH:MM:SS`` (UTC). Cached: a recording repeats each second
    dozens of times, and strptime was most of the replay decode time."""
    return int(datetime.strptime(whole, "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc).timestamp())


@dataclass(frozen=True)
class Envelope:
    channel: str
    sequence_num: int | None
    ts_ns: int | None


def envelope(msg: dict) -> Envelope:
    """Channel, sequence number and envelope timestamp of one decoded message."""
    ts = msg.get("timestamp")
    seq = msg.get("sequence_num")
    return Envelope(
        channel=str(msg.get("channel", "")),
        sequence_num=int(seq) if seq is not None else None,
        ts_ns=parse_ts_ns(ts) if isinstance(ts, str) else None,
    )
