"""Regression tests for the /review findings on feat/v2-recorder (2026-12-12)."""
import asyncio
import shutil
from pathlib import Path

from fastapi.testclient import TestClient

from mmlab.api.live import LiveHub
from mmlab.api.server import Coalescer, create_app, make_live_bot

from test_live import RAWS, RecordedCoinbase

ROOT = Path(__file__).resolve().parents[1]
BTC = ROOT / "fixtures" / "sessions" / "btc-usd-2m"


class NoHub(LiveHub):
    started: list = []

    def start(self):
        NoHub.started.append(self.products)
        self._tasks = []


def test_demo_host_refuses_live_even_with_a_repeated_mode_parameter(tmp_path, monkeypatch):
    import mmlab.api.live as live
    from mmlab.ops.demo import build_app

    monkeypatch.setattr(live, "LiveHub", NoHub)
    NoHub.started = []
    shutil.copytree(BTC, tmp_path / "btc")
    client = TestClient(build_app(tmp_path, []))
    for q in ("mode=live", "mode=replay&mode=live", "mode=live&mode=replay"):
        try:
            with client.websocket_connect(f"/api/stream?{q}") as ws:
                f = ws.receive_json()
                assert f["type"] == "error" and f["code"] == "MM-API-002"
        except Exception as e:  # the guard closes before the app answers
            assert "1013" in repr(e) or "WebSocketDisconnect" in type(e).__name__
    assert NoHub.started == []


def test_the_app_itself_refuses_live_when_live_is_off(tmp_path):
    client = TestClient(create_app(tmp_path, allow_live=False))
    with client.websocket_connect("/api/stream?mode=replay&mode=live") as ws:
        assert ws.receive_json()["code"] == "MM-API-002"


def test_live_refuses_a_foreign_browser_origin(tmp_path):
    client = TestClient(create_app(tmp_path, live_connect=RecordedCoinbase(RAWS)))
    with client.websocket_connect("/api/stream?mode=live", headers={"origin": "https://evil.example"}) as ws:
        assert ws.receive_json()["code"] == "MM-API-002"
    with client.websocket_connect("/api/stream?mode=live", headers={"origin": "http://localhost:5173"}) as ws:
        assert ws.receive_json()["type"] == "hello"


def test_malformed_seek_and_speed_get_an_error_not_a_dropped_stream(tmp_path):
    shutil.copytree(BTC, tmp_path / "btc")
    client = TestClient(create_app(tmp_path))
    with client.websocket_connect("/api/stream?session=btc&speed=4&bot=0") as ws:
        ws.receive_json()
        for msg in ({"action": "seek", "release_pos": "x"}, {"action": "seek", "release_pos": -5},
                    {"action": "speed", "value": "fast"}, {"action": "speed", "value": True}):
            ws.send_json({"type": "control", **msg})
        codes = []
        while len(codes) < 4:
            f = ws.receive_json()
            if f["type"] == "error":
                codes.append(f["code"])
        assert codes == ["MM-API-003"] * 4
        ws.send_json({"type": "control", "action": "seek", "release_pos": 10})
        assert any(ws.receive_json()["type"] == "book" for _ in range(50))  # still alive


def test_control_frames_never_arrive_before_older_held_snapshots():
    sent = []

    async def send(f):
        sent.append(f)

    async def go():
        co = Coalescer(send, 10.0)  # long interval: everything after the first is held
        await co.send({"type": "risk", "product": None, "release_pos": 1, "kill": False})
        await co.send({"type": "risk", "product": None, "release_pos": 2, "kill": False})  # held
        await co.send_now([{"type": "risk", "product": None, "release_pos": 2, "kill": True}])
        await co.flush_all()

    asyncio.run(go())
    assert [f["kill"] for f in sent] == [False, False, True]  # the kill is last, nothing stale after it


def test_a_bot_off_client_of_a_shared_hub_sees_no_bot_frames(tmp_path):
    client = TestClient(create_app(tmp_path, live_connect=RecordedCoinbase(RAWS)))
    with client.websocket_connect("/api/stream?mode=live") as a, \
            client.websocket_connect("/api/stream?mode=live&bot=0") as b:
        assert a.receive_json()["bot"] is not None
        assert b.receive_json()["bot"] is None
        types = set()
        for _ in range(300):
            types.add(b.receive_json()["type"])
        assert "book" in types and not types & {"quotes", "fill", "pnl", "risk", "desk", "alert"}
        b.send_json({"type": "control", "action": "kill"})
        while (f := b.receive_json())["type"] != "error":
            pass
        assert f["code"] == "MM-API-003"


def test_a_failing_live_engine_stops_the_hub_and_says_so(tmp_path):
    def broken_bot(products):
        bf = make_live_bot(products)

        def boom(ev, frames, quiet=False):
            if ev.pos > 50:
                raise ValueError("boom")
            return []
        bf.apply = boom
        return bf

    async def go():
        hub = LiveHub(["ETH-USD"], tmp_path, broken_bot, connect=RecordedCoinbase(RAWS))
        q = hub.join()
        hub.start()
        await asyncio.wait_for(hub.stop.wait(), 10)
        await hub.close()
        frames = []
        while not q.empty():
            frames.append(q.get_nowait())
        return hub, frames

    hub, frames = asyncio.run(go())
    assert not hub.running and "boom" in hub.failed
    err = next(f for f in frames if f["type"] == "error")
    assert err["code"] == "MM-API-007"
    assert frames[-1]["type"] == "status" and frames[-1]["feed"] == "ended"
    assert (tmp_path / hub.session_id / "meta.json").exists()  # the recording was finalized
