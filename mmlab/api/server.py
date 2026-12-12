"""FastAPI app: session list + replay WebSocket speaking stream format v1.

Replay pacing follows recorded local receive time (``recv_ns``), so a 1x replay feels like
the live feed did, gaps included. Seeking restores the nearest checkpoint (checkpoints.py) and
replays at most two minutes of recording. A session without an index gets one built in the
background on first open; until it is ready a seek fast-forwards from the start.
"""
from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware

from mmlab.feed.events import replay_events
from mmlab.feed.session import SessionFormatError, read_meta

from . import checkpoints
from .stream import BOOK_DEPTH, CONFLATION_MS, STREAM_MINOR, STREAM_VERSION, BotFrames, FrameBuilder, error_frame

SPEED_MIN, SPEED_MAX = 0.25, 64.0
STATUS_EVERY_S = 1.0
BATCH = 256  # events read per blocking step
MAX_PAUSE_NS = 5_000_000_000  # recorded pauses longer than this (host sleep, outage) replay as instant


def session_summary(path: Path) -> dict:
    m = read_meta(path)
    started, ended = m.get("started_ns"), m.get("ended_ns")
    return {
        "id": path.name,
        "products": m.get("products", []),
        "status": m.get("status"),
        "started_us": started // 1000 if started else None,
        "ended_us": ended // 1000 if ended else None,
        "duration_s": round((ended - started) / 1e9, 3) if started and ended else None,
        "records": m.get("records"),
        "gaps": m.get("gaps"),
    }


def list_sessions(root: Path) -> list[dict]:
    out = []
    if root.is_dir():
        for p in root.iterdir():
            if p.is_dir() and (p / "meta.json").exists():
                try:
                    s = session_summary(p)
                except SessionFormatError:
                    continue
                if s["status"] != "recording":  # still being written
                    out.append(s)
    return sorted(out, key=lambda s: s["started_us"] or 0, reverse=True)


def clamp_speed(x: float) -> float:
    return max(SPEED_MIN, min(SPEED_MAX, float(x)))


_INDEXING: set[Path] = set()


async def ensure_index(path: Path) -> None:
    """Build the checkpoint index in a worker thread if it is missing or stale (one build per session)."""
    if path in _INDEXING or checkpoints.load_index(path) is not None:
        return
    _INDEXING.add(path)
    try:
        await asyncio.to_thread(checkpoints.build, path)
    finally:
        _INDEXING.discard(path)


def create_app(sessions_dir: str | Path = "sessions") -> FastAPI:
    root = Path(sessions_dir).resolve()
    app = FastAPI(title="mmlab", version=str(STREAM_VERSION))
    app.add_middleware(
        CORSMiddleware,
        allow_origin_regex=r"http://(localhost|127\.0\.0\.1)(:\d+)?",
        allow_methods=["GET"],
        allow_headers=["*"],
    )

    @app.get("/api/sessions")
    def sessions() -> list[dict]:
        return list_sessions(root)

    @app.websocket("/api/stream")
    async def stream(ws: WebSocket, session: str | None = None, speed: float = 1.0, mode: str = "replay",
                     bot: int = 1):
        await ws.accept()
        if mode == "live":
            await ws.send_json(error_frame("MM-API-002", "live mode is not available yet",
                                           "use ?session=<id> to replay a recording"))
            await ws.close()
            return
        known = {s["id"]: s for s in list_sessions(root)}
        if session not in known:
            await ws.send_json(error_frame("MM-API-001", f"unknown session {session!r}",
                                           "pick an id from GET /api/sessions"))
            await ws.close()
            return
        asyncio.create_task(ensure_index(root / session))
        try:
            await ReplaySession(ws, root / session, known[session], clamp_speed(speed), bot=bool(bot)).run()
        except WebSocketDisconnect:
            pass

    return app


def make_bot(path: Path, products: list[str]) -> BotFrames | None:
    """The paper bot for a session, or None if a product has no [section] in config/bot.toml."""
    from mmlab.engine.bot import BotConfigError, Desk, load_fee_table, load_params

    try:
        return BotFrames(Desk({p: load_params(p) for p in products}, load_fee_table(path)))
    except BotConfigError:
        return None


def rebuild_bot(path: Path, products: list[str], target: int, controls: list) -> BotFrames | None:
    """Bot state just before release position ``target``: the bot is deterministic, so it is re-run
    from the session start with the same controls (≈ 6,000 events/s, no frames built)."""
    bf = make_bot(path, products)
    if bf is None:
        return None
    pending = sorted(controls, key=lambda c: c[0])
    for ev in replay_events(path):
        if ev.pos >= target:
            break
        while pending and pending[0][0] <= ev.pos:
            bf.desk.control(pending.pop(0)[1])
        bf.apply(ev, [], quiet=True)
    for _, action in pending:
        bf.desk.control(action)
    return bf


