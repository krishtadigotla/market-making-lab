import pytest

from mmlab.lob import BUY, SELL, OrderBook


def test_price_priority_better_price_fills_first():
    book = OrderBook()
    book.add_limit(SELL, 101, 1, "a")
    book.add_limit(SELL, 100, 1, "b")
    trades, unfilled = book.market(BUY, 1, "taker")
    assert unfilled == 0
    assert [(t.price, t.maker_owner) for t in trades] == [(100, "b")]


def test_time_priority_fifo_within_a_level():
    book = OrderBook()
    for owner in ("first", "second", "third"):
        book.add_limit(BUY, 99, 1, owner)
    trades, _ = book.market(SELL, 2, "taker")
    assert [t.maker_owner for t in trades] == ["first", "second"]
    assert [o.owner for o in book.orders_at(BUY, 99)] == ["third"]


def test_partial_fill_keeps_front_of_queue():
    book = OrderBook()
    book.add_limit(SELL, 100, 5, "big")
    book.add_limit(SELL, 100, 1, "small")
    trades, _ = book.market(BUY, 2, "taker")
    assert [(t.maker_owner, t.qty) for t in trades] == [("big", 2)]
    queue = book.orders_at(SELL, 100)
    assert [(o.owner, o.qty) for o in queue] == [("big", 3), ("small", 1)]


def test_market_order_walks_levels():
    book = OrderBook()
    book.add_limit(SELL, 100, 1, "a")
    book.add_limit(SELL, 102, 2, "b")
    trades, unfilled = book.market(BUY, 3, "taker")
    assert [(t.price, t.qty) for t in trades] == [(100, 1), (102, 2)]
    assert unfilled == 0
    assert book.best_ask() is None


def test_market_order_against_empty_side_is_discarded():
    book = OrderBook()
    book.add_limit(BUY, 99, 1, "mm")  # only a bid; ask side empty
    trades, unfilled = book.market(BUY, 2, "taker")
    assert trades == [] and unfilled == 2
    assert book.best_bid() == 99 and book.best_ask() is None  # nothing rested


def test_unfilled_remainder_never_rests():
    book = OrderBook()
    book.add_limit(SELL, 100, 1, "mm")
    trades, unfilled = book.market(BUY, 3, "taker")
    assert sum(t.qty for t in trades) == 1 and unfilled == 2
    assert book.best_bid() is None and book.best_ask() is None


def test_cancel_removes_only_target_order():
    book = OrderBook()
    keep, _ = book.add_limit(BUY, 99, 1, "keep")
    drop, _ = book.add_limit(BUY, 99, 1, "drop")
    assert book.cancel(drop) is True
    assert book.cancel(drop) is False  # already gone
    assert [o.id for o in book.orders_at(BUY, 99)] == [keep]


def test_cancel_all_by_owner():
    book = OrderBook()
    book.add_limit(BUY, 99, 1, "mm")
    book.add_limit(SELL, 101, 1, "mm")
    book.add_limit(SELL, 102, 1, "other")
    assert book.cancel_all("mm") == 2
    assert book.best_bid() is None and book.best_ask() == 102


def test_crossing_limit_trades_then_rests_remainder():
    book = OrderBook()
    book.add_limit(SELL, 100, 1, "maker")
    oid, trades = book.add_limit(BUY, 101, 3, "taker")
    assert [(t.price, t.qty) for t in trades] == [(100, 1)]
    assert oid is not None and book.depth(BUY) == [(101, 2)]
    assert book.best_ask() is None


def test_book_never_crosses_under_random_flow():
    import random

    rng = random.Random(7)
    book = OrderBook()
    for _ in range(5000):
        r = rng.random()
        side = rng.choice((BUY, SELL))
        if r < 0.6:
            book.add_limit(side, rng.randint(95, 105), rng.randint(1, 3), "x")
        elif r < 0.9:
            book.market(side, rng.randint(1, 3), "y")
        else:
            book.cancel(rng.randint(1, 3000))
        bid, ask = book.best_bid(), book.best_ask()
        if bid is not None and ask is not None:
            assert bid < ask


@pytest.mark.parametrize("side,qty", [(0, 1), (BUY, 0), (SELL, -1), (BUY, 1.5)])
def test_invalid_orders_rejected(side, qty):
    with pytest.raises(ValueError):
        OrderBook().market(side, qty, "x")


def test_non_integer_price_rejected():
    with pytest.raises(TypeError):
        OrderBook().add_limit(BUY, 99.5, 1, "x")
