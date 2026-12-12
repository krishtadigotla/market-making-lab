"""FastAPI app: session list + replay WebSocket speaking stream format v1.

Replay pacing follows recorded local receive time (``recv_ns``), so a 1x replay feels like
the live feed did, gaps included. Seeking restores the nearest checkpoint (checkpoints.py) and
replays at most two minutes of recording. A session without an index gets one built in the
background on first open; until it is ready a seek fast-forwards from the start. With the paper
bot, a seek also re-runs the bot from the viewer's nearest saved bot state (``BotSnapshots``, at
most 4 per viewer) or from the session start.
"""
from __future__ import annotations

import asyncio
from collections import deque
import copyreg
import importlib
import io
import json
import pickle
import re
import time
import types
from pathlib import Path

import zstandard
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
UI_SNAPSHOT_S = 0.1  # replay sends each snapshot frame at most 10 times a second per product (wall time)


class Coalescer:
    """Replay-to-UI rate limit, in wall time. Snapshot frames (each replaces the last of its kind)
    go out at most once per ``interval_s`` per product; the newest waits and older ones are dropped.
    ``book`` and ``quotes`` share one slot so the bot's quotes never run ahead of the book drawn
    under them. Discrete frames (trades, fill, markout, alert, gap, status, error) are never held,
    and an invalid book (a gap) or a final pnl goes out at once. Everything held is sent before a
    pause, at the end, and once its interval is up, even if nothing else arrives."""

    SNAPSHOT = {"book": "bq", "quotes": "bq", "pnl": "pnl", "risk": "risk", "desk": "desk", "markouts": "markouts"}

    def __init__(self, send, interval_s: float = UI_SNAPSHOT_S, clock=time.monotonic):
        self._send, self.interval, self.clock = send, interval_s, clock
        self.last: dict[tuple, float] = {}
        self.held: dict[tuple, dict[str, dict]] = {}

    def _slot(self, f: dict):
        group = self.SNAPSHOT.get(f["type"])
        if group is None or (f["type"] == "book" and not f["valid"]) or f.get("final"):
            return None
        return (group, f.get("product"))

    async def send(self, f: dict) -> None:
        slot = self._slot(f)
        if slot is None:
            group = self.SNAPSHOT.get(f["type"])
            if group is not None:  # an immediate snapshot supersedes a held one of its kind
                self.held.get((group, f.get("product")), {}).pop(f["type"], None)
            await self._send(f)
            return
        self.held.setdefault(slot, {})[f["type"]] = f
        if self.clock() - self.last.get(slot, float("-inf")) >= self.interval:
            await self._release(slot)

    async def _release(self, slot) -> None:
        frames = self.held.pop(slot, {})
        self.last[slot] = self.clock()
        for t in ("book", "quotes", slot[0]):
            if t in frames:
                await self._send(frames.pop(t))

    def next_due(self) -> float | None:
        due = [self.last.get(s, float("-inf")) + self.interval for s, fr in self.held.items() if fr]
        return min(due) if due else None

    async def flush_due(self) -> None:
        now = self.clock()
        for s in [s for s, fr in self.held.items() if fr and now - self.last.get(s, float("-inf")) >= self.interval]:
            await self._release(s)

    async def flush_all(self) -> None:
        for s in [s for s, fr in self.held.items() if fr]:
            await self._release(s)

    def drop_all(self) -> None:
        self.held.clear()

    async def send_now(self, frames: list[dict]) -> None:
        """Frames caused by a control: everything older that was held goes first, then these,
        so a held pre-control snapshot can never arrive after a post-control one."""
        await self.flush_all()
        for f in frames:
            await self._send(f)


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
_BACKGROUND: set[asyncio.Task] = set()


def _number(x, kind):
    """``kind(x)`` for a client-supplied number, or None if it is not one (bools rejected)."""
    if isinstance(x, bool):
        return None
    try:
        v = kind(x)
    except (TypeError, ValueError, OverflowError):
        return None
    return v if v == v and v not in (float("inf"), float("-inf")) else None


LOCAL_ORIGIN = re.compile(r"https?://(localhost|127\.0\.0\.1|\[::1\])(:\d+)?")


