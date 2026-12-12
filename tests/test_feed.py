"""Recorder, session format and first-recording measurements, tested with a scripted fake feed."""
import asyncio
import json
import time

import pytest

from mmlab.cli import main, parse_duration
from mmlab.feed.coinbase import parse_ts_ns, subscribe_messages
from mmlab.feed.measure import measure
from mmlab.feed.recorder import backoff_s, record
from mmlab.feed.session import MESSAGES, SessionFormatError, SessionWriter, iter_records, read_meta

FEES = {"retrieved": "test", "verified": False, "tiers": {"retail": {"maker_bps": 50.0, "taker_bps": 90.0}}}
T0 = "2026-12-11T20:00:00"


def ts(ms: float, digits: int = 9) -> str:
    ns = int(round(ms * 1e6))
    return f"{T0}.{ns:09d}"[: len(T0) + 1 + digits] + "Z"


def l2(seq, ms, updates, kind="update"):
    return json.dumps({"channel": "l2_data", "timestamp": ts(ms + 5), "sequence_num": seq,
                       "events": [{"type": kind, "product_id": "BTC-USD", "updates": [
                           {"side": s, "event_time": ts(ms, 6), "price_level": p, "new_quantity": q} for s, p, q in updates]}]})


def trade(seq, ms, price, size, side):
    return json.dumps({"channel": "market_trades", "timestamp": ts(ms + 5), "sequence_num": seq,
                       "events": [{"type": "update", "trades": [
                           {"product_id": "BTC-USD", "trade_id": str(seq), "price": price, "size": size, "time": ts(ms, 6), "side": side}]}]})


def hb(seq, ms):
    return json.dumps({"channel": "heartbeats", "timestamp": ts(ms), "sequence_num": seq,
                       "events": [{"current_time": "x", "heartbeat_counter": seq}]})


class FakeWS:
    """Plays scripted frames. ``"IDLE"`` never returns (idle socket); an Exception instance is raised."""

    def __init__(self, frames, sent, on_exhausted=None):
        self.frames = list(frames)
        self.sent = sent
        self.on_exhausted = on_exhausted

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def send(self, frame):
        self.sent.append(frame)

    async def recv(self):
        if not self.frames:
            if self.on_exhausted:
                self.on_exhausted()
            await asyncio.sleep(3600)
        f = self.frames.pop(0)
        if f == "IDLE":
            await asyncio.sleep(3600)
        if isinstance(f, Exception):
            raise f
        return f


class FakeFeed:
    """``connect`` factory: one scripted connection per call; an Exception entry fails the handshake."""

    def __init__(self, connections, stop_after_all=True):
        self.connections = list(connections)
        self.sent: list[str] = []
        self.calls = 0
        self.stop: asyncio.Event | None = None

    def __call__(self, url):
        self.calls += 1
        if not self.connections:
            self.stop.set()
            return FakeWS([], self.sent)
        script = self.connections.pop(0)
        if isinstance(script, Exception):
            raise script
        last = not any(not isinstance(c, Exception) for c in self.connections)
        return FakeWS(script, self.sent, self.stop.set if last else None)


async def no_sleep(_s):
    return None


def run_record(tmp_path, feed, **kw):
    async def go():
        feed.stop = asyncio.Event()
        clock = kw.pop("clock_ns", time.time_ns)
        return await record(["BTC-USD"], tmp_path, kw.pop("duration_s", 3600), session_id="s", connect=feed,
                            sleep=no_sleep, stop=feed.stop, fee_table=FEES, clock_ns=clock,
                            idle_timeout_s=kw.pop("idle_timeout_s", 0.05), **kw)
    return asyncio.run(go())


def messages(path):
    return [r for r in iter_records(path) if "raw" in r]


def markers(path):
    return [r["marker"] for r in iter_records(path) if "marker" in r]


# --- timestamps -------------------------------------------------------------

def test_parse_ts_keeps_nanoseconds():
    a = parse_ts_ns("2026-12-11T20:17:10.841863663Z")
    b = parse_ts_ns("2026-12-11T20:17:10.841863664Z")
    assert b - a == 1
    assert parse_ts_ns("2026-12-11T20:17:10.755862Z") % 1000 == 0
    assert parse_ts_ns("2026-12-11T20:17:10Z") % 1_000_000_000 == 0


