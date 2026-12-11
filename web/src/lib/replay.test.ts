import { describe, expect, it } from 'vitest';
import { parseRecord, parseTs, type RawRecord } from './coinbase';
import { DisplayBook, Replay, bookState, overview } from './replay';

const T0 = '2026-12-11T20:21:00';
let pos = 0;
const msg = (channel: string, seq: number, sec: string, events: unknown[], conn = 0): RawRecord => ({
  pos: pos++, conn, recv_ns: (Date.parse(`${T0}Z`) + 50) * 1e6,
  raw: JSON.stringify({ channel, timestamp: `${T0}.${sec}Z`, sequence_num: seq, events }),
});
const lvl = (side: string, px: string, qty: string) => ({ side, event_time: `${T0}.000001Z`, price_level: px, new_quantity: qty });
const l2 = (seq: number, sec: string, type: string, ups: unknown[]) => msg('l2_data', seq, sec, [{ type, product_id: 'BTC-USD', updates: ups }]);
const evs = (recs: RawRecord[]) => recs.flatMap(parseRecord);

function fixture() {
  pos = 0;
  return [
    { pos: pos++, conn: 0, recv_ns: 0, marker: 'connect' } as RawRecord,
    l2(1, '100', 'snapshot', [lvl('bid', '100.00', '1'), lvl('bid', '99.50', '2'), lvl('offer', '100.10', '3'), lvl('offer', '101', '4')]),
    l2(2, '200', 'update', [lvl('bid', '100.00', '0'), lvl('offer', '100.05', '0.5')]),
    msg('market_trades', 3, '250', [{ type: 'update', trades: [{ product_id: 'BTC-USD', trade_id: '7', price: '100.05', size: '0.1', time: `${T0}.240000Z`, side: 'SELL' }] }]),
    msg('heartbeats', 4, '300', [{ heartbeat_counter: 1 }]),
  ];
}

describe('parseTs', () => {
  it('keeps microsecond precision from nanosecond timestamps', () => {
    expect(parseTs('2026-12-11T20:21:00.279138558Z') - Date.parse('2026-12-11T20:21:00Z')).toBeCloseTo(279.138558, 3);
    expect(parseTs('2026-12-11T20:21:00Z')).toBe(Date.parse('2026-12-11T20:21:00Z'));
  });
});

describe('Replay display book', () => {
  it('builds the book from the snapshot and absolute-size updates; size 0 removes a level', () => {
    const r = new Replay(evs(fixture()), 'BTC-USD');
    r.seek(Infinity);
    expect(r.book.valid).toBe(true);
    expect(r.book.bestBid).toBe(99.5);
    expect(r.book.bestAsk).toBe(100.05);
    expect(r.book.bids.has(100)).toBe(false);
    expect(r.book.mid).toBeCloseTo(99.775, 9);
    expect(r.trades.map((t) => t.id)).toEqual(['7']);
    expect(r.seqOk).toBe(true);
  });

  it('applies only events due by the seek time, and seeking back gives the same state as a fresh replay', () => {
    const e = evs(fixture());
    const r = new Replay(e, 'BTC-USD');
    r.seek(parseTs(`${T0}.150Z`));
    expect(r.book.bestBid).toBe(100);
    r.seek(Infinity);
    r.seek(parseTs(`${T0}.150Z`));
    const fresh = new Replay(e, 'BTC-USD');
    fresh.seek(parseTs(`${T0}.150Z`));
    expect([...r.book.bids]).toEqual([...fresh.book.bids]);
    expect(r.trades).toEqual(fresh.trades);
    expect(r.cursor).toBe(fresh.cursor);
  });

  it('the playhead advances between messages, so small forward steps eventually reach the next message', () => {
    // Regression: the clock used to be the last message time, so playback stalled before the snapshot.
    // As in the real recording, a subscriptions message comes ~50 ms before the book snapshot.
    pos = 0;
    const recs = [
      { pos: pos++, conn: 0, recv_ns: 0, marker: 'connect' } as RawRecord,
      msg('subscriptions', 0, '050', [{ subscriptions: { level2: ['BTC-USD'] } }]),
      l2(1, '100', 'snapshot', [lvl('bid', '100.00', '1'), lvl('offer', '100.10', '3')]),
    ];
    const r = new Replay(evs(recs), 'BTC-USD');
    r.seek(r.start);
    expect(r.book.valid).toBe(false); // only the subscriptions message is due at the start
    for (let i = 0; i < 100 && !r.book.valid; i++) r.seek(r.clock + 5);
    expect(r.book.valid).toBe(true);
    expect(r.clock).toBeGreaterThanOrEqual(r.time);
    const before = r.cursor;
    r.seek(r.clock + 1);
    expect(r.cursor).toBeGreaterThanOrEqual(before); // a forward seek never resets
  });

  it('marks the book invalid on a sequence gap and logs it, until the next snapshot', () => {
    const recs = fixture();
    recs.push(l2(9, '400', 'update', [lvl('bid', '99.90', '1')]));
    const r = new Replay(evs(recs), 'BTC-USD');
    r.seek(Infinity);
    expect(r.seqOk).toBe(false);
    expect(r.book.valid).toBe(false);
    expect(r.gaps).toHaveLength(1);
    expect(r.log.some((l) => l.level === 'WARN' && /expected 5, got 9/.test(l.msg))).toBe(true);
    expect(r.book.bids.has(99.9)).toBe(false); // updates on an invalid book are not applied
  });

  it('groups levels into price buckets from the touch outward', () => {
    const r = new Replay(evs(fixture()), 'BTC-USD');
    r.seek(Infinity);
    expect(r.book.buckets('offer', 1, 3)).toEqual([{ px: 101, qty: 0.5 + 3 + 4 }]);
    expect(r.book.buckets('bid', 1, 3)).toEqual([{ px: 99, qty: 2 }]);
  });
});

describe('overview', () => {
  it('records a mid point per valid two-sided book update and live trades only', () => {
    const o = overview(evs(fixture()), 'BTC-USD');
    expect(o.series.map((p) => p.mid)).toEqual([100.05, 99.775]);
    expect(o.tradeTimes).toHaveLength(1);
  });
});

describe('bookState (what the ladder shows)', () => {
  const up = (side: 'bid' | 'offer', px: number, qty: number) => ({ side, px, qty, tMs: 0 });
  it('distinguishes no book, two-sided, one-sided and empty books', () => {
    const b = new DisplayBook();
    expect(bookState(b)).toBe('none');
    b.snapshot([up('bid', 100, 1), up('offer', 101, 1)]);
    expect(bookState(b)).toBe('two-sided');
    b.update(up('offer', 101, 0));
    expect(bookState(b)).toBe('no-asks');
    expect(b.buckets('bid', 1, 5)).toEqual([{ px: 100, qty: 1 }]); // the real side still buckets
    expect(b.buckets('offer', 1, 5)).toEqual([]);
    b.snapshot([up('offer', 101, 2)]);
    expect(bookState(b)).toBe('no-bids');
    b.snapshot([]);
    expect(bookState(b)).toBe('empty');
    b.snapshot([up('bid', 100, 1)]);
    b.valid = false; // e.g. after a sequence gap
    expect(bookState(b)).toBe('invalid');
  });
});
