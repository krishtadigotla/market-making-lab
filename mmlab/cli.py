"""mmlab command line. Exit codes: 0 ok · 1 runtime failure · 2 usage error · 3 interrupted/inconclusive."""
from __future__ import annotations

import argparse
import asyncio
import json
import re
import signal
import sys
from pathlib import Path

EXIT_OK, EXIT_FAIL, EXIT_USAGE, EXIT_INTERRUPTED = 0, 1, 2, 3


def parse_duration(text: str) -> float:
    """'90s', '10m', '2h', '1h30m' or a bare number of seconds."""
    if re.fullmatch(r"\d+(\.\d+)?", text):
        return float(text)
    parts = re.findall(r"(\d+(?:\.\d+)?)([hms])", text)
    if not parts or "".join(n + u for n, u in parts) != text:
        raise argparse.ArgumentTypeError(f"bad duration {text!r}; use e.g. 90s, 10m, 2h, 1h30m")
    mult = {"h": 3600, "m": 60, "s": 1}
    return sum(float(n) * mult[u] for n, u in parts)


def _keep_awake() -> "subprocess.Popen | None":
    """On macOS, prevent idle sleep for this process's lifetime (caffeinate -i -w <pid>).
    A closed laptop lid still sleeps; the recorder then flags the hole as a gap."""
    import os
    import shutil
    import subprocess

    if sys.platform != "darwin" or not shutil.which("caffeinate"):
        return None
    return subprocess.Popen(["caffeinate", "-i", "-w", str(os.getpid())])


def _cmd_record(args) -> int:
    from .feed.recorder import record

    awake = None if args.allow_sleep else _keep_awake()

    async def run():
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            loop.add_signal_handler(sig, stop.set)
        return await record(args.product, args.out, args.duration, stop=stop, max_retries=args.max_retries)

    try:
        res = asyncio.run(run())
    except FileExistsError as e:
        if awake:
            awake.terminate()
        print(f"MM-REC-002: session directory already exists: {e.filename}\nfix: choose another --out", file=sys.stderr)
        return EXIT_FAIL
    if awake:
        awake.terminate()
    m = res.meta
    summary = {k: m.get(k) for k in ("status", "records", "connections", "gaps", "disconnects", "counts")}
    summary["path"] = str(res.path)
    if args.json:
        print(json.dumps(summary))
    else:
        print(f"{res.status}: {m['records']} records, {m['gaps']} gaps, {m['connections']} connection(s) → {res.path}")
    if res.status == "failed":
        print("MM-REC-001: feed reconnects exhausted; session finalized with status failed\n"
              "fix: check network access to advanced-trade-ws.coinbase.com, then record again", file=sys.stderr)
        return EXIT_FAIL
    return EXIT_INTERRUPTED if res.status == "interrupted" else EXIT_OK


def _cmd_measure(args) -> int:
    from .feed.measure import measure
    from .feed.session import SessionFormatError

    try:
        out = measure(args.session, set(args.conn) if args.conn else None)
    except SessionFormatError as e:
        print(f"{e}", file=sys.stderr)
        return EXIT_FAIL
    if args.write:
        name = "measurements.json" if not args.conn else "measurements-conn" + "-".join(map(str, sorted(args.conn))) + ".json"
        (Path(args.session) / name).write_text(json.dumps(out, indent=2))
    print(json.dumps(out, indent=None if args.json else 2))
    return EXIT_OK


def _cmd_serve(args) -> int:
    import uvicorn

    from .api.server import create_app

    if args.host not in ("127.0.0.1", "localhost") and not args.allow_remote:
        print("MM-API-004: refusing to bind a non-local address without --allow-remote\n"
              "fix: keep the default 127.0.0.1, or pass --allow-remote deliberately", file=sys.stderr)
        return EXIT_USAGE
    uvicorn.run(create_app(args.sessions), host=args.host, port=args.port, log_level="warning")
    return EXIT_OK