class ReplaySession:
    def __init__(self, ws: WebSocket, path: Path, summary: dict, speed: float, bot: bool = True):
        self.ws, self.path, self.summary, self.speed = ws, path, summary, speed
        self.bot_on = bot
        self.bf: BotFrames | None = make_bot(path, summary["products"]) if bot else None
        self.bot_controls: list = []  # (release_pos, action), replayed on seek
        self.total = max(1, summary.get("records") or 1)
        self.playing = True
        self.controls: asyncio.Queue = asyncio.Queue()

    def _status(self, fb: FrameBuilder) -> dict:
        ended = fb.feed == "ended"
        progress = 1.0 if ended else round(min(1.0, (fb.last_pos + 1) / self.total), 6)
        return fb.status_frame(playing=self.playing and not ended, speed=self.speed, progress=progress)

    async def _read_controls(self) -> None:
        while True:
            text = await self.ws.receive_text()
            try:
                msg = json.loads(text)
            except json.JSONDecodeError:
                await self.ws.send_json(error_frame("MM-API-003", "control frame is not JSON", "send {\"type\":\"control\",...}"))
                continue
            await self.controls.put(msg)

    @staticmethod
    def _fast_forward(path: Path, target: int):
        """Builder state just before release position ``target``, plus the open event iterator."""
        return checkpoints.restore(path, target)

    async def run(self) -> None:
        await self.ws.send_json({
            "v": STREAM_VERSION, "type": "hello", "mode": "replay", "session": self.summary,
            "products": self.summary["products"], "speed": self.speed, "book_depth": BOOK_DEPTH,
            "conflation_ms": CONFLATION_MS, "minor": STREAM_MINOR,
            "bot": self.bf.hello() if self.bf is not None else None,
        })
        reader = asyncio.create_task(self._read_controls())
        try:
            await self._play()
        finally:
            reader.cancel()

    async def _play(self) -> None:
        fb, it, pending = FrameBuilder(), replay_events(self.path), None
        anchor_wall = anchor_recv = None
        prev_recv = 0
        last_status = 0.0
        await self.ws.send_json(self._status(fb))
        while True:
            # control frames
            while not self.controls.empty():
                msg = self.controls.get_nowait()
                if msg.get("type") != "control":
                    continue
                action = msg.get("action")
                if action == "play":
                    self.playing, anchor_wall = True, None
                elif action == "pause":
                    self.playing = False
                elif action == "speed":
                    self.speed, anchor_wall = clamp_speed(msg.get("value", 1)), None
                elif action == "seek":
                    target = int(msg.get("release_pos", 0))
                    fb, it, pending = await asyncio.to_thread(self._fast_forward, self.path, target)
                    if self.bf is not None:
                        # controls after the seek target no longer happened
                        self.bot_controls = [c for c in self.bot_controls if c[0] <= target]
                        self.bf = await asyncio.to_thread(rebuild_bot, self.path, self.summary["products"],
                                                          target, self.bot_controls)
                    for product in fb.books:
                        await self.ws.send_json(fb.book_frame(product))
                    if self.bf is not None:
                        for f in self.bf.after_control():
                            await self.ws.send_json(f)
                    anchor_wall = None
                elif action in ("kill", "resume"):
                    if self.bf is None:
                        await self.ws.send_json(error_frame("MM-API-003", f"{action}: this stream has no bot",
                                                            "open the stream with bot=1 on a product in config/bot.toml"))
                        continue
                    if action == "resume" and msg.get("confirm") is not True:
                        await self.ws.send_json(error_frame("MM-API-003", "resume needs confirmation",
                                                            'send {"type":"control","action":"resume","confirm":true}'))
                        continue
                    ctl = {"action": action}
                    self.bot_controls.append((fb.last_pos + 1, ctl))
                    self.bf.desk.control(ctl)
                    for f in self.bf.after_control():
                        await self.ws.send_json(f)
                elif action in ("order", "cancel", "cancel_all", "params"):
                    await self.ws.send_json(error_frame("MM-API-005", f"{action} is reserved for the paper-ticket milestone",
                                                        "see stream format v1.1 in the v2 plan"))
                    continue
                else:
                    await self.ws.send_json(error_frame("MM-API-003", f"unknown control action {action!r}",
                                                        "use play, pause, speed, seek, kill or resume"))
                    continue
                await self.ws.send_json(self._status(fb))

            if not self.playing:
                await asyncio.sleep(0.05)
                continue

            batch = [pending] if pending is not None else []
            pending = None
            batch += await asyncio.to_thread(lambda: [e for _, e in zip(range(BATCH), it)])
            if not batch:
                for f in fb.flush():
                    await self.ws.send_json(f)
                if self.bf is not None and fb.feed != "ended":
                    for f in self.bf.flush():
                        await self.ws.send_json(f)
                fb.feed = "ended"
                await self.ws.send_json(self._status(fb))
                # stay open for seek/play controls after the end
                while self.controls.empty():
                    await asyncio.sleep(0.1)
                it = iter(())
                continue

            for i, ev in enumerate(batch):
                if anchor_wall is None or ev.recv_ns - prev_recv > MAX_PAUSE_NS:
                    anchor_wall, anchor_recv = time.monotonic(), ev.recv_ns
                prev_recv = ev.recv_ns
                due = anchor_wall + (ev.recv_ns - anchor_recv) / 1e9 / self.speed
                delay = due - time.monotonic()
                if delay > 0:
                    await asyncio.sleep(delay)
                frames = fb.apply(ev)
                for f in frames:
                    await self.ws.send_json(f)
                if self.bf is not None:
                    for f in self.bf.apply(ev, frames):
                        await self.ws.send_json(f)
                now = time.monotonic()
                if now - last_status >= STATUS_EVERY_S:
                    await self.ws.send_json(self._status(fb))
                    last_status = now
                if not self.controls.empty():
                    rest = batch[i + 1:]
                    if rest:  # handle the control first; keep unsent events in order
                        it = _chain(rest, it)
                    break


def _chain(first: list, rest):
    yield from first
    yield from rest