async def ensure_index(path: Path) -> None:
    """Build the checkpoint index in a worker thread if it is missing or stale (one build per session)."""
    if path in _INDEXING or checkpoints.load_index(path) is not None:
        return
    _INDEXING.add(path)
    try:
        await asyncio.to_thread(checkpoints.build, path)
    finally:
        _INDEXING.discard(path)


DEFAULT_LIVE_PRODUCT = "ETH-USD"  # headline decision 2026-12-12


def make_live_bot(products: list[str]) -> BotFrames | None:
    from mmlab.engine.bot import BotConfigError, Desk, load_fee_table, load_params

    try:
        return BotFrames(Desk({p: load_params(p) for p in products}, load_fee_table()))
    except BotConfigError:
        return None


def create_app(sessions_dir: str | Path = "sessions", live_connect=None, live_idle_s: float = 60.0,
               allow_live: bool = True) -> FastAPI:
    """``allow_live=False`` is the replay-only public host (eng decision D10): ``mode=live`` is refused."""
    from .live import LiveHub

    root = Path(sessions_dir).resolve()
    hubs: dict[tuple, LiveHub] = {}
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
                     bot: int = 1, product: str | None = None):
        await ws.accept()
        if "live" in ws.query_params.getlist("mode") and mode != "live":
            mode = "live"  # any mode=live wins, so no guard can be bypassed with a repeated parameter
        if mode == "live":
            from mmlab.feed.products import scale_for

            if not allow_live:
                await ws.send_json(error_frame("MM-API-002", "live mode is not available on this host",
                                               "this host is replay-only; open a recording with ?session=<id>"))
                await ws.close()
                return
            origin = ws.headers.get("origin")
            if origin is not None and not LOCAL_ORIGIN.fullmatch(origin):
                # browsers do not apply CORS to WebSockets: refuse other sites driving the shared live bot
                await ws.send_json(error_frame("MM-API-002", f"live mode refuses origin {origin!r}",
                                               "open the Terminal from localhost"))
                await ws.close()
                return
            products = tuple(sorted(set((product or DEFAULT_LIVE_PRODUCT).split(","))))
            try:
                for p in products:
                    scale_for(p)
            except Exception:
                await ws.send_json(error_frame("MM-API-002", f"live mode does not support {product!r}",
                                               "use a product listed in config/products.toml, e.g. ETH-USD"))
                await ws.close()
                return
            hub = hubs.get(products)
            if hub is None or not hub.running:
                kwargs = {"connect": live_connect} if live_connect is not None else {}
                # the shared hub always runs the bot; a bot=0 client just does not see its frames
                hub = LiveHub(list(products), root, make_live_bot, idle_s=live_idle_s, **kwargs)
                hubs[products] = hub
                hub.start()
            try:
                await live_stream(ws, hub, bot=bool(bot))
            except WebSocketDisconnect:
                pass
            return
        known = {s["id"]: s for s in list_sessions(root)}
        if session not in known:
            await ws.send_json(error_frame("MM-API-001", f"unknown session {session!r}",
                                           "pick an id from GET /api/sessions"))
            await ws.close()
            return
        task = asyncio.create_task(ensure_index(root / session))
        _BACKGROUND.add(task)  # the loop keeps only a weak reference to tasks
        task.add_done_callback(_BACKGROUND.discard)
        try:
            await ReplaySession(ws, root / session, known[session], clamp_speed(speed), bot=bool(bot)).run()
        except WebSocketDisconnect:
            pass

    app.state.hubs = hubs
    return app


BOT_FRAME_TYPES = frozenset({"quotes", "fill", "markout", "pnl", "markouts", "desk", "risk", "alert"})