@pytest.mark.parametrize("bad", ["2026-12-11T20:17:10.1+00:00", "2026-12-11T20:17:10.1234567890Z", "nonsense"])
def test_parse_ts_rejects_bad(bad):
    with pytest.raises(ValueError):
        parse_ts_ns(bad)


def test_subscribes_heartbeats_level2_trades():
    chans = [json.loads(f)["channel"] for f in subscribe_messages(["BTC-USD"])]
    assert chans == ["heartbeats", "level2", "market_trades"]


# --- session format ---------------------------------------------------------

def test_session_roundtrip_and_schema(tmp_path):
    w = SessionWriter(tmp_path / "s", {"venue": "test"})
    for i in range(3):
        assert w.write({"conn": 0, "recv_ns": i, "raw": "{}"}) == i
    w.finalize("complete")
    assert [r["pos"] for r in iter_records(tmp_path / "s")] == [0, 1, 2]
    assert read_meta(tmp_path / "s")["records"] == 3

    meta = json.loads((tmp_path / "s" / "meta.json").read_text())
    meta["schema_version"] = 99
    (tmp_path / "s" / "meta.json").write_text(json.dumps(meta))
    with pytest.raises(SessionFormatError, match="MM-SES-002"):
        read_meta(tmp_path / "s")


def test_truncated_stream_is_detected(tmp_path):
    w = SessionWriter(tmp_path / "s", {})
    for i in range(500):
        w.write({"conn": 0, "recv_ns": i, "raw": "x" * 50})
    w.finalize("complete")
    f = tmp_path / "s" / MESSAGES
    f.write_bytes(f.read_bytes()[:-20])
    with pytest.raises(SessionFormatError, match="MM-SES-003"):
        list(iter_records(tmp_path / "s"))


def test_existing_session_dir_is_never_overwritten(tmp_path):
    SessionWriter(tmp_path / "s", {}).finalize("complete")
    with pytest.raises(FileExistsError):
        SessionWriter(tmp_path / "s", {})


# --- recorder ---------------------------------------------------------------

def test_records_every_message_in_order_without_outbound_frames(tmp_path):
    frames = [hb(0, 0), l2(1, 1, [("bid", "100.00", "1")], "snapshot"), trade(2, 2, "100.0", "0.5", "SELL"), hb(3, 3)]
    feed = FakeFeed([frames])
    res = run_record(tmp_path, feed)
    assert res.status == "interrupted"  # the script ends by stopping
    got = messages(res.path)
    assert [r["raw"] for r in got] == frames
    assert all(r["recv_ns"] > 0 for r in got)
    assert len(feed.sent) == 3 and not any("subscribe" in r.get("raw", "") for r in got)
    meta = read_meta(res.path)
    assert meta["fee_table"] == FEES and meta["gaps"] == 0
    assert meta["counts"] == {"heartbeats": 2, "l2_data": 1, "market_trades": 1}


def test_sequence_gap_writes_marker_and_resnapshots(tmp_path):
    first = [hb(0, 0), hb(1, 1), hb(5, 2)]  # 2..4 missing
    second = [hb(0, 10), l2(1, 11, [("bid", "100.00", "1")], "snapshot")]
    feed = FakeFeed([first, second])
    res = run_record(tmp_path, feed)
    recs = list(iter_records(res.path))
    gap = next(r for r in recs if r.get("marker") == "gap")
    assert (gap["expected"], gap["got"]) == (2, 5)
    assert markers(res.path)[:4] == ["connect", "gap", "disconnect", "connect"]
    assert {r["conn"] for r in recs if "raw" in r} == {0, 1}
    assert len(feed.sent) == 6  # resubscribed on the new connection
    assert read_meta(res.path)["gaps"] == 1


def test_idle_socket_reconnects(tmp_path):
    feed = FakeFeed([[hb(0, 0), "IDLE"], [hb(0, 5)]])
    res = run_record(tmp_path, feed)
    recs = list(iter_records(res.path))
    disc = next(r for r in recs if r.get("marker") == "disconnect")
    assert disc["reason"].startswith("idle")
    assert read_meta(res.path)["connections"] == 2


