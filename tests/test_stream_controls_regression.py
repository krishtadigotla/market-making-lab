"""Regressions from the /gstack-ship final review (2026-12-12) of the replay/live control paths.

1. Every control that interrupted playback wrapped the event iterator in one more generator; only a seek reset
   it, so ~1000 pause/play/speed controls crashed the replay with RecursionError (and slowed it before that).
2. A control frame that is JSON but not an object ([] or 1) crashed a replay, and silently killed a live
   client's control reader, so its KILL stopped working while the screen looked fine.
Value: protects=a replay survives any number of controls, and every control frame gets an answer, never a dead
reader; fails_when=iterators nest per control, or a non-object control reaches msg.get; why_new=no test sends
more than a few controls or a non-object frame; seam=none; no_claim=real network timing (stub sockets)
"""
import asyncio
import json
from pathlib import Path

from starlette.websockets import WebSocketDisconnect

from mmlab.api.live import LiveHub
from mmlab.api.server import ReplaySession, live_stream, session_summary

FIX = Path(__file__).resolve().parents[1] / "fixtures" / "sessions" / "btc-usd-2m"


class Scripted:
    """Delivers ``msgs`` (raw text) one per receive, then stays until ``leave`` is set."""

    def __init__(self, msgs: list[str]):
        self.msgs, self.sent, self.leave = list(msgs), [], asyncio.Event()

    async def send_json(self, f):
        self.sent.append(f)

    async def receive_text(self):
        if self.msgs:
            await asyncio.sleep(0)
            return self.msgs.pop(0)
        await self.leave.wait()
        raise WebSocketDisconnect(1001)

    async def close(self):
        pass


async def _until(cond, timeout):
    async def poll():
        while not cond():
            await asyncio.sleep(0.01)
    await asyncio.wait_for(poll(), timeout)


def test_a_replay_survives_thousands_of_controls_and_still_reaches_the_end():
    async def go():
        speed = json.dumps({"type": "control", "action": "speed", "value": 64})
        ws = Scripted([speed] * 3000)
        task = asyncio.create_task(ReplaySession(ws, FIX, session_summary(FIX), 1.0, bot=False).run())
        ended = lambda: any(f.get("type") == "status" and f.get("feed") == "ended" for f in ws.sent)
        await _until(lambda: task.done() or (ended() and not ws.msgs), 60)  # every control read, end reached
        assert not task.done(), task.exception()  # still running (it stays open after the end), not crashed
        ws.leave.set()
        try:
            await asyncio.wait_for(task, 10)
        except WebSocketDisconnect:
            pass
    asyncio.run(go())


def test_a_non_object_control_gets_mm_api_003_and_the_replay_keeps_going():
    async def go():
        ws = Scripted(["[]", "1", "null", '"x"'])
        task = asyncio.create_task(ReplaySession(ws, FIX, session_summary(FIX), 64.0, bot=False).run())
        await _until(lambda: task.done() or any(f.get("type") == "status" and f.get("feed") == "ended" for f in ws.sent), 60)
        assert not task.done(), task.exception()
        assert [f["code"] for f in ws.sent if f.get("type") == "error"] == ["MM-API-003"] * 4
        ws.leave.set()
        try:
            await asyncio.wait_for(task, 10)
        except WebSocketDisconnect:
            pass
    asyncio.run(go())


def test_a_non_object_control_does_not_silence_a_live_clients_later_kill(tmp_path):
    async def go():
        hub = LiveHub(["ETH-USD"], tmp_path, lambda products: None)
        ws = Scripted(["1", json.dumps({"type": "control", "action": "kill"})])
        task = asyncio.create_task(live_stream(ws, hub, bot=True))
        await _until(lambda: len([f for f in ws.sent if f.get("type") == "error"]) >= 2, 5)
        errors = [f for f in ws.sent if f.get("type") == "error"]
        assert [e["code"] for e in errors] == ["MM-API-003", "MM-API-003"]  # the kill is still answered
        task.cancel()
    asyncio.run(go())


BINARY = object()  # stands for a binary frame: Starlette's receive_text raises KeyError('text') on one


class WithBinary(Scripted):
    async def receive_text(self):
        if self.msgs and self.msgs[0] is BINARY:
            self.msgs.pop(0)
            await asyncio.sleep(0)
            raise KeyError("text")
        return await super().receive_text()


def test_unreadable_live_controls_are_answered_and_a_later_kill_still_is(tmp_path):
    # Found by the final-head review: deep nesting (RecursionError) and binary frames still killed the live reader.
    async def go():
        hub = LiveHub(["ETH-USD"], tmp_path, lambda products: None)
        ws = WithBinary(["[" * 100_000, BINARY, json.dumps({"type": "control", "action": "kill"})])
        task = asyncio.create_task(live_stream(ws, hub, bot=True))
        await _until(lambda: task.done() or len([f for f in ws.sent if f.get("type") == "error"]) >= 3, 5)
        assert not task.done(), task.exception()
        assert [f["code"] for f in ws.sent if f.get("type") == "error"] == ["MM-API-003"] * 3
        task.cancel()
    asyncio.run(go())


class ReaderDies(Scripted):
    async def receive_text(self):
        raise RuntimeError("reader broke")


def test_a_live_stream_ends_when_its_control_reader_dies(tmp_path):
    # Fail closed: a viewer must never keep watching a live bot whose KILL can no longer reach it.
    async def go():
        hub = LiveHub(["ETH-USD"], tmp_path, lambda products: None)
        await asyncio.wait_for(live_stream(ReaderDies([]), hub, bot=True), 5)
    asyncio.run(go())
