"""Read-only sessions API used by the web terminal's Replay mode (web/server/sessions_server.py)."""
import importlib.util
import json
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from mmlab.feed.session import SessionWriter

_SRV = Path(__file__).resolve().parents[1] / "web" / "server" / "sessions_server.py"
_spec = importlib.util.spec_from_file_location("sessions_server", _SRV)
sessions_server = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sessions_server)


def _session(root: Path, name: str, n: int, status: str | None = "complete") -> Path:
    w = SessionWriter(root / name, {"venue": "coinbase", "products": ["BTC-USD"]})
    w.write({"conn": 0, "recv_ns": 1, "marker": "connect"})
    for i in range(1, n):
        w.write({"conn": 0, "recv_ns": 1 + i, "raw": json.dumps({"channel": "heartbeats", "sequence_num": i})})
    if status is None:
        w.flush()  # still recording: meta says "recording", stream left open
        return w
    w.finalize(status)
    return root / name


@pytest.fixture
def api(tmp_path):
    srv = sessions_server.make_server(tmp_path, port=0)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    yield tmp_path, base
    srv.shutdown()


def _get(url):
    with urllib.request.urlopen(url) as r:
        return r.status, r.headers.get("Content-Type"), r.read().decode()


def _err(url, method="GET"):
    req = urllib.request.Request(url, method=method)
    with pytest.raises(urllib.error.HTTPError) as e:
        urllib.request.urlopen(req)
    return e.value.code, e.value.read().decode()


def test_lists_sessions_with_their_meta(api):
    root, base = api
    _session(root, "20261211T000000Z-btc-usd", 3)
    status, _, body = _get(f"{base}/api/sessions")
    s = json.loads(body)["sessions"]
    assert status == 200
    assert [x["id"] for x in s] == ["20261211T000000Z-btc-usd"]
    assert s[0]["meta"]["status"] == "complete" and s[0]["meta"]["records"] == 3


def test_records_stream_in_pos_order_and_page(api):
    root, base = api
    _session(root, "a", 10)
    _, ctype, body = _get(f"{base}/api/sessions/a/records")
    assert ctype == "application/x-ndjson"
    assert [json.loads(l)["pos"] for l in body.splitlines()] == list(range(10))
    _, _, body = _get(f"{base}/api/sessions/a/records?from=4&limit=3")
    assert [json.loads(l)["pos"] for l in body.splitlines()] == [4, 5, 6]


def test_unknown_or_traversal_ids_are_rejected(api):
    root, base = api
    _session(root, "a", 2)
    assert _err(f"{base}/api/sessions/nope/records")[0] == 404
    assert _err(f"{base}/api/sessions/..%2F..%2Fetc/records")[0] == 404
    assert _err(f"{base}/api/sessions/../records")[0] == 404


def test_session_still_recording_is_not_replayed(api):
    root, base = api
    w = _session(root, "live", 3, status=None)
    code, body = _err(f"{base}/api/sessions/live/records")
    assert code == 409 and "recording" in json.loads(body)["detail"]
    w.finalize("complete")


def test_bad_paging_is_a_400(api):
    root, base = api
    _session(root, "a", 2)
    assert _err(f"{base}/api/sessions/a/records?from=-1")[0] == 400
    assert _err(f"{base}/api/sessions/a/records?limit=0")[0] == 400
    assert _err(f"{base}/api/sessions/a/records?from=x")[0] == 400


def test_server_is_read_only(api):
    root, base = api
    _session(root, "a", 2)
    for m in ("POST", "PUT", "DELETE"):
        assert _err(f"{base}/api/sessions/a/records", method=m)[0] == 405


def test_measurements_served_when_present(api):
    root, base = api
    p = _session(root, "a", 2)
    assert _err(f"{base}/api/sessions/a/measurements")[0] == 404
    (p / "measurements.json").write_text(json.dumps({"gap_markers": 0}))
    assert json.loads(_get(f"{base}/api/sessions/a/measurements")[2]) == {"gap_markers": 0}


def test_corrupt_measurements_is_a_422_not_a_dropped_connection(api):
    root, base = api
    p = _session(root, "a", 2)
    (p / "measurements.json").write_text("{not json")
    code, body = _err(f"{base}/api/sessions/a/measurements")
    assert code == 422 and json.loads(body)["title"] == "unreadable measurements"