def _cmd_spike(args) -> int:
    from .feed.session import SessionFormatError
    from .study.spike import run, tape_stats

    try:
        out = {"session": str(args.session), "tape": tape_stats(args.session), "latency": []}
        for lat in args.latency_ms:
            r = run(args.session, lat, max_pos=args.max_pos)
            out["latency"].append({"latency_ms": lat, "fills": len(r.fills), "fills_per_min": r.fills_per_min,
                                   "markout_bps": r.markout_bps, "markout_ci95_bps": r.markout_ci95_bps, "breakeven_maker_fee_bps": r.breakeven_maker_fee_bps})
    except SessionFormatError as e:
        print(f"{e}", file=sys.stderr)
        return EXIT_FAIL
    print(json.dumps(out, indent=None if args.json else 2))
    return EXIT_OK


def _cmd_index(args) -> int:
    from .api.checkpoints import build
    from .feed.session import SessionFormatError

    try:
        idx = build(args.session)
    except (SessionFormatError, ValueError) as e:
        print(f"{e}", file=sys.stderr)
        return EXIT_FAIL
    print(json.dumps({"session": str(args.session), "checkpoints": len(idx["positions"]), "every_s": idx["every_s"]}))
    return EXIT_OK


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="mmlab", description="Market-making lab: record, replay and study real order-book tape (paper only).")
    sub = p.add_subparsers(dest="cmd", required=True)

    r = sub.add_parser("record", help="record the Coinbase public feed (level2, market_trades, heartbeats)")
    r.add_argument("--product", action="append", default=None, help="product id, repeatable (default BTC-USD)")
    r.add_argument("--duration", type=parse_duration, default=parse_duration("2h"), help="e.g. 10m, 2h (default 2h)")
    r.add_argument("--out", default="sessions", help="parent directory for the session (default sessions/)")
    r.add_argument("--max-retries", type=int, default=8, help="consecutive reconnect failures before giving up")
    r.add_argument("--json", action="store_true", help="machine-readable summary")
    r.add_argument("--allow-sleep", action="store_true", help="macOS: do not hold a caffeinate idle-sleep assertion")
    r.set_defaults(func=_cmd_record)

    m = sub.add_parser("measure", help="first-recording measurements for one session")
    m.add_argument("session", help="session directory")
    m.add_argument("--write", action="store_true", help="also write measurements.json into the session")
    m.add_argument("--conn", type=int, action="append", help="only these connection numbers (repeatable)")
    m.add_argument("--json", action="store_true", help="single-line JSON")
    m.set_defaults(func=_cmd_measure)
    sp = sub.add_parser("spike", help="feasibility spike: crude pessimistic fill-on-trade-through sim at several latencies")
    sp.add_argument("session", help="session directory")
    sp.add_argument("--latency-ms", type=float, action="append", default=None, help="repeatable (default 50 100 250 500 1000)")
    sp.add_argument("--max-pos", type=int, default=5, help="position cap in lots")
    sp.add_argument("--json", action="store_true")
    sp.set_defaults(func=_cmd_spike)

    ix = sub.add_parser("index", help="build seek checkpoints for a finished session (serve also does this on first open)")
    ix.add_argument("session", help="session directory")
    ix.set_defaults(func=_cmd_index)

    sv = sub.add_parser("serve", help="serve the session list and replay stream (stream format v1)")
    sv.add_argument("--sessions", default="sessions", help="directory of recorded sessions")
    sv.add_argument("--host", default="127.0.0.1")
    sv.add_argument("--port", type=int, default=8765)
    sv.add_argument("--allow-remote", action="store_true", help="allow binding a non-local address")
    sv.set_defaults(func=_cmd_serve)
    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as e:
        return EXIT_USAGE if e.code else EXIT_OK
    if getattr(args, "latency_ms", "unset") is None:
        args.latency_ms = [50, 100, 250, 500, 1000]
    if getattr(args, "product", "unset") is None:
        args.product = ["BTC-USD"]
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
