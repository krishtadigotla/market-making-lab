"""Backend fixes for the UI lane: snapshot coalescing, a valid:false book at a gap, controls that
take effect during quiet stretches, and aggregated noisy alerts with full counts kept."""
import asyncio
import io
import json
import shutil
import time
from collections import Counter
from pathlib import Path

import zstandard
from fastapi.testclient import TestClient

from mmlab.api.server import UI_SNAPSHOT_S, Coalescer, create_app
from mmlab.api.stream import FrameBuilder
from mmlab.engine.bot import ALERT_WINDOW_NS, Desk, load_fee_table, load_params
from mmlab.feed.events import FeedGap, replay_events
from mmlab.feed.session import MESSAGES, iter_records

ROOT = Path(__file__).resolve().parents[1]
BTC = ROOT / "fixtures" / "sessions" / "btc-usd-2m"
ETH = ROOT / "fixtures" / "sessions" / "eth-usd-5m"


# ---- 1. coalescing ----------------------------------------------------------------------
class Clock:
    t = 0.0

    def __call__(self):
        return self.t


def _book(pos, valid=True, product="BTC-USD"):
    return {"type": "book", "product": product, "release_pos": pos, "valid": valid}


def test_coalescer_holds_the_newest_snapshot_and_never_holds_discrete_frames():
    sent, clock = [], Clock()

    async def send(f):
        sent.append(f)

    async def go():
        co = Coalescer(send, 0.1, clock)
        await co.send(_book(1))                       # first: out at once
        await co.send(_book(2))                       # inside the interval: held
        await co.send({"type": "quotes", "product": "BTC-USD", "release_pos": 2})
        await co.send({"type": "fill", "product": "BTC-USD", "release_pos": 3})  # discrete: out
        await co.send(_book(4))                       # replaces book 2
        assert [f["release_pos"] for f in sent] == [1, 3]
        assert co.next_due() == 0.1
        clock.t = 0.1
        await co.flush_due()                          # book then its quotes, together
        assert [(f["type"], f["release_pos"]) for f in sent[2:]] == [("book", 4), ("quotes", 2)]
        await co.send(_book(5))
        await co.send(_book(6, valid=False))          # a gap's book: at once, supersedes 5
        await co.flush_all()
        assert [f["release_pos"] for f in sent[4:]] == [6]
        await co.send({"type": "pnl", "product": "BTC-USD", "release_pos": 7, "final": True})
        assert sent[-1]["release_pos"] == 7

    asyncio.run(go())


def test_replay_at_high_speed_sends_at_most_10_book_frames_a_second(tmp_path):
    shutil.copytree(BTC, tmp_path / "btc")
    client = TestClient(create_app(tmp_path))
    times, counts = [], Counter()
    with client.websocket_connect("/api/stream?session=btc&speed=12") as ws:
        ws.receive_json()
        t0 = time.monotonic()
        while time.monotonic() - t0 < 4:
            f = ws.receive_json()
            counts[f["type"]] += 1
            if f["type"] == "book":
                times.append(time.monotonic())
    # uncoalesced, this 2-minute BTC recording sends ~200 book frames/s at 12x
    span = times[-1] - times[0]
    assert len(times) <= span / UI_SNAPSHOT_S + 2
    assert counts["quotes"] <= counts["book"] + 1
    assert counts["fill"] > 0 and counts["trades"] > 0


# ---- 2. a valid:false book at a gap ----------------------------------------------------
def test_a_gap_sends_an_invalid_book_frame():
    fb = FrameBuilder()
    for ev in replay_events(BTC):
        fb.apply(ev)
        if fb.books and fb.feed == "replay" and ev.pos > 200:
            break
    frames = fb.apply(FeedGap(pos=ev.pos + 1, recv_ns=ev.recv_ns, reason="sequence gap"))
    types = [f["type"] for f in frames]
    assert types[:2] == ["gap", "status"]
    book = frames[types.index("book")]
    assert book["valid"] is False and book["bids"] == [] and book["mid"] is None


# ---- 3. controls during a quiet stretch --------------------------------------------------
def _with_quiet_stretch(tmp_path, after_pos, seconds):
    sess = tmp_path / "quiet"
    shutil.copytree(BTC, sess)
    lines = []
    for r in iter_records(BTC):
        if r["pos"] > after_pos:
            r["recv_ns"] += int(seconds * 1e9)
        lines.append(json.dumps(r) + "\n")
    (sess / MESSAGES).write_bytes(zstandard.ZstdCompressor().compress("".join(lines).encode()))
    return sess


def test_pause_and_seek_take_effect_inside_a_quiet_stretch(tmp_path):
    """Real fixture with a 4.5 s silence spliced in (under the 5 s collapse threshold)."""
    _with_quiet_stretch(tmp_path, 1500, 4.5)
    client = TestClient(create_app(tmp_path))
    with client.websocket_connect("/api/stream?session=quiet&speed=1&bot=0") as ws:
        ws.receive_json()
        ws.send_json({"type": "control", "action": "seek", "release_pos": 1495})
        while True:  # play into the silence
            f = ws.receive_json()
            if f.get("release_pos", 0) >= 1500 and f["type"] in ("book", "trades"):
                break
        time.sleep(0.3)
        t0 = time.monotonic()
        ws.send_json({"type": "control", "action": "pause"})
        while not (f["type"] == "status" and f["playing"] is False):
            f = ws.receive_json()
        assert time.monotonic() - t0 < 1.0  # before the fix: up to the rest of the 4.5 s
        t0 = time.monotonic()
        ws.send_json({"type": "control", "action": "seek", "release_pos": 100})
        while not (f["type"] == "book" and f["release_pos"] < 200):
            f = ws.receive_json()
        assert time.monotonic() - t0 < 2.0


# ---- 4. aggregated noisy alerts ---------------------------------------------------------
def test_noisy_alerts_are_aggregated_and_counted_in_full():
    d = Desk({"ETH-USD": load_params("ETH-USD")}, load_fee_table())
    for i in range(130):  # one every second for 130 s of exchange time
        d.now_ns, d.pos = i * 1_000_000_000, i
        d._alert("info", "POST_ONLY_REJECT", "ETH-USD", "rejected")
    d._alert("halt", "KILL", None, "killed")  # not noisy: always shown
    shown = [a for a in d.alerts if a.code == "POST_ONLY_REJECT"]
    assert len(shown) == 130 * 1_000_000_000 // ALERT_WINDOW_NS + 1  # one per 60 s window
    assert [a.repeats for a in shown] == [0, 59, 59]
    assert "59 more" in shown[1].message
    assert d.alert_counts[("POST_ONLY_REJECT", "ETH-USD")] == 130
    assert [a.code for a in d.alerts].count("KILL") == 1


def test_desk_frames_and_reports_keep_full_alert_counts():
    from mmlab.api.stream import BotFrames
    from mmlab.engine.bot import run_session
    from mmlab.study.pnl import analyze_run

    rep = analyze_run(run_session(ETH))
    total = sum(rep["alerts"].values())
    assert rep["alerts_shown"] <= total
    fb, bf = FrameBuilder(), BotFrames(Desk({"ETH-USD": load_params("ETH-USD")}, load_fee_table(ETH)))
    desk = None
    for ev in replay_events(ETH):
        b = fb.apply(ev)
        for f in bf.apply(ev, b):
            if f["type"] == "desk":
                desk = f
    assert sum(desk["alert_counts"].values()) <= total and desk["alert_counts"]
