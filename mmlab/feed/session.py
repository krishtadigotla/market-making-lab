"""On-disk session format: one directory per recording.

    <session>/meta.json          schema_version, venue, products, times, status, counts, gaps
    <session>/messages.jsonl.zst one JSON record per line, zstd-compressed

Records are written in arrival order, ``pos`` = 0, 1, 2, ... Two kinds:
    {"pos", "conn", "recv_ns", "raw"}            a market-data message, raw text kept verbatim
    {"pos", "conn", "recv_ns", "marker", ...}    connect / disconnect / gap / resubscribe

Only inbound market data is stored; outbound frames are never written.
"""
from __future__ import annotations

import io
import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterator

import zstandard

SCHEMA_VERSION = 1
MESSAGES = "messages.jsonl.zst"
META = "meta.json"


class SessionFormatError(Exception):
    """MM-SES-001: session directory unreadable, wrong schema, or truncated."""


@dataclass
class SessionWriter:
    path: Path
    meta: dict
    _fh: object = field(init=False, repr=False)
    _zw: object = field(init=False, repr=False)
    _pos: int = field(init=False, default=0)

    def __post_init__(self) -> None:
        self.path = Path(self.path)
        self.path.mkdir(parents=True, exist_ok=False)
        self.meta = {"schema_version": SCHEMA_VERSION, "status": "recording", **self.meta}
        self._write_meta()
        self._fh = open(self.path / MESSAGES, "wb")
        self._zw = zstandard.ZstdCompressor(level=6).stream_writer(self._fh, closefd=False)

    @property
    def records_written(self) -> int:
        return self._pos

    def write(self, record: dict) -> int:
        """Append one record (``pos`` assigned here) and return its position."""
        pos = self._pos
        line = json.dumps({"pos": pos, **record}, separators=(",", ":")) + "\n"
        self._zw.write(line.encode())
        self._pos += 1
        return pos

    def flush(self) -> None:
        self._zw.flush(zstandard.FLUSH_FRAME)
        self._fh.flush()
        os.fsync(self._fh.fileno())

    def finalize(self, status: str, **extra) -> dict:
        """Close the stream and write final metadata. ``status``: complete | interrupted | failed."""
        self._zw.close()
        self._fh.close()
        self.meta.update(status=status, records=self._pos, **extra)
        self._write_meta()
        return self.meta

    def _write_meta(self) -> None:
        tmp = self.path / (META + ".tmp")
        tmp.write_text(json.dumps(self.meta, indent=2, sort_keys=True))
        tmp.replace(self.path / META)


def read_meta(path: str | Path) -> dict:
    p = Path(path) / META
    try:
        meta = json.loads(p.read_text())
    except FileNotFoundError as e:
        raise SessionFormatError(f"MM-SES-001: no {META} in {path}; fix: point at a session directory") from e
    except json.JSONDecodeError as e:
        raise SessionFormatError(f"MM-SES-001: {p} is not valid JSON") from e
    major = meta.get("schema_version")
    if major != SCHEMA_VERSION:
        raise SessionFormatError(
            f"MM-SES-002: session schema_version {major!r} not supported (this build reads {SCHEMA_VERSION})"
        )
    return meta


def iter_records(path: str | Path, start_pos: int = 0) -> Iterator[dict]:
    """Yield records in ``pos`` order from ``start_pos``. Earlier lines are counted but not parsed.
    A truncated stream raises SessionFormatError (MM-SES-003)."""
    meta = read_meta(path)
    with open(Path(path) / MESSAGES, "rb") as fh:
        reader = zstandard.ZstdDecompressor().stream_reader(fh, read_across_frames=True)
        text = io.TextIOWrapper(reader, encoding="utf-8")
        expected = 0
        try:
            for line in text:
                if not line.endswith("\n"):
                    raise SessionFormatError(f"MM-SES-003: truncated record at pos {expected} in {path}")
                if expected < start_pos:
                    expected += 1
                    continue
                rec = json.loads(line)
                if rec.get("pos") != expected:
                    raise SessionFormatError(f"MM-SES-003: expected pos {expected}, found {rec.get('pos')}")
                expected += 1
                yield rec
        except zstandard.ZstdError as e:
            raise SessionFormatError(f"MM-SES-003: truncated or corrupt stream after pos {expected - 1}") from e
        want = meta.get("records")
        if want is not None and expected != want:
            raise SessionFormatError(
                f"MM-SES-003: truncated stream in {path}: meta.json says {want} records, found {expected}"
            )
