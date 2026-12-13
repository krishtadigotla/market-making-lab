"""Stream format v1.1 (the bot's frames) on the real recordings, offline and over the WebSocket."""
import shutil
from fractions import Fraction
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from mmlab.api.server import create_app
from mmlab.api.stream import BotFrames, FrameBuilder
from mmlab.engine.bot import Desk, RunResult, load_fee_table, load_params
from mmlab.engine.execution import MODELS
from mmlab.feed.events import replay_events
from mmlab.feed.session import read_meta
from mmlab.study.pnl import analyze_run, public

FIX_ROOT = Path(__file__).resolve().parents[1] / "fixtures" / "sessions"
BTC, ETH = FIX_ROOT / "btc-usd-2m", FIX_ROOT / "eth-usd-5m"
BOT_TYPES = {"quotes", "fill", "markout", "pnl", "markouts", "desk", "risk", "alert"}


def stream(session):
    p = read_meta(session)["products"][0]
    desk = Desk({p: load_params(p)}, load_fee_table(session))
    fb, bf = FrameBuilder(), BotFrames(desk)
    frames = []
    for ev in replay_events(session):
        b = fb.apply(ev)
        frames += b + bf.apply(ev, b)
    frames += fb.flush() + bf.flush()
    return desk, bf, frames


@pytest.fixture(scope="module", params=[BTC, ETH], ids=["btc", "eth"])
def streamed(request):
    return (request.param, *stream(request.param))


def test_last_pnl_frame_equals_the_offline_report(streamed):
    session, desk, bf, frames = streamed
    last = [f for f in frames if f["type"] == "pnl"][-1]
    rep = public(analyze_run(RunResult(str(session), desk, 0)))
    for m in MODELS:
        assert last["models"][m]["components"] == rep["models"][m]["components_usd"]
        assert last["models"][m]["total"] == rep["models"][m]["total_usd"]
    assert last["band"] == rep["band"]


def test_every_pnl_frame_keeps_the_identity(streamed):
    _, desk, _, frames = streamed
    for f in (f for f in frames if f["type"] == "pnl"):
        for m, r in f["models"].items():
            for tier, total in r["total"].items():
                s = sum(Fraction(v) for v in r["components"].values()) - Fraction(r["fees"][tier])
                assert abs(s - Fraction(total)) <= Fraction(4, 10**6)  # each figure is rounded to 1e-6


def test_frames_are_v1_with_known_types_and_ordered_release_pos(streamed):
    _, _, _, frames = streamed
    last = -1
    for f in frames:
        assert f["v"] == 1
        if "release_pos" in f:
            assert f["release_pos"] >= last, f
            last = f["release_pos"]
    assert BOT_TYPES <= {f["type"] for f in frames} | {"alert"}


def test_quotes_only_ride_with_a_book_frame(streamed):
    _, _, _, frames = streamed
    prev = None
    for f in frames:
        if f["type"] == "quotes":
            assert prev in ("book", "quotes", "fill"), prev
        if f["type"] in ("book", "quotes", "fill"):
            prev = f["type"]
        elif f["type"] not in ("markout",):
            prev = f["type"]


def test_fill_frames_carry_the_fill_detail(streamed):
    _, desk, _, frames = streamed
    fills = [f for f in frames if f["type"] == "fill"]
    assert len(fills) == len(desk.fills)
    for f in fills:
        assert set(f["queue_ahead_before"]) == set(MODELS)
        assert set(f["fee"]) == set(desk.rates)
        assert f["cause"] in ("at_price", "trade_through")
        assert (f["book"] is not None) == (f["model"] == "probabilistic")
    ids = [f["fill_id"] for f in fills]
    assert len(set(ids)) == len(ids)