async def live_stream(ws: WebSocket, hub, bot: bool = True) -> None:
    """One client of a live hub: frames out, kill/resume in. ``bot=False`` hides the bot's frames."""
    q = hub.join()
    has_bot = bot and hub.bf is not None

    async def controls():
        while True:
            try:
                text = await ws.receive_text()
            except KeyError:  # a binary frame: Starlette's receive_text has no "text" to return
                text = ""
            msg = parse_control(text)
            if msg is None:
                await ws.send_json(error_frame("MM-API-003", *NOT_A_CONTROL))
                continue
            if msg.get("type") != "control":
                continue
            action = msg.get("action")
            if action in ("kill", "resume"):
                if not has_bot:
                    await ws.send_json(error_frame("MM-API-003", f"{action}: this stream has no bot",
                                                   "open the live stream with bot=1"))
                elif action == "resume" and msg.get("confirm") is not True:
                    await ws.send_json(error_frame("MM-API-003", "resume needs confirmation",
                                                   'send {"type":"control","action":"resume","confirm":true}'))
                else:
                    try:
                        await hub.control(action)
                    except RuntimeError as e:
                        await ws.send_json(error_frame("MM-API-003", str(e), "retry once the feed shows live"))
            elif action in ("play", "pause", "speed", "seek"):
                await ws.send_json(error_frame("MM-API-003", f"{action} is replay-only",
                                               "open a recording with ?session=<id> to scrub"))
            elif action in ("order", "cancel", "cancel_all", "params"):
                await ws.send_json(error_frame("MM-API-005", f"{action} is reserved for the paper-ticket milestone",
                                               "see stream format v1.1 in the v2 plan"))
            else:
                await ws.send_json(error_frame("MM-API-003", f"unknown control action {action!r}", "use kill or resume"))

    reader = asyncio.create_task(controls())
    try:
        while True:
            if reader.done():  # the client left, or its controls can't be read: never stream past a dead KILL
                return
            try:
                f = await asyncio.wait_for(q.get(), timeout=1.0)
            except asyncio.TimeoutError:
                if q not in hub.clients and q.empty():
                    await ws.send_json(error_frame("MM-API-006", "this client fell too far behind the live feed",
                                                   "reconnect; the stream resumes from the current state"))
                    await ws.close()
                    return
                continue
            if not has_bot:
                if f["type"] in BOT_FRAME_TYPES:
                    continue
                if f["type"] == "hello":
                    f = {**f, "bot": None}
            await ws.send_json(f)
            if f["type"] == "status" and f["feed"] == "ended":
                return
    finally:
        reader.cancel()
        hub.leave(q)


def make_bot(path: Path, products: list[str]) -> BotFrames | None:
    """The paper bot for a session, or None if a product has no [section] in config/bot.toml."""
    from mmlab.engine.bot import BotConfigError, Desk, load_fee_table, load_params

    try:
        return BotFrames(Desk({p: load_params(p) for p in products}, load_fee_table(path)))
    except BotConfigError:
        return None


BOT_SNAPSHOTS_MAX = 4  # per viewer, oldest dropped: ≤ ~1.7 MB each as stored (≤ ~9 MB unpacked), ~7 MB a viewer
BOT_SNAPSHOT_EVERY = 8_000  # records between snapshots taken while the bot is re-run (≈ 1.3 s of re-run)


class _Pickler(pickle.Pickler):
    # the bot holds a module reference (the PnL study): store it by name. A dispatch table keeps
    # pickling in C (a persistent_id hook is called for every object and is 4x slower)
    dispatch_table = copyreg.dispatch_table.copy()
    dispatch_table[types.ModuleType] = lambda m: (importlib.import_module, (m.__name__,))


class BotSnapshots:
    """One viewer's saved bot states, so a seek re-runs the bot from the nearest one instead of the
    session start. Each entry is the bot after record ``pos`` with the controls it had applied;
    it is only reused while the viewer's control history still starts with those controls.
    At most ``max_n`` are kept (oldest dropped), stored pickled and zstd-compressed."""

    def __init__(self, max_n: int = BOT_SNAPSHOTS_MAX):
        self.max_n = max_n
        self.items: list[tuple[int, tuple, bytes]] = []  # (pos, applied controls, blob), oldest first

    def put(self, pos: int, applied: list, bf: BotFrames) -> None:
        self.items = [it for it in self.items if it[0] != pos]
        buf = io.BytesIO()
        _Pickler(buf, protocol=5).dump(bf)
        self.items.append((pos, tuple(applied), zstandard.ZstdCompressor(level=1).compress(buf.getvalue())))
        del self.items[:-self.max_n]

    def best(self, target: int, controls: list) -> tuple[int, int, BotFrames] | None:
        """The latest usable state before ``target``: (pos, number of controls applied, bot)."""
        ordered = sorted(controls, key=lambda c: c[0])
        for pos, applied, blob in sorted(self.items, key=lambda it: it[0], reverse=True):
            n = len(applied)
            if pos < target and tuple(ordered[:n]) == applied and all(c[0] > pos for c in ordered[n:]):
                bf = pickle.loads(zstandard.ZstdDecompressor().decompress(blob))
                return pos, n, bf
        return None

    @property
    def nbytes(self) -> int:
        return sum(len(b) for _, _, b in self.items)