def test_reconnects_exhausted_finalizes_failed(tmp_path):
    feed = FakeFeed([OSError("refused")] * 5)
    res = run_record(tmp_path, feed, max_retries=3)
    assert res.status == "failed"
    meta = read_meta(res.path)
    assert meta["status"] == "failed" and meta["disconnects"] == 4
    assert feed.calls == 4


def test_failures_reset_after_a_good_message(tmp_path):
    # Four failures in total would exceed max_retries=2 without the reset after hb(0, 0).
    feed = FakeFeed([OSError("x"), OSError("x"), [hb(0, 0), OSError("drop")], OSError("x"), [hb(0, 1)]])
    res = run_record(tmp_path, feed, max_retries=2)
    assert res.status == "interrupted"


def test_backoff_doubles_to_30s():
    assert [backoff_s(n) for n in (1, 2, 3, 4, 5, 6, 7)] == [1, 2, 4, 8, 16, 30, 30]


def test_full_queue_applies_backpressure_not_drops(tmp_path):
    frames = [hb(i, i) for i in range(300)]
    feed = FakeFeed([frames])
    res = run_record(tmp_path, feed, queue_max=2)
    assert len(messages(res.path)) == 300


def test_duration_reached_is_complete(tmp_path):
    feed = FakeFeed([[hb(0, 0), "IDLE"]])
    res = run_record(tmp_path, feed, duration_s=0.2, idle_timeout_s=10)
    assert res.status == "complete"
    assert "disconnect" not in markers(res.path)


# --- measurements -----------------------------------------------------------

def _measured_session(tmp_path):
    frames = [
        hb(0, 0),
        l2(1, 0, [("bid", "100.00", "2"), ("offer", "101.00", "3")], "snapshot"),
        l2(2, 10, [("offer", "101.00", "2")]),            # ask drop at t=10
        trade(3, 10, "101.0", "1", "BUY"),                 # same price + same timestamp, aggressor at ask
        l2(4, 20, [("bid", "100.00", "1.5")]),            # bid drop at t=20
        trade(5, 23, "100.0", "0.5", "SELL"),              # 3 ms after its drop
        l2(6, 30, [("bid", "99.50", "4")]),               # add, not a drop
    ]
    feed = FakeFeed([frames])
    return run_record(tmp_path, feed).path


def test_measure_reports_spacing_alignment_and_sequence_scope(tmp_path):
    out = measure(_measured_session(tmp_path))
    assert out["sequence_num"] == {"checked": 6, "breaks": 0, "spans_all_channels_by_one": True}
    sp = out["level2_update_spacing_ms"]
    assert sp["min"] == pytest.approx(10.0) and sp["n"] == 2
    al = out["trade_level2_alignment"]
    assert al["trades"] == 2 and al["exact_timestamp_share"] == 0.5
    assert sorted(al["exchange_dt_ms"][k] for k in ("min", "max")) == pytest.approx([-3.0, 0.0])
    assert out["timestamp_fraction_digits"]["event_time"] == {6: 3}
    assert out["trade_side"]["buy_at_ask_share"] == 1.0 and out["trade_side"]["side_means"] == "aggressor"


def test_measure_detects_maker_side_convention(tmp_path):
    # Coinbase prints the resting order's side: a seller hitting the bid prints "BUY".
    frames = [hb(0, 0), l2(1, 0, [("bid", "100.00", "5"), ("offer", "101.00", "5")], "snapshot")]
    seq = 2
    for k in range(6):
        frames.append(trade(seq, 10 + k, "100.0", "0.1", "BUY")); seq += 1
        frames.append(trade(seq, 10 + k, "101.0", "0.1", "SELL")); seq += 1
    out = measure(run_record(tmp_path, FakeFeed([frames])).path)
    assert out["trade_side"]["buy_at_bid_share"] == 1.0
    assert out["trade_side"]["side_means"] == "maker"


