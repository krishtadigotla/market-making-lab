"""LIVE mode without the network: the Coinbase socket is replaced by one that serves the real
ETH recording's messages verbatim, in recorded order. Everything downstream is the real code."""
import asyncio
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from mmlab.api.live import LiveHub
from mmlab.api.server import create_app, make_live_bot
from mmlab.api.stream import BotFrames, FrameBuilder
from mmlab.engine.bot import Desk, load_fee_table, load_params
from mmlab.feed.events import replay_events
from mmlab.feed.session import iter_records, read_meta

ETH = Path(__file__).resolve().parents[1] / "fixtures" / "sessions" / "eth-usd-5m"
RAWS = [r["raw"] for r in iter_records(ETH) if "raw" in r]
COMPARED = {"book", "trades", "fill", "markout", "pnl", "markouts", "desk", "risk", "alert", "quotes", "gap"}


class RecordedCoinbase:
    """A websocket that plays back real recorded messages; ``gate`` pauses it after ``pause_at``."""

    def __init__(self, raws, pause_at=None):
        self.raws = list(raws)
        self.sent: list[str] = []
        self.pause_at = pause_at
        self.gate = asyncio.Event()
        self.served = 0

    def __call__(self, url):
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def send(self, frame):
        self.sent.append(frame)

    async def recv(self):
        if self.served == self.pause_at and not self.gate.is_set():
            await self.gate.wait()
        if self.served >= len(self.raws):
            await asyncio.sleep(3600)
        self.served += 1
        await asyncio.sleep(0)
        return self.raws[self.served - 1]


async def run_hub(tmp_path, feed, during=None):
    hub = LiveHub(["ETH-USD"], tmp_path, make_live_bot, connect=feed)
    q = hub.join()
    snapshot = []
    while not q.empty():
        snapshot.append(q.get_nowait())
    hub.start()
    if during is not None:
        await during(hub, feed)
    while feed.served < len(feed.raws) or not hub.records.empty():
        await asyncio.sleep(0.01)
    await hub.close()
    frames = []
    while not q.empty():
        frames.append(q.get_nowait())
    return hub, snapshot + frames, len(snapshot)


def replay_frames(session):
    p = read_meta(session)["products"][0]
    fb, bf = FrameBuilder(), BotFrames(Desk({p: load_params(p)}, load_fee_table(session)))
    out = []
    for ev in replay_events(session):
        b = fb.apply(ev)
        out += b + bf.apply(ev, b)
    return out + fb.flush() + bf.flush()


def comparable(frames):
    return [json.dumps(f, sort_keys=True) for f in frames if f["type"] in COMPARED]


def test_live_equals_a_replay_of_its_own_recording(tmp_path):
    feed = RecordedCoinbase(RAWS)
    hub, frames, n_snap = asyncio.run(run_hub(tmp_path, feed))
    assert frames[0]["type"] == "hello" and frames[0]["mode"] == "live" and frames[0]["bot"]["products"] == ["ETH-USD"]
    session = tmp_path / hub.session_id
    assert read_meta(session)["status"] == "interrupted"  # stopped by the hub, finalized cleanly
    assert [r["raw"] for r in iter_records(session) if "raw" in r] == RAWS
    live = comparable(frames[n_snap:])  # after the join snapshot
    assert sum(1 for f in frames if f["type"] == "fill") > 50
    assert live == comparable(replay_frames(session))
    statuses = [f["feed"] for f in frames if f["type"] == "status"]
    assert statuses[0] == "connecting" and "live" in statuses and statuses[-1] == "ended"


def test_only_subscriptions_are_ever_sent_to_coinbase(tmp_path):
    feed = RecordedCoinbase(RAWS)
    asyncio.run(run_hub(tmp_path, feed))
    assert feed.sent
    for frame in feed.sent:
        assert json.loads(frame)["type"] == "subscribe"


def test_live_kill_is_recorded_and_replays_at_the_same_position(tmp_path):
    feed = RecordedCoinbase(RAWS, pause_at=len(RAWS) // 2)

    async def kill_midway(hub, feed):
        while feed.served < feed.pause_at or not hub.records.empty():
            await asyncio.sleep(0.01)
        await hub.control("kill")
        feed.gate.set()

    hub, frames, _ = asyncio.run(run_hub(tmp_path, feed, kill_midway))
    session = tmp_path / hub.session_id
    controls = [r for r in iter_records(session) if r.get("marker") == "control"]
    assert [c["action"] for c in controls] == ["kill"]
    live_kill = next(f for f in frames if f["type"] == "alert" and f["code"] == "KILL")
    replay_kill = next(f for f in replay_frames(session) if f["type"] == "alert" and f["code"] == "KILL")
    assert live_kill == replay_kill and live_kill["release_pos"] == controls[0]["pos"]


def test_live_over_the_websocket(tmp_path):
    feed = RecordedCoinbase(RAWS)
    client = TestClient(create_app(tmp_path, live_connect=feed))
    with client.websocket_connect("/api/stream?mode=live") as ws:
        h = ws.receive_json()
        assert h["mode"] == "live" and h["minor"] == 1 and h["products"] == ["ETH-USD"]
        ws.send_json({"type": "control", "action": "seek", "release_pos": 5})
        ws.send_json({"type": "control", "action": "order"})
        codes = []
        for _ in range(20000):
            f = ws.receive_json()
            if f["type"] == "error":
                codes.append(f["code"])
            if len(codes) == 2:
                break
        assert codes == ["MM-API-003", "MM-API-005"]
        f = next(f for f in iter(ws.receive_json, None) if f["type"] == "fill")
        assert f["product"] == "ETH-USD"


class SlowSocket:
    """A live viewer whose socket stops accepting frames until ``unblock`` is set; it never sends controls."""

    def __init__(self):
        self.unblock, self.sent, self.closed = asyncio.Event(), [], False

    async def send_json(self, f):
        await self.unblock.wait()
        self.sent.append(f)

    async def receive_text(self):
        await asyncio.Event().wait()

    async def close(self):
        self.closed = True


def test_a_live_viewer_that_falls_behind_is_dropped_with_mm_api_006_and_the_others_keep_streaming(tmp_path, monkeypatch):
    # Value: protects=one stuck tab cannot stall the shared live hub, and it is told why it was dropped;
    # fails_when=QueueFull escapes the broadcast, the slow client is kept, or its socket never gets MM-API-006;
    # why_new=only the web model's handling of the error frame was tested; seam=none (test-side constant);
    # no_claim=real socket backpressure (stub socket, real hub and live_stream code)
    import mmlab.api.live as live
    from mmlab.api.server import live_stream

    monkeypatch.setattr(live, "CLIENT_QUEUE_MAX", 50)

    async def go():
        hub = LiveHub(["ETH-USD"], tmp_path, lambda products: None)
        slow = SlowSocket()
        task = asyncio.create_task(live_stream(slow, hub, bot=False))
        await asyncio.sleep(0.05)
        fast = hub.join()
        frames = [hub.status_frame() for _ in range(60)]
        for i in range(0, 60, 10):
            hub._broadcast(frames[i:i + 10])
            while not fast.empty():
                fast.get_nowait()  # the fast viewer keeps up
        assert fast in hub.clients and len(hub.clients) == 1  # only the slow one was dropped
        slow.unblock.set()
        await asyncio.wait_for(task, 5)
        errors = [f for f in slow.sent if f["type"] == "error"]
        assert [e["code"] for e in errors] == ["MM-API-006"] and slow.closed

    asyncio.run(go())
