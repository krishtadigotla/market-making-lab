"""Replay-only public host: replay-only, trusted proxy IPs, stream limits, health, startup indexing."""
import shutil
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from mmlab.api import checkpoints
from mmlab.ops.demo import CLOSE_TRY_AGAIN, build_app, index_sessions

FIXTURE = Path(__file__).resolve().parents[3] / "fixtures" / "sessions" / "btc-usd-2m"
SID = FIXTURE.name
CADDY = "172.30.0.2"
STREAM = f"/api/stream?session={SID}"


@pytest.fixture
def root(tmp_path):
    shutil.copytree(FIXTURE, tmp_path / SID)
    index_sessions(tmp_path)
    return tmp_path


def client(root, peer=CADDY, **kw):
    return TestClient(build_app(root, [CADDY], **kw), client=(peer, 40000))


def opened(ws) -> dict:
    hello = ws.receive_json()
    assert hello["type"] == "hello"
    return hello


def refused(c, url, headers=None) -> str:
    with c.websocket_connect(url, headers=headers or {}) as ws:
        with pytest.raises(WebSocketDisconnect) as e:
            ws.receive_json()
    assert e.value.code == CLOSE_TRY_AGAIN
    return e.value.reason


def test_live_mode_is_refused_on_the_replay_host(root):
    assert "live mode is not available" in refused(client(root), "/api/stream?mode=live")


def test_per_ip_limit_counts_real_clients_behind_the_proxy(root):
    c = client(root, per_ip=2)
    a = {"x-forwarded-for": "203.0.113.7"}
    with c.websocket_connect(STREAM, headers=a) as w1, c.websocket_connect(STREAM, headers=a) as w2:
        opened(w1), opened(w2)
        assert "too many streams" in refused(c, STREAM, a)
        with c.websocket_connect(STREAM, headers={"x-forwarded-for": "198.51.100.9"}) as other:
            opened(other)  # a different visitor behind the same proxy is not blocked


def test_forwarded_header_from_an_untrusted_peer_is_ignored(root):
    c = client(root, peer="192.0.2.50", per_ip=1)
    with c.websocket_connect(STREAM, headers={"x-forwarded-for": "203.0.113.1"}) as ws:
        opened(ws)
        # a spoofed, different X-Forwarded-For does not buy a second slot
        assert "too many streams" in refused(c, STREAM, {"x-forwarded-for": "203.0.113.2"})


def test_total_replay_cap_and_slot_release(root):
    c = client(root, per_ip=1, max_replays=1)  # per_ip may not exceed the total
    with c.websocket_connect(STREAM, headers={"x-forwarded-for": "203.0.113.1"}) as ws:
        opened(ws)
        assert "replay busy" in refused(c, STREAM, {"x-forwarded-for": "203.0.113.2"})
    with c.websocket_connect(STREAM, headers={"x-forwarded-for": "203.0.113.2"}) as ws:
        opened(ws)  # the slot came back when the first stream closed


def test_health_is_ok_with_a_replayable_session_and_503_without(root, tmp_path_factory):
    r = client(root).get("/api/health")
    assert r.status_code == 200 and r.json()["ok"] and r.json()["sessions"] == 1
    empty = tmp_path_factory.mktemp("empty")
    r = client(empty).get("/api/health")
    assert r.status_code == 503 and not r.json()["ok"]


def test_no_write_routes(root):
    c = client(root)
    for method in ("post", "put", "delete"):
        assert getattr(c, method)("/api/sessions").status_code == 405


def test_startup_indexes_missing_sessions_once(tmp_path):
    shutil.copytree(FIXTURE, tmp_path / SID)
    shutil.rmtree(tmp_path / SID / "checkpoints", ignore_errors=True)
    assert index_sessions(tmp_path) == [SID]
    assert checkpoints.load_index(tmp_path / SID) is not None
    assert index_sessions(tmp_path) == []


def test_default_caps_four_streams_per_visitor_within_ten_in_total(root):
    # The per-IP cap was 16 against a total of 10, so one visitor could take every replay slot.
    from contextlib import ExitStack

    from mmlab.ops.demo import MAX_REPLAYS, PER_IP
    assert (PER_IP, MAX_REPLAYS) == (4, 10)
    c = client(root)  # the defaults the deployed host runs with
    a = {"x-forwarded-for": "203.0.113.7"}
    with ExitStack() as stack:
        for _ in range(PER_IP):
            opened(stack.enter_context(c.websocket_connect(STREAM, headers=a)))
        assert "max 4" in refused(c, STREAM, a)
        opened(stack.enter_context(c.websocket_connect(STREAM, headers={"x-forwarded-for": "198.51.100.9"})))


@pytest.mark.parametrize("per_ip,max_replays", [(11, 10), (0, 10)])
def test_inconsistent_caps_are_refused_at_startup(root, per_ip, max_replays):
    with pytest.raises(ValueError, match="per-ip"):
        build_app(root, [CADDY], per_ip=per_ip, max_replays=max_replays)