def test_measure_matches_prices_written_differently(tmp_path):
    # trades print "101.5" while level2 prints "101.50"
    frames = [hb(0, 0), l2(1, 0, [("offer", "101.50", "3")], "snapshot"),
              l2(2, 10, [("offer", "101.50", "1")]), trade(3, 10, "101.5", "2", "BUY")]
    feed = FakeFeed([frames])
    out = measure(run_record(tmp_path, feed).path)
    assert out["trade_level2_alignment"]["exact_timestamp_share"] == 1.0


# --- CLI --------------------------------------------------------------------

def test_parse_duration():
    assert parse_duration("2h") == 7200 and parse_duration("1h30m") == 5400 and parse_duration("45") == 45


def test_cli_usage_error_exit_2(capsys):
    assert main(["record", "--duration", "soon"]) == 2


def test_cli_measure_bad_session_exit_1(tmp_path, capsys):
    assert main(["measure", str(tmp_path)]) == 1
    assert "MM-SES-001" in capsys.readouterr().err


def test_cli_measure_writes_json(tmp_path, capsys):
    path = _measured_session(tmp_path)
    assert main(["measure", str(path), "--write", "--json"]) == 0
    assert json.loads((path / "measurements.json").read_text())["trade_level2_alignment"]["trades"] == 2


def test_host_sleep_does_not_extend_the_recording(tmp_path):
    """Regression: the deadline used time.monotonic(), which stops during macOS sleep, so a
    2 h recording overran by the sleep time. A wall-clock jump past the deadline ends it."""
    jump = {"ns": 0}

    def wall():
        return time.time_ns() + jump["ns"]

    class SleepyWS(FakeWS):
        async def recv(self):
            if not self.frames:
                jump["ns"] = 120 * 1_000_000_000  # the host "slept" for 2 minutes
                await asyncio.sleep(3600)
            return await super().recv()

    class SleepyFeed(FakeFeed):
        def __call__(self, url):
            self.calls += 1
            return SleepyWS(self.connections.pop(0), self.sent) if self.connections else FakeWS([], self.sent, self.stop.set)

    res = run_record(tmp_path, SleepyFeed([[hb(0, 0)]]), duration_s=60, idle_timeout_s=0.05, clock_ns=wall)
    assert res.status == "complete"
    assert "disconnect" not in markers(res.path)


def test_wall_gap_far_beyond_idle_timeout_is_labelled_as_sleep(tmp_path):
    jump = {"ns": 0}

    def wall():
        return time.time_ns() + jump["ns"]

    class StallWS(FakeWS):
        async def recv(self):
            if self.frames == ["IDLE"]:
                jump["ns"] += 30 * 1_000_000_000
            return await super().recv()

    feed = FakeFeed([[hb(0, 0), "IDLE"], [hb(0, 1)]])
    orig = feed.__call__

    def connect(url):
        ws = orig(url)
        ws.__class__ = StallWS
        return ws

    async def go():
        feed.stop = asyncio.Event()
        return await record(["BTC-USD"], tmp_path, 3600, session_id="s2", connect=connect, sleep=no_sleep,
                            stop=feed.stop, fee_table=FEES, clock_ns=wall, idle_timeout_s=0.05)
    res = asyncio.run(go())
    disc = next(r for r in iter_records(res.path) if r.get("marker") == "disconnect")
    assert disc["reason"].startswith("host sleep or stall")


def test_measure_can_restrict_to_connections(tmp_path):
    first = [hb(0, 0), l2(1, 0, [("bid", "100.00", "2")], "snapshot"), hb(5, 2)]  # gap -> reconnect
    second = [hb(0, 10), l2(1, 10, [("bid", "100.00", "2")], "snapshot"), l2(2, 20, [("bid", "100.00", "1")])]
    path = run_record(tmp_path, FakeFeed([first, second])).path
    all_ = measure(path)
    only1 = measure(path, {1})
    assert all_["connections"] == "all" and only1["connections"] == [1]
    assert only1["messages"] == {"heartbeats": 1, "l2_data": 2}
    # the scripted messages carry 20:00 UTC timestamps but are received now, hours "late"
    assert only1["delayed_delivery"]["messages_over_1s"] == 2