def test_every_fill_gets_every_markout_horizon_once(streamed):
    _, _, bf, frames = streamed
    fills = {f["fill_id"] for f in frames if f["type"] == "fill"}
    marks = [(f["fill_id"], f["horizon_s"]) for f in frames if f["type"] == "markout"]
    assert len(marks) == len(set(marks)) == len(fills) * 4


# ---- over the WebSocket ----------------------------------------------------------------

@pytest.fixture
def client(tmp_path):
    shutil.copytree(ETH, tmp_path / "eth-usd-5m")
    return TestClient(create_app(tmp_path))


def _until(ws, pred, n=20000):
    for _ in range(n):
        f = ws.receive_json()
        if pred(f):
            return f
    raise AssertionError("frame not seen")


def test_hello_announces_minor_1_and_the_bot(client):
    with client.websocket_connect("/api/stream?session=eth-usd-5m&speed=64") as ws:
        h = ws.receive_json()
        assert h["v"] == 1 and h["minor"] == 1
        bot = h["bot"]
        assert bot["products"] == ["ETH-USD"] and bot["primary_model"] == "probabilistic"
        assert bot["fee_table"]["verified"] is True and set(bot["fee_tiers"]) == {"retail", "top"}
        assert bot["fee_table"]["ladder"][0]["name"] == "VIP 8"
        assert bot["params"]["ETH-USD"]["quote_size"] == "0.05"
        _until(ws, lambda f: f["type"] == "fill")


def test_bot_can_be_turned_off(client):
    with client.websocket_connect("/api/stream?session=eth-usd-5m&speed=64&bot=0") as ws:
        assert ws.receive_json()["bot"] is None
        n = 0
        while True:
            f = ws.receive_json()
            assert f["type"] not in BOT_TYPES
            n += 1
            if f["type"] == "status" and f["feed"] == "ended":
                break
        assert n > 100


def test_kill_and_confirmed_resume_over_the_socket(client):
    with client.websocket_connect("/api/stream?session=eth-usd-5m&speed=64") as ws:
        ws.receive_json()
        _until(ws, lambda f: f["type"] == "quotes")
        ws.send_json({"type": "control", "action": "kill"})
        a = _until(ws, lambda f: f["type"] == "alert" and f["code"] == "KILL")
        assert a["level"] == "halt"
        r = _until(ws, lambda f: f["type"] == "risk")
        assert r["kill"]["engaged"] and r["kill"]["by"] == "user" and r["products"]["ETH-USD"]["halted"] == "kill"
        ws.send_json({"type": "control", "action": "resume"})
        assert _until(ws, lambda f: f["type"] == "error")["code"] == "MM-API-003"
        ws.send_json({"type": "control", "action": "resume", "confirm": True})
        _until(ws, lambda f: f["type"] == "alert" and f["code"] == "RESUME")
        r = _until(ws, lambda f: f["type"] == "risk")
        assert not r["kill"]["engaged"]


def test_ticket_controls_are_reserved(client):
    with client.websocket_connect("/api/stream?session=eth-usd-5m&speed=64") as ws:
        ws.receive_json()
        ws.send_json({"type": "control", "action": "order", "side": "buy"})
        assert _until(ws, lambda f: f["type"] == "error")["code"] == "MM-API-005"


def test_seek_rebuilds_the_bot_with_its_kill(client):
    events = list(replay_events(ETH))
    target = events[len(events) // 2].pos
    with client.websocket_connect("/api/stream?session=eth-usd-5m&speed=64") as ws:
        ws.receive_json()
        _until(ws, lambda f: f["type"] == "quotes")
        ws.send_json({"type": "control", "action": "kill"})
        _until(ws, lambda f: f["type"] == "alert" and f["code"] == "KILL")
        ws.send_json({"type": "control", "action": "pause"})
        ws.send_json({"type": "control", "action": "seek", "release_pos": target})
        r = _until(ws, lambda f: f["type"] == "risk" and f["release_pos"] >= target - 1)
        assert r["kill"]["engaged"]  # the kill happened before the target, so it still holds
