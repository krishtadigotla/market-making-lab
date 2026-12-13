"""Seek checkpoints: the full stream state every ``every_s`` seconds of exchange time.

Derived data, stored next to the recording and rebuilt if stale:
    <session>/checkpoints/index.json      {"records": N, "every_s": 120, "positions": [p0, p1, ...]}
    <session>/checkpoints/<pos>.json.zst  FrameBuilder state just before release position <pos>

A seek restores the latest checkpoint at or before the target and replays at most ``every_s``
of the recording from there. The result is identical to replaying from the start (tested).
"""
from __future__ import annotations

import bisect
import json
import shutil
from pathlib import Path

import zstandard
from sortedcontainers import SortedDict

from mmlab.engine.book import Book
from mmlab.feed.events import replay_events
from mmlab.feed.session import read_meta

from .stream import FrameBuilder

DIR = "checkpoints"
EVERY_S = 120


def _dump(fb: FrameBuilder, next_pos: int) -> bytes:
    state = {
        "next_pos": next_pos,
        "last_pos": fb.last_pos,
        "last_ts_exch_ns": fb.last_ts_exch_ns,
        "feed": fb.feed,
        "books": {
            p: {
                "valid": b.valid, "crossed_batches": b.crossed_batches, "last_ts_exch_ns": b.last_ts_exch_ns,
                "last_pos": b.last_pos, "bids": list(b.bids.items()), "asks": list(b.asks.items()),
            }
            for p, b in fb.books.items()
        },
    }
    return zstandard.ZstdCompressor(level=3).compress(json.dumps(state, separators=(",", ":")).encode())


def _load(blob: bytes) -> tuple[FrameBuilder, int]:
    st = json.loads(zstandard.ZstdDecompressor().decompress(blob))
    fb = FrameBuilder(last_pos=st["last_pos"], last_ts_exch_ns=st["last_ts_exch_ns"], feed=st["feed"])
    for p, b in st["books"].items():
        fb.books[p] = Book(
            p, bids=SortedDict({int(k): int(v) for k, v in b["bids"]}), asks=SortedDict({int(k): int(v) for k, v in b["asks"]}),
            valid=b["valid"], crossed_batches=b["crossed_batches"], last_ts_exch_ns=b["last_ts_exch_ns"], last_pos=b["last_pos"],
        )
    return fb, st["next_pos"]


def index_path(session: Path) -> Path:
    return Path(session) / DIR / "index.json"


def load_index(session: Path) -> dict | None:
    """The index if present and matching the recording, else None."""
    try:
        idx = json.loads(index_path(session).read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return None
    return idx if idx.get("records") == read_meta(session).get("records") else None


def build(session: str | Path, every_s: float = EVERY_S) -> dict:
    """Replay the whole session once and write checkpoints. Returns the index."""
    session = Path(session)
    meta = read_meta(session)
    if meta.get("status") == "recording":
        raise ValueError("MM-SES-004: session is still recording; index it after it finishes")
    tmp = session / (DIR + ".tmp")
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir()
    fb = FrameBuilder()
    every_ns = int(every_s * 1e9)
    next_at = None
    positions = []
    for ev in replay_events(session):
        ts = getattr(ev, "ts_exch_ns", None)
        if ts is not None and type(ev).__name__ in ("BookUpdate", "BookSnapshot"):
            if next_at is None:
                next_at = ts + every_ns
            elif ts >= next_at:
                fb._dirty.clear()
                (tmp / f"{ev.pos}.json.zst").write_bytes(_dump(fb, ev.pos))
                positions.append(ev.pos)
                next_at = ts + every_ns
        fb.apply(ev)
    idx = {"records": meta.get("records"), "every_s": every_s, "positions": positions}
    (tmp / "index.json").write_text(json.dumps(idx))
    final = session / DIR
    shutil.rmtree(final, ignore_errors=True)
    tmp.replace(final)
    return idx


def restore(session: str | Path, target: int):
    """(FrameBuilder state just before ``target``, open event iterator, first event at/after target)."""
    session = Path(session)
    idx = load_index(session)
    fb, start = FrameBuilder(), 0
    if idx and idx["positions"]:
        i = bisect.bisect_right(idx["positions"], target) - 1
        if i >= 0:
            p = idx["positions"][i]
            fb, start = _load((session / DIR / f"{p}.json.zst").read_bytes())
    it = replay_events(session, start)
    pending = None
    for ev in it:
        if ev.pos >= target:
            pending = ev
            break
        fb.apply(ev)
    fb._dirty.clear()
    return fb, it, pending