def rebuild_bot(path: Path, products: list[str], target: int, controls: list,
                snaps: BotSnapshots | None = None) -> BotFrames | None:
    """Bot state just before release position ``target``. The bot is deterministic, so it is re-run
    with the same controls (≈ 6,000 records/s, no frames built) from the nearest saved state in
    ``snaps`` before the target, or from the session start; on the way it saves a state every
    ``BOT_SNAPSHOT_EVERY`` records into ``snaps``."""
    ordered = sorted(controls, key=lambda c: c[0])
    base = snaps.best(target, ordered) if snaps is not None else None
    if base is None:
        bf, last, n = make_bot(path, products), -1, 0
        if bf is None:
            return None
    else:
        last, n, bf = base
    pending, applied = ordered[n:], ordered[:n]
    for ev in replay_events(path, last + 1):
        if ev.pos >= target:
            break
        if ev.pos != last:  # record ``last`` is complete: a clean point to save
            if snaps is not None and last >= 0 and ev.pos // BOT_SNAPSHOT_EVERY > last // BOT_SNAPSHOT_EVERY:
                snaps.put(last, applied, bf)
            last = ev.pos
        while pending and pending[0][0] <= ev.pos:
            c = pending.pop(0)
            bf.desk.control(c[1])
            applied.append(c)
        bf.apply(ev, [], quiet=True)
    if snaps is not None and last >= 0 and (base is None or last > base[0]):
        snaps.put(last, applied, bf)  # the seek target itself: the next seek usually starts near it
    for _, action in pending:
        bf.desk.control(action)
    return bf


