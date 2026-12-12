"""Book builder, replay events, stream frames and the replay server, on a real recording.

Fixture: fixtures/sessions/btc-usd-2m is an unedited 2-minute Coinbase BTC-USD recording
(2026-12-11) made with `mmlab record`. Expected values are recomputed independently from the
raw messages, not hard-coded.
"""
import json
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from mmlab.api.server import create_app
from mmlab.api.stream import CONFLATION_MS, FrameBuilder
from mmlab.engine.book import Book
from mmlab.feed.events import BookSnapshot, BookUpdate, FeedGap, Trades, replay_events
from mmlab.feed.products import FixedPointError, from_fixed, scale_for, to_fixed
from mmlab.feed.session import iter_records

FIX_ROOT = Path(__file__).resolve().parents[1] / "fixtures" / "sessions"
FIX = FIX_ROOT / "btc-usd-2m"


def raw_messages():
    for r in iter_records(FIX):
        if "raw" in r:
            yield r["pos"], json.loads(r["raw"])


def naive_book():
    """Independent rebuild with Decimal dicts straight from the raw JSON."""
    book = {"bid": {}, "offer": {}}
    for _pos, m in raw_messages():
        if m["channel"] != "l2_data":
            continue
        for ev in m["events"]:
            if ev["type"] == "snapshot":
                book = {"bid": {}, "offer": {}}
            for u in ev["updates"]:
                q = Decimal(u["new_quantity"])
                if q > 0:
                    book[u["side"]][Decimal(u["price_level"])] = q
                else:
                    book[u["side"]].pop(Decimal(u["price_level"]), None)
    return book


def build_book():
    b = Book("BTC-USD")
    for ev in replay_events(FIX):
        if isinstance(ev, BookSnapshot):
            b.apply_snapshot(ev.bids, ev.asks, ev.ts_exch_ns, ev.pos)
        elif isinstance(ev, BookUpdate):
            b.apply_changes(ev.changes, ev.ts_exch_ns, ev.pos)
        elif isinstance(ev, FeedGap):
            b.invalidate(ev.pos)
    return b


# --- fixed point --------------------------------------------------------------

def test_fixed_point_is_exact_and_rejects_extra_precision():
    assert to_fixed("46471.13", 2) == 4647113 and to_fixed("46466.7", 2) == 4646670 and to_fixed("46503", 2) == 4650300
    assert to_fixed("0.00061227", 8) == 61227 and to_fixed("1.50000000", 8) == 150_000_000
    assert from_fixed(4646670, 2) == "46466.7" and from_fixed(61227, 8) == "0.00061227" and from_fixed(4650300, 2) == "46503"
    for bad in ("46471.131", "-1", "1e5", "", "."):
        with pytest.raises(FixedPointError):
            to_fixed(bad, 2)


# --- book ---------------------------------------------------------------------

def test_book_matches_independent_rebuild_of_real_recording():
    b = build_book()
    ref = naive_book()
    sc = scale_for("BTC-USD")
    assert b.valid and b.crossed_batches == 0
    assert {Decimal(sc.price_str(p)): Decimal(sc.size_str(q)) for p, q in b.bids.items()} == ref["bid"]
    assert {Decimal(sc.price_str(p)): Decimal(sc.size_str(q)) for p, q in b.asks.items()} == ref["offer"]
    bids, asks = b.top(25)
    assert [p for p, _ in bids] == sorted((p for p in b.bids), reverse=True)[:25]
    assert [p for p, _ in asks] == sorted(b.asks)[:25]
    assert bids[0][0] < asks[0][0]


def test_gap_invalidates_book_until_next_snapshot():
    b = Book("BTC-USD")
    b.apply_snapshot([(100, 1)], [(101, 1)], 1, 0)
    b.invalidate(1)
    assert not b.valid
    b.apply_snapshot([(100, 2)], [(102, 1)], 2, 2)
    assert b.valid and b.best_ask() == 102


# --- events -------------------------------------------------------------------

