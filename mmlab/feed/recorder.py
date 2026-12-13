"""Coinbase public-feed recorder.

A socket reader (asyncio) hands records to a disk-writer thread through a bounded queue.
When the queue is full the reader waits, so records are never dropped. Each wait is
counted in meta as ``backpressure_waits``.

Integrity rules:
- ``sequence_num`` must rise by exactly 1 per message on a connection. A gap writes a
  ``gap`` marker and reconnects, which yields a fresh level2 snapshot (a resnapshot).
- An idle socket (no message for ``idle_timeout_s``; heartbeats arrive every second)
  or a dropped connection writes ``disconnect`` and reconnects with backoff 1, 2, 4 … 30 s.
  After ``max_retries`` consecutive failures the session is finalized ``failed``.
- A stop request (SIGINT/SIGTERM in the CLI) finalizes the session ``interrupted``.
"""
from __future__ import annotations

import asyncio
import json
import queue
import threading
import time
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from .coinbase import WS_URL, envelope, subscribe_messages
from .session import SessionWriter

FEES_PATH = Path(__file__).resolve().parents[2] / "config" / "fees.toml"
MAX_GAPS_IN_META = 200


@dataclass
class RecordResult:
    path: Path
    status: str  # complete | interrupted | failed
    meta: dict


def default_connect(url: str):
    import websockets

    # The first level2 snapshot is several MB, so there is no frame-size cap.
    return websockets.connect(url, max_size=None, ping_interval=20, ping_timeout=20)


def load_fee_table(path: Path = FEES_PATH) -> dict:
    with open(path, "rb") as fh:
        return tomllib.load(fh)


def backoff_s(attempt: int, cap: float = 30.0) -> float:
    """Reconnect delay for the n-th consecutive failure (1-based): 1, 2, 4, … capped at 30 s."""
    return float(min(cap, 2 ** max(0, attempt - 1)))


class _DiskWriter(threading.Thread):
    def __init__(self, writer: SessionWriter, maxsize: int, flush_every_s: float):
        super().__init__(daemon=True, name="mmlab-disk-writer")
        self.writer = writer
        self.q: queue.Queue = queue.Queue(maxsize=maxsize)
        self.flush_every_s = flush_every_s
        self.error: BaseException | None = None

    def run(self) -> None:
        last_flush = time.monotonic()
        try:
            while True:
                try:
                    rec = self.q.get(timeout=0.5)
                except queue.Empty:
                    rec = ...
                if rec is None:
                    return
                if rec is not ...:
                    self.writer.write(rec)
                if time.monotonic() - last_flush >= self.flush_every_s:
                    self.writer.flush()
                    last_flush = time.monotonic()
        except BaseException as e:  # surfaced to the reader; never swallowed
            self.error = e


