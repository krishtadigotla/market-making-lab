"""Regression: a viewer joining the live stream must not change what the viewers already watching receive.

Found by the /gstack-ship Red Team review (2026-12-12): join() built the newcomer's snapshot with the shared bot's
after_control(), which cleared the engine's "quotes changed" flag (and refreshed the markout CI cache), so the
existing viewers missed a quotes frame and live frames stopped matching a replay of the same recording.
Value: protects=live = replay of its own recording while viewers come and go; fails_when=building a join snapshot
mutates the shared bot's frame state; why_new=test_live compares one viewer only; seam=none;
no_claim=network timing (the hub is driven offline over a committed recording)
"""
from pathlib import Path

from mmlab.api.live import LiveHub
from mmlab.api.stream import BotFrames, FrameBuilder
from mmlab.engine.bot import Desk, load_fee_table, load_params
from mmlab.feed.events import replay_events

ETH = Path(__file__).resolve().parents[1] / "fixtures" / "sessions" / "eth-usd-5m"
P = "ETH-USD"


def _bot() -> BotFrames:
    return BotFrames(Desk({P: load_params(P)}, load_fee_table(ETH)))


def _frames(hub: LiveHub | None, join_every: int | None) -> list[dict]:
    fb, bf = FrameBuilder(), _bot()
    if hub is not None:
        hub.fb, hub.bf = fb, bf
    out = []
    for i, ev in enumerate(replay_events(ETH)):
        b = fb.apply(ev)
        out += b + bf.apply(ev, b)
        if join_every and i % join_every == join_every - 1:
            snap = [f for f in _drain(hub.join())]
            assert any(f["type"] == "quotes" for f in snap) or not any(
                o for o in bf.desk.products[P].engine.open_orders("buy") + bf.desk.products[P].engine.open_orders("sell"))
    return out + fb.flush() + bf.flush()


def _drain(q):
    while not q.empty():
        yield q.get_nowait()


def test_viewers_joining_do_not_change_what_existing_viewers_receive(tmp_path):
    alone = _frames(None, None)
    hub = LiveHub([P], tmp_path, lambda products: _bot())
    with_joins = _frames(hub, 97)
    assert len(hub.clients) > 10
    assert with_joins == alone