def test_every_real_trade_appears_once_with_aggressor_opposite_maker_side():
    want = {}
    for _pos, m in raw_messages():
        if m["channel"] == "market_trades":
            for ev in m["events"]:
                if ev["type"] == "update":
                    for t in ev["trades"]:
                        want[t["trade_id"]] = {"BUY": "sell", "SELL": "buy"}[t["side"]]
    got = {}
    for ev in replay_events(FIX):
        if isinstance(ev, Trades):
            ids = [int(t.trade_id) for t in ev.trades]
            assert ids == sorted(ids)  # chronological within a message
            for t in ev.trades:
                assert t.trade_id not in got
                got[t.trade_id] = t.aggressor
    assert got == want and len(got) > 1000


def test_events_come_in_release_order():
    positions = [ev.pos for ev in replay_events(FIX)]
    assert positions == sorted(positions)


# --- stream frames --------------------------------------------------------------

def all_frames():
    fb = FrameBuilder()
    frames = []
    for ev in replay_events(FIX):
        frames += fb.apply(ev)
    frames += fb.flush()
    return frames, fb


def test_stream_frames_follow_contract_on_real_data():
    frames, fb = all_frames()
    data = [f for f in frames if f["type"] in ("book", "trades", "gap")]
    pos = [f["release_pos"] for f in data]
    assert pos == sorted(pos), "release_pos must never decrease"
    assert all(f["v"] == 1 for f in frames)

    books = [f for f in frames if f["type"] == "book"]
    assert books and all(f["valid"] for f in books)
    for f in books:
        bb, ba, mid = Decimal(f["best_bid"]), Decimal(f["best_ask"]), Decimal(f["mid"])
        assert bb < ba and bb < mid < ba and mid == (bb + ba) / 2
        assert Decimal(f["spread"]) == ba - bb
        assert f["bids"][0][0] == f["best_bid"] and f["asks"][0][0] == f["best_ask"]
        assert len(f["bids"]) == len(f["asks"]) == 25
        assert [Decimal(p) for p, _ in f["bids"]] == sorted((Decimal(p) for p, _ in f["bids"]), reverse=True)

    # conflation: at most one book frame per product per 50 ms bucket of exchange time
    buckets = [f["ts_exch_us"] // (CONFLATION_MS * 1000) for f in books]
    assert len(buckets) == len(set(buckets))

    # the last book frame shows the final book exactly
    final = build_book()
    sc = scale_for("BTC-USD")
    assert books[-1]["best_bid"] == sc.price_str(final.best_bid())
    assert books[-1]["best_ask"] == sc.price_str(final.best_ask())


def test_trades_frames_carry_every_trade_as_decimal_strings():
    frames, _ = all_frames()
    trades = [t for f in frames if f["type"] == "trades" for t in f["trades"]]
    assert len({t["id"] for t in trades}) == len(trades) > 1000
    for t in trades:
        assert isinstance(t["price"], str) and isinstance(t["size"], str) and isinstance(t["ts_exch_us"], int)
        assert t["aggressor"] in ("buy", "sell")
        Decimal(t["price"]), Decimal(t["size"])


# --- server -------------------------------------------------------------------

@pytest.fixture
def client(tmp_path):
    """Server over a temp copy, so the background indexer never writes into the repo."""
    import shutil

    shutil.copytree(FIX, tmp_path / "btc-usd-2m")
    return TestClient(create_app(tmp_path))


def test_sessions_endpoint_lists_the_real_recording(client):
    rows = client.get("/api/sessions").json()
    row = next(r for r in rows if r["id"] == "btc-usd-2m")
    assert row["products"] == ["BTC-USD"] and row["status"] == "complete" and row["gaps"] == 0
    assert 110 <= row["duration_s"] <= 130 and isinstance(row["started_us"], int)


def test_replay_websocket_streams_hello_status_book_trades(client):
    with client.websocket_connect("/api/stream?session=btc-usd-2m&speed=64") as ws:
        hello = ws.receive_json()
        assert hello["type"] == "hello" and hello["mode"] == "replay" and hello["book_depth"] == 25
        seen = set()
        for _ in range(400):
            f = ws.receive_json()
            seen.add(f["type"])
            if {"status", "book", "trades"} <= seen:
                break
        assert {"status", "book", "trades"} <= seen


def test_seek_rebuilds_book_at_target(client):
    target = 2000
    fb = FrameBuilder()
    for ev in replay_events(FIX):
        if ev.pos >= target:
            break
        fb.apply(ev)
    expected = fb.book_frame("BTC-USD")
    with client.websocket_connect("/api/stream?session=btc-usd-2m&speed=0.25") as ws:
        ws.receive_json()
        ws.send_json({"type": "control", "action": "pause"})
        ws.send_json({"type": "control", "action": "seek", "release_pos": target})
        for _ in range(500):
            f = ws.receive_json()
            if f["type"] == "book" and f["release_pos"] == expected["release_pos"]:
                break
        assert f["bids"] == expected["bids"] and f["asks"] == expected["asks"]


def test_unknown_session_gets_error_frame(client):
    with client.websocket_connect("/api/stream?session=../../etc") as ws:
        f = ws.receive_json()
        assert f["type"] == "error" and f["code"] == "MM-API-001"


def test_live_mode_refuses_an_unknown_product(client):
    with client.websocket_connect("/api/stream?mode=live&product=DOGE-USD") as ws:
        assert ws.receive_json()["code"] == "MM-API-002"


# --- seek checkpoints -----------------------------------------------------------

def test_checkpoint_restore_equals_replay_from_start(tmp_path):
    import shutil

    from mmlab.api import checkpoints

    sess = tmp_path / "s"
    shutil.copytree(FIX, sess)
    idx = checkpoints.build(sess, every_s=20)
    assert len(idx["positions"]) >= 4 and checkpoints.load_index(sess) == idx
    for target in (1, idx["positions"][1], idx["positions"][2] + 37, 2900):
        fb, _it, pending = checkpoints.restore(sess, target)
        ref = FrameBuilder()
        for ev in replay_events(FIX):
            if ev.pos >= target:
                break
            ref.apply(ev)
        assert fb.book_frame("BTC-USD") == ref.book_frame("BTC-USD")
        assert pending is None or pending.pos >= target


def test_stale_index_is_ignored(tmp_path):
    import json
    import shutil

    from mmlab.api import checkpoints

    sess = tmp_path / "s"
    shutil.copytree(FIX, sess)
    checkpoints.build(sess, every_s=20)
    p = checkpoints.index_path(sess)
    idx = json.loads(p.read_text())
    idx["records"] = 1
    p.write_text(json.dumps(idx))
    assert checkpoints.load_index(sess) is None


def test_long_recorded_pause_is_not_replayed_in_real_time(tmp_path):
    """A host sleep left a 19-minute hole in a real recording; replay must not freeze on it.
    Splice: the real fixture with its receive times shifted by 10 minutes after record 1500."""
    import io
    import json as _json
    import shutil
    import time as _time

    import zstandard

    from mmlab.feed.session import MESSAGES

    sess = tmp_path / "paused"
    shutil.copytree(FIX, sess)
    lines = []
    for r in iter_records(FIX):
        if r["pos"] > 1500:
            r["recv_ns"] += 600 * 1_000_000_000
        lines.append(_json.dumps(r) + "\n")
    (sess / MESSAGES).write_bytes(zstandard.ZstdCompressor().compress("".join(lines).encode()))
    client = TestClient(create_app(tmp_path))
    with client.websocket_connect("/api/stream?session=paused&speed=8") as ws:
        ws.receive_json()
        ws.send_json({"type": "control", "action": "seek", "release_pos": 1490})
        t0 = _time.monotonic()
        while True:
            f = ws.receive_json()
            if f["type"] in ("book", "trades") and f["release_pos"] > 1520:
                break
    assert _time.monotonic() - t0 < 10  # without collapsing, the 10-minute pause takes 75 s at 8x