class ReplaySession:
    def __init__(self, ws: WebSocket, path: Path, summary: dict, speed: float, bot: bool = True):
        self.ws, self.path, self.summary, self.speed = ws, path, summary, speed
        self.bot_on = bot
        self.bf: BotFrames | None = make_bot(path, summary["products"]) if bot else None
        self.bot_controls: list = []  # (release_pos, action), replayed on seek
        self.bot_snaps = BotSnapshots()  # saved bot states that make seeks fast (≤ 4 per viewer)
        self.total = max(1, summary.get("records") or 1)
        self.playing = True
        self.controls: asyncio.Queue = asyncio.Queue()
        self._control_arrived = asyncio.Event()
        self.closed = False  # set by the reader when the client goes away
        self.out = Coalescer(ws.send_json)

    def _status(self, fb: FrameBuilder) -> dict:
        ended = fb.feed == "ended"
        progress = 1.0 if ended else round(min(1.0, (fb.last_pos + 1) / self.total), 6)
        return fb.status_frame(playing=self.playing and not ended, speed=self.speed, progress=progress)

    async def _read_controls(self) -> None:
        # However the reader stops (disconnect, a binary frame, a failed reply), a paused or finished player waits on
        # controls and sends nothing, so it would never notice and would hold its slot forever: wake it to end.
        try:
            while True:
                text = await self.ws.receive_text()
                msg = parse_control(text)
                if msg is None:
                    await self.ws.send_json(error_frame("MM-API-003", *NOT_A_CONTROL))
                    continue
                await self.controls.put(msg)
                self._control_arrived.set()
        except WebSocketDisconnect:
            pass
        finally:
            self.closed = True
            self._control_arrived.set()

    async def _wait(self, timeout: float | None) -> bool:
        """Sleep up to ``timeout`` s (None = until a control); True as soon as a control arrives.

        Raises WebSocketDisconnect once the client has gone."""
        if self.closed:
            raise WebSocketDisconnect(1001)
        if not self.controls.empty():
            return True
        self._control_arrived.clear()
        try:
            await asyncio.wait_for(self._control_arrived.wait(), timeout)
        except asyncio.TimeoutError:
            return False
        if self.closed:
            raise WebSocketDisconnect(1001)
        return True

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
        # Events read but not yet played when a control cut a batch short. A flat queue in front of ``it``:
        # wrapping ``it`` in a generator per control nested without bound (RecursionError after ~1000 controls).
        backlog: deque = deque()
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
                    await self.out.flush_all()  # the paused screen shows the state at the pause
                elif action == "speed":
                    value = _number(msg.get("value", 1), float)
                    if value is None:
                        await self.ws.send_json(error_frame("MM-API-003", f"speed: bad value {msg.get('value')!r}",
                                                            'send {"type":"control","action":"speed","value":4}'))
                        continue
                    self.speed, anchor_wall = clamp_speed(value), None
                elif action == "seek":
                    target = _number(msg.get("release_pos", 0), int)
                    if target is None or target < 0:
                        await self.ws.send_json(error_frame("MM-API-003", f"seek: bad release_pos {msg.get('release_pos')!r}",
                                                            "send a release position >= 0 from a frame's release_pos"))
                        continue
                    fb, it, pending = await asyncio.to_thread(self._fast_forward, self.path, target)
                    backlog.clear()
                    self.out.drop_all()
                    if self.bf is not None:
                        # controls after the seek target no longer happened
                        self.bot_controls = [c for c in self.bot_controls if c[0] <= target]
                        self.bf = await asyncio.to_thread(rebuild_bot, self.path, self.summary["products"],
                                                          target, self.bot_controls, self.bot_snaps)
                    for product in fb.books:
                        await self.ws.send_json(fb.book_frame(product))
                    if self.bf is not None:
                        for f in self.bf.after_seek():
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
                    await self.out.send_now(self.bf.after_control())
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
                await self._wait(None)
                continue

            batch = [pending] if pending is not None else []
            pending = None
            if backlog:
                batch += [backlog.popleft() for _ in range(min(BATCH, len(backlog)))]
            else:
                batch += await asyncio.to_thread(lambda: [e for _, e in zip(range(BATCH), it)])
            if not batch:
                for f in fb.flush():
                    await self.out.send(f)
                if self.bf is not None and fb.feed != "ended":
                    for f in self.bf.flush():
                        await self.out.send(f)
                await self.out.flush_all()
                fb.feed = "ended"
                await self.ws.send_json(self._status(fb))
                # stay open for seek/play controls after the end
                await self._wait(None)
                it = iter(())
                continue

            for i, ev in enumerate(batch):
                if anchor_wall is None or ev.recv_ns - prev_recv > MAX_PAUSE_NS:
                    anchor_wall, anchor_recv = time.monotonic(), ev.recv_ns
                prev_recv = ev.recv_ns
                due = anchor_wall + (ev.recv_ns - anchor_recv) / 1e9 / self.speed
                interrupted = False
                while (now := time.monotonic()) < due:
                    held = self.out.next_due()
                    if await self._wait(due - now if held is None else max(0.0, min(due, held) - now)):
                        interrupted = True
                        break
                    await self.out.flush_due()
                if interrupted:  # a control arrived during a quiet stretch: handle it now, replay ev after
                    backlog.extendleft(reversed(batch[i:]))
                    break
                frames = fb.apply(ev)
                for f in frames:
                    await self.out.send(f)
                if self.bf is not None:
                    for f in self.bf.apply(ev, frames):
                        await self.out.send(f)
                await self.out.flush_due()
                now = time.monotonic()
                if now - last_status >= STATUS_EVERY_S:
                    await self.ws.send_json(self._status(fb))
                    last_status = now
                if not self.controls.empty():
                    rest = batch[i + 1:]
                    if rest:  # handle the control first; keep unsent events in order
                        backlog.extendleft(reversed(rest))
                    break


def parse_control(text: str) -> dict | None:
    """A control frame as a dict, or None when it is not a JSON object ([] or 1 would crash ``msg.get``)."""
    try:
        msg = json.loads(text)
    except (ValueError, RecursionError):  # JSONDecodeError, huge int literals, and very deep nesting
        return None
    return msg if isinstance(msg, dict) else None


NOT_A_CONTROL = ("control frame is not a JSON object", 'send {"type":"control","action":...}')
