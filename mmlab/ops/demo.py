"""Replay-only public host (`--demo`), per docs/designs/v2-eng-check.md (D7–D15).

It wraps the normal app (``mmlab.api.server.create_app``) for a public box behind Caddy:

- **Replay only (D10).** ``mode=live`` streams are refused; there are no write routes
  (the app is GET-only), no login and no sandboxes.
- **Real client IPs (D12).** ``X-Forwarded-For`` is trusted only from the proxy addresses
  given in ``trusted_proxies``; anyone else's header is ignored.
- **Limits (D5, D13).** At most ``per_ip`` (4) WebSockets per client IP and ``max_replays`` (10)
  concurrent replay streams in total; ``per_ip`` must not exceed ``max_replays``. A refused stream is accepted and closed at once
  with code 1013 ("try again later") and a reason, so the browser can say why.
- **Health (D14).** ``GET /api/health``: 200 when at least one session is replayable,
  else 503.
- **Index before listing (D9, adapted).** Seek indexes are built at startup, before the
  server accepts visitors, so a visitor never triggers a full-session build.

Run: ``python -m mmlab.ops.demo --sessions /data/sessions --host 0.0.0.0 --trusted-proxy 172.30.0.2``
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path
from urllib.parse import parse_qs

from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

from mmlab.api import checkpoints
from mmlab.api.server import create_app, list_sessions

PER_IP = 4  # D13, amended 2026-12-12: 16 exceeded MAX_REPLAYS, so one visitor could take every slot
MAX_REPLAYS = 10  # D5 Replay-tab engines; every demo stream is one replay engine
CLOSE_TRY_AGAIN = 1013


def index_sessions(root: Path) -> list[str]:
    """Build missing seek indexes for every listed session. Returns the ids that were built."""
    built = []
    for s in list_sessions(root):
        path = root / s["id"]
        if checkpoints.load_index(path) is None:
            checkpoints.build(path)
            built.append(s["id"])
    return built


class DemoGuard:
    """ASGI middleware: replay-only and connection limits for WebSocket streams."""

    def __init__(self, app, per_ip: int = PER_IP, max_replays: int = MAX_REPLAYS):
        if not 1 <= per_ip <= max_replays:
            raise ValueError(f"--per-ip ({per_ip}) must be between 1 and --max-replays ({max_replays}): "
                             "otherwise one visitor can hold every replay slot")
        self.app, self.per_ip, self.max_replays = app, per_ip, max_replays
        self.by_ip: dict[str, int] = {}
        self.total = 0

    async def _refuse(self, receive, send, reason: str) -> None:
        msg = await receive()
        if msg["type"] != "websocket.connect":
            return
        await send({"type": "websocket.accept"})
        await send({"type": "websocket.close", "code": CLOSE_TRY_AGAIN, "reason": reason})

    async def __call__(self, scope, receive, send):
        if scope["type"] != "websocket":
            return await self.app(scope, receive, send)
        query = parse_qs(scope.get("query_string", b"").decode())
        if "live" in query.get("mode", []):  # every value: the app honours any mode=live
            return await self._refuse(receive, send, "replay-only host: live mode is not available here")
        ip = (scope.get("client") or ("unknown", 0))[0]
        if self.by_ip.get(ip, 0) >= self.per_ip:
            return await self._refuse(receive, send, f"too many streams from one address (max {self.per_ip})")
        if self.total >= self.max_replays:
            return await self._refuse(receive, send, f"replay busy: {self.max_replays} replays running, try again later")
        self.by_ip[ip] = self.by_ip.get(ip, 0) + 1
        self.total += 1
        try:
            await self.app(scope, receive, send)
        finally:
            self.total -= 1
            left = self.by_ip[ip] - 1
            if left:
                self.by_ip[ip] = left
            else:
                del self.by_ip[ip]


def build_app(sessions_dir: str | Path, trusted_proxies: list[str], *, per_ip: int = PER_IP,
              max_replays: int = MAX_REPLAYS):
    """The full ASGI app for the public host (outermost layer first: proxy headers, guard, app)."""
    root = Path(sessions_dir).resolve()
    app = create_app(root, allow_live=False)  # D10; independent of the guard below

    @app.get("/api/health")
    def health():
        from fastapi.responses import JSONResponse

        n = len(list_sessions(root))
        body = {"ok": n > 0, "mode": "replay", "version": app.version, "sessions": n}
        return JSONResponse(body, status_code=200 if n > 0 else 503)

    guarded = DemoGuard(app, per_ip=per_ip, max_replays=max_replays)
    # An empty trusted list means: trust nobody's X-Forwarded-For.
    return ProxyHeadersMiddleware(guarded, trusted_hosts=trusted_proxies or [])


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m mmlab.ops.demo", description="Replay-only public host (paper only).")
    p.add_argument("--sessions", default="sessions", help="directory of recorded sessions")
    p.add_argument("--host", default="127.0.0.1", help="bind address (0.0.0.0 only on a private network, D11)")
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--trusted-proxy", action="append", default=[], help="proxy address whose X-Forwarded-For is trusted; repeatable")
    p.add_argument("--per-ip", type=int, default=PER_IP)
    p.add_argument("--max-replays", type=int, default=MAX_REPLAYS)
    p.add_argument("--skip-index", action="store_true", help="do not build seek indexes at startup")
    args = p.parse_args(argv)

    root = Path(args.sessions)
    if not args.skip_index:
        built = index_sessions(root.resolve())
        print(f"indexed {len(built)} session(s): {', '.join(built) or '-'}", file=sys.stderr)
    if args.host not in ("127.0.0.1", "localhost"):
        print(f"MM-API-004: demo host binding {args.host} (intended for a private compose network)", file=sys.stderr)

    import uvicorn

    app = build_app(root, args.trusted_proxy, per_ip=args.per_ip, max_replays=args.max_replays)
    # proxy_headers=False: ProxyHeadersMiddleware is already applied with our own trusted list.
    uvicorn.run(app, host=args.host, port=args.port, proxy_headers=False, log_level="warning")
    return 0


if __name__ == "__main__":
    sys.exit(main())
