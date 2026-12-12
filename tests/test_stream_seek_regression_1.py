# Regression: ISSUE-001 — a paused seek left the PnL, quotes, markouts and desk panels at the old position
# Found by /qa on 2026-12-12
# Report: .gstack/qa-reports/run-20261212T173028Z/qa-report-mmlab-terminal-2026-12-12.md
"""After a seek, the bot's panels must describe the bot at the seek target, even while paused.

Before the fix a seek sent only `book` and `risk` (plus `status`): `quotes` was suppressed because the
quiet rebuild had cleared its change flag, and `pnl`, `markouts` and `desk` were never sent, so a paused
screen kept showing the PnL and quotes of the position it seeked away from.
"""
import shutil
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from mmlab.api.server import create_app
from mmlab.engine.bot import Desk, load_fee_table, load_params
from mmlab.feed.events import replay_events

ETH = Path(__file__).resolve().parents[1] / "fixtures" / "sessions" / "eth-usd-5m"
PRODUCT = "ETH-USD"


def offline_desk_before(target):
    desk = Desk({PRODUCT: load_params(PRODUCT)}, load_fee_table(ETH))
    for ev in replay_events(ETH):
        if ev.pos >= target:
            break
        desk.on_event(ev)
    return desk


def frames_after_seek(ws, target):
    ws.send_json({"type": "control", "action": "seek", "release_pos": target})
    seen, out = False, []
    for _ in range(20000):
        f = ws.receive_json()
        if f["type"] == "book" and f["release_pos"] >= target - 1:
            seen = True
        if seen:
            if f["type"] == "status":
                return out
            out.append(f)
    raise AssertionError("no status frame after the seek")


@pytest.fixture
def client(tmp_path):
    shutil.copytree(ETH, tmp_path / "eth-usd-5m")
    return TestClient(create_app(tmp_path))


def test_paused_seek_sends_every_bot_panel_at_the_target(client):
    events = list(replay_events(ETH))
    late, early = events[3 * len(events) // 4].pos, events[len(events) // 4].pos
    with client.websocket_connect("/api/stream?session=eth-usd-5m&speed=1") as ws:
        ws.receive_json()
        ws.send_json({"type": "control", "action": "pause"})
        for target in (late, early):  # forward, then backward
            got = {f["type"]: f for f in frames_after_seek(ws, target)}
            assert {"book", "pnl", "markouts", "desk", "risk"} <= set(got), sorted(got)
            desk = offline_desk_before(target)
            st = desk.products[PRODUCT]
            for model, ledger in st.ledgers.items():
                assert got["pnl"]["models"][model]["fills"] == ledger.fills, (target, model)
            assert got["pnl"]["release_pos"] >= target - 1
            if any(st.engine.open_orders(s) for s in ("buy", "sell")):
                assert "quotes" in got and got["quotes"]["release_pos"] >= target - 1