async def record(
    products: list[str],
    out_dir: str | Path,
    duration_s: float,
    *,
    session_id: str | None = None,
    connect: Callable = default_connect,
    url: str = WS_URL,
    clock_ns: Callable[[], int] = time.time_ns,
    sleep: Callable = asyncio.sleep,
    stop: asyncio.Event | None = None,
    max_retries: int = 8,
    idle_timeout_s: float = 10.0,
    queue_max: int = 10_000,
    flush_every_s: float = 5.0,
    fee_table: dict | None = None,
    on_record: Callable[[dict], None] | None = None,
    hooks: dict | None = None,
) -> RecordResult:
    """Record the public feed to ``out_dir/<session_id>``.

    ``on_record`` (live mode) receives every record, with its ``pos``, in write order, after it is
    queued for disk. ``hooks`` is filled with ``hooks["marker"]``: an async function that writes a
    marker record (e.g. ``{"marker": "control", "action": "kill"}``) into the same ordered stream,
    so a replay of the session reproduces it at the same release position."""
    stop = stop or asyncio.Event()
    started_ns = clock_ns()
    sid = session_id or time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(started_ns / 1e9)) + "-" + "-".join(products).lower()
    path = Path(out_dir) / sid
    writer = SessionWriter(
        path,
        {
            "venue": "coinbase",
            "feed": url,
            "products": list(products),
            "channels": ["heartbeats", "level2", "market_trades"],
            "started_ns": started_ns,
            "requested_duration_s": duration_s,
            "fee_table": fee_table if fee_table is not None else load_fee_table(),
            "clock": "recv_ns = local time.time_ns(); feed latency assumes an NTP-synced clock",
        },
    )
    disk = _DiskWriter(writer, queue_max, flush_every_s)
    disk.start()

    counts: dict[str, int] = {}
    gaps: list[dict] = []
    stats = {"connections": 0, "gaps": 0, "disconnects": 0, "backpressure_waits": 0}

    next_pos = 0

    async def put(rec: dict) -> None:
        nonlocal next_pos
        if disk.error:
            raise disk.error
        try:
            disk.q.put_nowait(rec)
        except queue.Full:
            stats["backpressure_waits"] += 1
            await asyncio.to_thread(disk.q.put, rec)
        pos = next_pos  # the single disk writer assigns positions in queue order
        next_pos += 1
        if on_record is not None:
            on_record({"pos": pos, **rec})

    if hooks is not None:
        async def marker(fields: dict) -> None:
            await put({"conn": max(conn, 0), "recv_ns": clock_ns(), **fields})
        hooks["marker"] = marker

    def note_gap(entry: dict) -> None:
        stats["gaps"] += 1
        if len(gaps) < MAX_GAPS_IN_META:
            gaps.append(entry)

    # The deadline is wall-clock time (the injected clock_ns), not time.monotonic(): on macOS
    # monotonic time stops while the machine sleeps, which once stretched a 2 h recording
    # by the length of a sleep.
    def now_s() -> float:
        return clock_ns() / 1e9

    deadline = now_s() + duration_s
    conn = -1
    failures = 0
    status = "complete"

    async def recv_or_stop(ws, timeout: float):
        """Next raw frame, or None when stopped. Raises TimeoutError on idle."""
        recv_task = asyncio.ensure_future(ws.recv())
        stop_task = asyncio.ensure_future(stop.wait())
        done, _ = await asyncio.wait({recv_task, stop_task}, timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
        for t in (recv_task, stop_task):
            if t not in done:
                t.cancel()
        if recv_task in done:
            return recv_task.result()
        if stop_task in done:
            return None
        raise TimeoutError

    try:
        while not stop.is_set() and now_s() < deadline:
            conn += 1
            reason = None
            try:
                async with connect(url) as ws:
                    stats["connections"] += 1
                    await put({"conn": conn, "recv_ns": clock_ns(), "marker": "connect"})
                    for frame in subscribe_messages(products):
                        await ws.send(frame)  # outbound frames are never recorded
                    last_seq = None
                    while True:
                        remaining = deadline - now_s()
                        if remaining <= 0 or stop.is_set():
                            break
                        waited_from = now_s()
                        try:
                            raw = await recv_or_stop(ws, min(remaining, idle_timeout_s))
                        except TimeoutError:
                            if deadline - now_s() <= 0:
                                break
                            waited = now_s() - waited_from
                            # far more wall time than the timeout: the host slept or froze
                            reason = (f"host sleep or stall: {waited:.0f}s wall time without data"
                                      if waited > 3 * idle_timeout_s else f"idle {idle_timeout_s:g}s")
                            break
                        if raw is None:
                            break
                        recv_ns = clock_ns()
                        if isinstance(raw, bytes):
                            raw = raw.decode()
                        env = envelope(json.loads(raw))
                        await put({"conn": conn, "recv_ns": recv_ns, "raw": raw})
                        counts[env.channel] = counts.get(env.channel, 0) + 1
                        failures = 0
                        if env.sequence_num is not None:
                            if last_seq is not None and env.sequence_num != last_seq + 1:
                                gap = {"conn": conn, "recv_ns": recv_ns, "expected": last_seq + 1, "got": env.sequence_num}
                                await put({**gap, "marker": "gap"})
                                note_gap({**gap, "kind": "sequence"})
                                reason = "sequence gap → resnapshot"
                                break
                            last_seq = env.sequence_num
            except (OSError, asyncio.TimeoutError) as e:
                reason = f"{type(e).__name__}: {e}"
            except Exception as e:  # websockets.ConnectionClosed and handshake errors
                if type(e).__module__.startswith("websockets"):
                    reason = f"{type(e).__name__}: {e}"
                else:
                    raise
            if reason is None:
                continue  # clean exit: deadline reached or stop requested
            stats["disconnects"] += 1
            now = clock_ns()
            await put({"conn": conn, "recv_ns": now, "marker": "disconnect", "reason": reason})
            if not reason.startswith("sequence gap"):
                note_gap({"conn": conn, "recv_ns": now, "kind": "disconnect", "reason": reason})
            failures += 1
            if failures > max_retries:
                status = "failed"
                break
            if not stop.is_set() and now_s() < deadline:
                await sleep(backoff_s(failures))
        if stop.is_set() and status != "failed":
            status = "interrupted"
    except BaseException:
        status = "failed"
        raise
    finally:
        disk.q.put(None)
        disk.join()
        meta = writer.finalize(
            status,
            ended_ns=clock_ns(),
            counts=counts,
            gap_log=gaps,
            **stats,
        )
        if disk.error is not None and status != "failed":
            raise disk.error
    return RecordResult(path=path, status=status, meta=meta)
