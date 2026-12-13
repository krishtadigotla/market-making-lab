# Regression: ISSUE-002 — a seek with the bot re-ran it from the session start (7–23 s on a 2-hour session)
# Found by /qa on 2026-12-12
# Report: .gstack/qa-reports/run-20261212T173028Z/qa-report-mmlab-terminal-2026-12-12.md
"""Seeks re-run the bot from a per-viewer saved state, capped at 4 per viewer.

Invariants: a bot restored from saved states is identical to one re-run from the start (same frames),
a kill or resume never leaks into a state saved without it, at most 4 states are kept, and on the real
2-hour ETH session a mid-session seek takes at most 3 s once the viewer has been nearby.
"""
import shutil
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import mmlab.api.server as server
from mmlab.api.server import BOT_SNAPSHOTS_MAX, BotSnapshots, create_app, rebuild_bot
from mmlab.feed.events import replay_events

ROOT = Path(__file__).resolve().parents[1]
ETH5 = ROOT / "fixtures" / "sessions" / "eth-usd-5m"
ETH2H = ROOT / "sessions" / "20261212T043347Z-eth-usd"
PRODUCTS = ["ETH-USD"]


def panels(bf):
    """Everything a client sees about the bot right after a seek."""
    return [{k: v for k, v in f.items()} for f in bf.after_seek()]


@pytest.fixture
def small_spacing(monkeypatch):
    monkeypatch.setattr(server, "BOT_SNAPSHOT_EVERY", 300)


def positions(n):
    last = list(replay_events(ETH5))[-1].pos
    return [last * i // n for i in range(1, n)]


def test_restored_bot_equals_a_full_rerun(small_spacing):
    snaps = BotSnapshots()
    for target in [positions(8)[i] for i in (5, 2, 6, 3, 1, 6)]:  # forward, back, repeat
        via_snaps = rebuild_bot(ETH5, PRODUCTS, target, [], snaps)
        fresh = rebuild_bot(ETH5, PRODUCTS, target, [])
        assert panels(via_snaps) == panels(fresh), target
        assert len(snaps.items) <= BOT_SNAPSHOTS_MAX


def test_at_most_four_states_are_kept_and_the_oldest_goes(small_spacing):
    snaps = BotSnapshots()
    rebuild_bot(ETH5, PRODUCTS, positions(2)[0], [], snaps)
    kept = [p for p, _, _ in snaps.items]
    assert len(kept) == BOT_SNAPSHOTS_MAX == 4
    assert kept == sorted(kept)  # the earliest saves were the ones dropped
    assert snaps.nbytes < 4 * 3_000_000


def test_a_kill_never_leaks_into_states_saved_without_it(small_spacing):
    late, early, mid = positions(8)[6], positions(8)[1], positions(8)[3]
    snaps = BotSnapshots()
    rebuild_bot(ETH5, PRODUCTS, late, [], snaps)  # states saved with no kill
    kill = [(early, {"action": "kill"})]
    via_snaps = rebuild_bot(ETH5, PRODUCTS, mid, kill, snaps)
    fresh = rebuild_bot(ETH5, PRODUCTS, mid, kill)
    assert panels(via_snaps) == panels(fresh)
    assert via_snaps.risk_frame()["kill"]["engaged"]
    # and states saved with the kill are not used once it is gone (seek back before it)
    assert panels(rebuild_bot(ETH5, PRODUCTS, late, [], snaps)) == panels(rebuild_bot(ETH5, PRODUCTS, late, []))


def _seek(ws, target):
    t0 = time.monotonic()
    ws.send_json({"type": "control", "action": "seek", "release_pos": target})
    while True:
        f = ws.receive_json()
        if f["type"] == "status" and f["release_pos"] >= target - 1:
            return time.monotonic() - t0


@pytest.mark.skipif(not (ETH2H / "checkpoints").is_dir(), reason="needs the 2-hour ETH recording and its index")
def test_mid_session_seek_on_the_2_hour_eth_session_takes_at_most_3_s(tmp_path):
    (tmp_path / ETH2H.name).symlink_to(ETH2H)
    client = TestClient(create_app(tmp_path))
    with client.websocket_connect(f"/api/stream?session={ETH2H.name}&speed=1") as ws:
        ws.receive_json()
        ws.send_json({"type": "control", "action": "pause"})
        _seek(ws, 61_460)  # first visit to the middle: re-runs from the start and saves states
        back, forward = _seek(ws, 52_000), _seek(ws, 70_000)
    print(f"\nseek back {back:.2f} s, forward {forward:.2f} s")
    # gstack-timing-ok: the 3 s bound is the owner's seek-latency requirement (2026-12-12), measured 1.6/2.1 s
    assert back <= 3.0 and forward <= 3.0, (back, forward)


def test_a_nearby_seek_over_the_socket_restarts_from_a_saved_state_not_the_start(tmp_path, monkeypatch, small_spacing):
    # Runs in CI (committed fixture), unlike the 2-hour timing test above: a seek must not re-run the bot from
    # the session start once the viewer has been nearby. The re-run's first record is read off replay_events.
    # Value: protects=seeks reuse the viewer's saved bot states over the real socket path;
    # fails_when=ReplaySession stops passing its BotSnapshots to rebuild_bot or best() never matches;
    # why_new=the other tests call rebuild_bot directly and the socket timing test needs a git-ignored session;
    # seam=none; no_claim=wall-clock speed (counts records re-run, not seconds)
    starts = []
    real = server.replay_events

    def spy(path, start=0):
        if start:
            starts.append(start)
        return real(path, start)

    monkeypatch.setattr(server, "replay_events", spy)
    (tmp_path / ETH5.name).symlink_to(ETH5)
    a, b = positions(8)[5], positions(8)[4]
    with TestClient(create_app(tmp_path)).websocket_connect(f"/api/stream?session={ETH5.name}&speed=1") as ws:
        ws.receive_json()
        ws.send_json({"type": "control", "action": "pause"})
        _seek(ws, a)  # first visit: re-runs from the start, saving states on the way
        starts.clear()
        _seek(ws, b)  # nearby, backwards: must start from a state saved below b
    assert starts and 0 < min(starts) <= b
