"""LIVE mode: the paper bot on the live Coinbase public feed, through the same engine and frames as
replay (plan "Deterministic event clock (live = replay)").

One hub per product set. It runs the recorder (so every live session is also a recording, with
reconnects, sequence-gap resnapshots and backpressure handled in one place) and feeds each record,
in write order, through ``events_from_record`` → ``FrameBuilder`` + ``BotFrames``, exactly as a
replay of that recording would. Every connected client receives the same frames.

Paper only: nothing here (or anywhere in mmlab) can send an order. The only frames sent to
Coinbase are the public channel subscriptions.

Controls (kill / resume) are written into the recording as ``control`` markers and applied when the
marker comes back through the ordered stream, so replaying the recording reproduces them.
The hub starts on the first client and stops ``idle_s`` after the last one leaves; the recording
is then finalized and appears in ``GET /api/sessions``.
"""
from __future__ import annotations

import asyncio
import time
from pathlib import Path

from mmlab.feed.events import BookUpdate, Trades, events_from_record
from mmlab.feed.recorder import default_connect, record

from .stream import BOOK_DEPTH, CONFLATION_MS, STREAM_MINOR, STREAM_VERSION, BotFrames, FrameBuilder, error_frame

LIVE_MAX_S = 7 * 24 * 3600   # a live session is one recording; it is finalized when the hub stops
STALE_S = 2.0                # plan state spec: "Stale (no update > 2 s)"
CLIENT_QUEUE_MAX = 20_000    # a client this far behind is dropped rather than slowing the hub


class LiveHub:
    def __init__(self, products: list[str], sessions_dir: Path, make_bot, connect=default_connect,
                 idle_s: float = 60.0, clock_ns=time.time_ns):
        self.products = list(products)
        self.sessions_dir = Path(sessions_dir)
        self.connect = connect
        self.idle_s = idle_s
        self.clock_ns = clock_ns
        self.fb = FrameBuilder(feed="connecting", source="live")
        self.bf: BotFrames | None = make_bot(self.products)
        self.clients: set[asyncio.Queue] = set()
        self.stop = asyncio.Event()
        self.hooks: dict = {}
        self.records: asyncio.Queue = asyncio.Queue()
        self.session_id = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(clock_ns() / 1e9)) + "-live-" + "-".join(self.products).lower()
        self.last_recv_ns: int | None = None
        self.latency_ms: float | None = None
        self.result = None
        self.failed: str | None = None
        self._tasks: list[asyncio.Task] = []
        self._idle_since: float | None = None

    # ---- lifecycle ----------------------------------------------------------------------
    def start(self) -> None:
        self._tasks = [asyncio.create_task(self._record()), asyncio.create_task(self._consume()),
                       asyncio.create_task(self._watch())]

    @property
    def running(self) -> bool:
        return bool(self._tasks) and not self.stop.is_set()

    async def _record(self) -> None:
        try:
            self.result = await record(self.products, self.sessions_dir, LIVE_MAX_S, session_id=self.session_id,
                                       connect=self.connect, stop=self.stop, on_record=self.records.put_nowait,
                                       hooks=self.hooks, clock_ns=self.clock_ns)
        finally:
            self.stop.set()
            self.records.put_nowait(None)

    async def _consume(self) -> None:
        try:
            await self._consume_records()
        except Exception as e:  # never leave a hub that records but no longer streams
            self.failed = f"{type(e).__name__}: {e}"
            self.stop.set()
            self.fb.feed = "ended"
            self._broadcast([error_frame("MM-API-007", f"live engine stopped: {self.failed}",
                                         "reconnect to start a new live session; the recording so far is kept"),
                             self.status_frame()])

    async def _consume_records(self) -> None:
        while True:
            rec = await self.records.get()
            if rec is None:
                final = self.fb.flush() + (self.bf.flush() if self.bf is not None else [])
                self.fb.feed = "ended"
                self._broadcast(final + [self.status_frame()])
                return
            self.last_recv_ns = rec["recv_ns"]
            out: list[dict] = []
            for ev in events_from_record(rec):
                if isinstance(ev, (BookUpdate, Trades)) and ev.ts_exch_ns is not None:
                    self.latency_ms = round((ev.recv_ns - ev.ts_exch_ns) / 1e6, 3)
                before = self.fb.feed
                frames = self.fb.apply(ev)
                out += frames
                if self.bf is not None:
                    out += self.bf.apply(ev, frames)
                if self.fb.feed != before and not any(f["type"] == "status" for f in frames):
                    out.append(self.status_frame())
            if out:
                self._broadcast(out)

    async def _watch(self) -> None:
        """Once a second: status (latency, stale) and the idle shutdown."""
        while not self.stop.is_set():
            await asyncio.sleep(1.0)
            if self.fb.feed in ("live", "stale") and self.last_recv_ns is not None:
                quiet = (self.clock_ns() - self.last_recv_ns) / 1e9
                self.fb.feed = "stale" if quiet > STALE_S else "live"
            self._broadcast([self.status_frame()])
            if self.clients:
                self._idle_since = None
            elif self._idle_since is None:
                self._idle_since = time.monotonic()
            elif time.monotonic() - self._idle_since >= self.idle_s:
                self.stop.set()

    async def close(self) -> None:
        self.stop.set()
        await asyncio.gather(*self._tasks, return_exceptions=True)

    # ---- clients ------------------------------------------------------------------------
    def status_frame(self) -> dict:
        return self.fb.status_frame(playing=True, speed=1.0, progress=None, latency_ms=self.latency_ms)

    def hello(self) -> dict:
        return {
            "v": STREAM_VERSION, "type": "hello", "mode": "live", "minor": STREAM_MINOR,
            "session": {"id": self.session_id, "products": self.products, "status": "recording",
                        "started_us": None, "ended_us": None, "duration_s": None, "records": None, "gaps": None},
            "products": self.products, "speed": 1.0, "book_depth": BOOK_DEPTH, "conflation_ms": CONFLATION_MS,
            "bot": self.bf.hello() if self.bf is not None else None,
        }

    def join(self) -> asyncio.Queue:
        """Subscribe a client: hello, then the current state, then every frame from now on."""
        q: asyncio.Queue = asyncio.Queue(maxsize=CLIENT_QUEUE_MAX)
        snapshot = [self.hello(), self.status_frame()]
        snapshot += [self.fb.book_frame(p) for p in self.fb.books]
        if self.bf is not None:
            snapshot += self.bf.after_control()
            for p in self.bf.desk.products:
                snapshot += [self.bf.pnl_frame(p), self.bf.markouts_frame(p), self.bf.desk_frame(p)]
        for f in snapshot:
            q.put_nowait(f)
        self.clients.add(q)
        return q

    def leave(self, q: asyncio.Queue) -> None:
        self.clients.discard(q)

    def _broadcast(self, frames: list[dict]) -> None:
        for q in list(self.clients):
            try:
                for f in frames:
                    q.put_nowait(f)
            except asyncio.QueueFull:
                self.clients.discard(q)  # the socket task sees it was dropped and closes with MM-API-006

    async def control(self, action: str) -> None:
        """Write a kill/resume into the recording; it takes effect when it comes back in order."""
        marker = self.hooks.get("marker")
        if marker is None:
            raise RuntimeError("live feed not connected yet")
        await marker({"marker": "control", "action": action})
