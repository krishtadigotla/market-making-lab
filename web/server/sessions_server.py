"""Read-only sessions API for the web terminal's Replay mode.

Serves recordings made by ``mmlab record``. It reads them only through
``mmlab.feed.session`` and never writes anything. It binds 127.0.0.1 by default.

    GET /api/sessions                          list sessions (meta.json of each)
    GET /api/sessions/<id>/records?from=&limit= records in pos order, as NDJSON
    GET /api/sessions/<id>/measurements        measurements.json, if `mmlab measure --write` made one

Stand-in until mmlab/api exists. Errors are problem+json (RFC 9457).
"""
from __future__ import annotations

import argparse
import json
import sys
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # repo root, for `mmlab`

from mmlab.feed.session import META, SessionFormatError, iter_records, read_meta  # noqa: E402

REPLAYABLE = {"complete", "interrupted"}
MAX_LIMIT = 1_000_000


def list_sessions(root: Path) -> list[dict]:
    out = []
    if not root.is_dir():
        return out
    for d in sorted((p for p in root.iterdir() if p.is_dir() and (p / META).exists()), reverse=True):
        try:
            out.append({"id": d.name, "meta": read_meta(d)})
        except SessionFormatError as e:
            out.append({"id": d.name, "error": str(e)})
    return out


def resolve(root: Path, session_id: str) -> Path | None:
    """Only ids that are listed session directories resolve; anything else (``..``, slashes) is None."""
    known = {d.name for d in root.iterdir() if d.is_dir()} if root.is_dir() else set()
    if session_id not in known:
        return None
    return root / session_id


class Handler(BaseHTTPRequestHandler):
    root: Path = Path("sessions")
    server_version = "mmlab-sessions/1"

    def log_message(self, fmt: str, *args) -> None:  # quieter default logging
        sys.stderr.write("%s %s\n" % (self.command, fmt % args))

    def _json(self, status: int, body: object, ctype: str = "application/json") -> None:
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _problem(self, status: int, title: str, detail: str = "") -> None:
        body = {"type": "about:blank", "title": title, "status": status}
        if detail:
            body["detail"] = detail
        self._json(status, body, "application/problem+json")

    def do_GET(self) -> None:  # noqa: N802
        url = urlparse(self.path)
        parts = [p for p in url.path.split("/") if p]
        if parts[:2] != ["api", "sessions"]:
            return self._problem(404, "not found")
        if len(parts) == 2:
            return self._json(200, {"sessions": list_sessions(self.root)})
        if len(parts) != 4:
            return self._problem(404, "not found")
        path = resolve(self.root, parts[2])
        if path is None:
            return self._problem(404, "unknown session", f"no session named {parts[2]!r}")
        if parts[3] == "measurements":
            f = path / "measurements.json"
            if not f.exists():
                return self._problem(404, "no measurements", "run `mmlab measure <session> --write`")
            try:
                data = json.loads(f.read_text())
            except (OSError, json.JSONDecodeError) as e:
                return self._problem(422, "unreadable measurements", f"{f.name}: {e}; re-run `mmlab measure <session> --write`")
            return self._json(200, data)
        if parts[3] == "records":
            return self._records(path, parse_qs(url.query))
        return self._problem(404, "not found")

    def _records(self, path: Path, q: dict) -> None:
        try:
            meta = read_meta(path)
        except SessionFormatError as e:
            return self._problem(422, "unreadable session", str(e))
        if meta.get("status") not in REPLAYABLE:
            return self._problem(409, "session not replayable yet", f"status is {meta.get('status')!r}; replay it once recording ends")
        try:
            start = int(q.get("from", ["0"])[0])
            limit = int(q.get("limit", [str(MAX_LIMIT)])[0])
        except ValueError:
            return self._problem(400, "bad query", "from and limit must be integers")
        if start < 0 or not 0 < limit <= MAX_LIMIT:
            return self._problem(400, "bad query", f"from >= 0 and 0 < limit <= {MAX_LIMIT}")
        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        sent = 0
        try:
            for rec in iter_records(path):
                if rec["pos"] < start:
                    continue
                if sent >= limit:
                    break
                self.wfile.write((json.dumps(rec, separators=(",", ":")) + "\n").encode())
                sent += 1
        except SessionFormatError as e:
            # Headers are already sent: end the stream with a typed error line the client checks for.
            self.wfile.write((json.dumps({"error": str(e)}) + "\n").encode())

    def _not_allowed(self) -> None:
        self.send_response(HTTPStatus.METHOD_NOT_ALLOWED)
        self.send_header("Allow", "GET")
        self.send_header("Content-Length", "0")
        self.end_headers()

    do_POST = do_PUT = do_PATCH = do_DELETE = _not_allowed  # read-only


def make_server(root: Path, host: str = "127.0.0.1", port: int = 8765) -> ThreadingHTTPServer:
    handler = type("BoundHandler", (Handler,), {"root": Path(root).expanduser().resolve()})
    return ThreadingHTTPServer((host, port), handler)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Read-only sessions API for the mmlab web terminal (Replay).")
    p.add_argument("--sessions", default="sessions", help="directory holding recorded sessions (default sessions/)")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8765)
    a = p.parse_args(argv)
    srv = make_server(Path(a.sessions), a.host, a.port)
    print(f"sessions API on http://{a.host}:{a.port} reading {srv.RequestHandlerClass.root}", file=sys.stderr)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
