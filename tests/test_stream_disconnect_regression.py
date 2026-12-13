"""Regression: a replay viewer who closes the tab while paused, or after the end, must end its session.

Found by the /gstack-ship pre-landing review (Red Team + adversarial, 2026-12-12). Before the fix only the
control reader saw the disconnect; the player waited forever for a control, so on the replay-only demo host
every such visit held one of the 10 replay slots until a restart.
Value: protects=a replay session ends when its client disconnects while paused or after the end;
fails_when=the player keeps waiting for controls after the reader has died; why_new=no test disconnects
a paused or finished replay; seam=none; no_claim=uvicorn's own socket teardown (stub socket, real session code)
"""
import asyncio
import json
from pathlib import Path

import pytest
from starlette.websockets import WebSocketDisconnect

from mmlab.api.server import ReplaySession, session_summary

FIX = Path(__file__).resolve().parents[1] / "fixtures" / "sessions" / "btc-usd-2m"


class GoneAfter:
    """A socket that delivers ``msgs`` and then reports the client gone."""

    def __init__(self, msgs: list[dict], delay: float = 0.05):
        self.msgs, self.delay, self.sent = [json.dumps(m) for m in msgs], delay, []

    async def send_json(self, f):
        self.sent.append(f)

    async def receive_text(self):
        await asyncio.sleep(self.delay)
        if self.msgs:
            return self.msgs.pop(0)
        raise WebSocketDisconnect(1001)


async def _ends(aw, timeout=10):
    """The session ends: it returns, or raises the disconnect the /api/stream endpoint catches (a hang times out)."""
    try:
        await asyncio.wait_for(aw, timeout)
    except WebSocketDisconnect:
        pass


def _run(ws, speed=1.0, bot=False):
    asyncio.run(_ends(ReplaySession(ws, FIX, session_summary(FIX), speed, bot=bot).run()))


@pytest.mark.parametrize("bot", [False, True])
def test_paused_replay_ends_when_the_viewer_disconnects(bot):
    _run(GoneAfter([{"type": "control", "action": "pause"}]), bot=bot)


class LeavesOnSignal(GoneAfter):
    """Connected until ``leave`` is set, then gone."""

    def __init__(self):
        super().__init__([])
        self.leave = asyncio.Event()

    async def receive_text(self):
        await self.leave.wait()
        raise WebSocketDisconnect(1001)


def test_finished_replay_ends_when_the_viewer_disconnects():
    async def go():
        ws = LeavesOnSignal()
        task = asyncio.create_task(ReplaySession(ws, FIX, session_summary(FIX), 64.0, bot=False).run())
        while not any(f.get("type") == "status" and f.get("feed") == "ended" for f in ws.sent):
            assert not task.done()
            await asyncio.sleep(0.05)
        ws.leave.set()
        await _ends(task)
    asyncio.run(go())


class BinaryFrameThenGone(GoneAfter):
    """After the controls, one binary frame: Starlette's receive_text raises KeyError('text') on it."""

    async def receive_text(self):
        await asyncio.sleep(self.delay)
        if self.msgs:
            return self.msgs.pop(0)
        raise KeyError("text")


class ErrorReplyFails(GoneAfter):
    """Sends a non-JSON control, then is gone before the MM-API-003 reply can be sent."""

    async def send_json(self, f):
        if f.get("type") == "error":
            raise RuntimeError("socket already closed")
        self.sent.append(f)


def test_a_paused_replay_ends_however_the_control_reader_stops():
    # Found by the /gstack-ship pass-2 review: the first fix only woke the player on WebSocketDisconnect.
    _run(BinaryFrameThenGone([{"type": "control", "action": "pause"}]))
    ws = ErrorReplyFails([{"type": "control", "action": "pause"}])
    ws.msgs.append("not json")
    _run(ws)
