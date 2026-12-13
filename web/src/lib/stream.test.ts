import { describe, expect, it } from 'vitest';
import { fromUnits, group, microprice, toUnits, trimTo } from './decimal';
import { ladderRows } from './ladder';
import { StreamModel, bookState, type BookFrame, type Level } from './stream';

const T0 = 1_797_000_000_000_000; // µs
const book = (pos: number, bids: Level[], asks: Level[], valid = true, dt = 0): BookFrame => ({
  v: 1, type: 'book', product: 'BTC-USD', release_pos: pos, ts_exch_us: T0 + dt,
  bids, asks, best_bid: bids[0]?.[0] ?? null, best_ask: asks[0]?.[0] ?? null,
  mid: bids[0] && asks[0] ? fromUnits((toUnits(bids[0][0], 2) + toUnits(asks[0][0], 2)) * 5n, 3) : null,
  spread: null, valid,
});
const status = (pos: number, feed = 'replay' as const) => ({ v: 1 as const, type: 'status' as const, feed, ts_exch_us: T0, release_pos: pos, latency_ms: null, playing: true, speed: 1, progress: 0 });

describe('decimal strings stay exact', () => {
  it('round-trips units and groups digits without floats', () => {
    expect(toUnits('46440.34', 2)).toBe(4644034n);
    expect(fromUnits(toUnits('0.00061227', 8), 8)).toBe('0.00061227');
    expect(fromUnits(-5n, 2)).toBe('-0.05');
    expect(group('46440.34')).toBe('46,440.34');
    expect(trimTo('46440.00', 0)).toBe('46440');
    expect(() => toUnits('1e3', 2)).toThrow();
  });
  it('rounds the microprice exactly (a float sum would print 0.30000000000000004-style noise)', () => {
    // (100.00·3 + 100.10·1) / 4 = 100.025
    expect(microprice('100.00', '1', '100.10', '3', 3)).toBe('100.025');
    expect(microprice('0.10', '0.00000001', '0.20', '0.00000002', 3)).toBe('0.133'); // 0.1333… rounds down
    expect(microprice('1.00', '0', '1.01', '0', 3)).toBeNull();
  });
});

describe('StreamModel', () => {
  it('keeps the latest book and adds a chart point only for valid two-sided books', () => {
    const m = new StreamModel();
    m.apply(book(5, [['100.00', '1']], [['100.10', '3']]));
    m.apply(book(6, [['100.00', '1']], [], true, 50_000));
    expect(m.series).toHaveLength(1);
    expect(m.series[0]).toMatchObject({ midS: '100.050', microS: '100.025', pos: 5, t: T0 / 1000 });
    expect(m.book?.release_pos).toBe(6);
  });

  it('logs a gap, breaks the chart line and closes the gap window at the next valid book', () => {
    const m = new StreamModel();
    m.apply(book(1, [['100.00', '1']], [['100.10', '1']]));
    m.apply({ v: 1, type: 'gap', release_pos: 2, ts_exch_us: T0 + 10_000, reason: 'sequence gap: expected 5, got 9' });
    m.apply(book(3, [], [], false, 20_000));
    expect(bookState(m.book)).toBe('invalid');
    expect(m.gaps[0].t1).toBeNull();
    m.apply(book(4, [['100.00', '1']], [['100.10', '1']], true, 90_000));
    expect(m.gaps[0]).toMatchObject({ t0: (T0 + 10_000) / 1000, t1: (T0 + 90_000) / 1000 });
    expect(m.series.map((p) => ('brk' in p ? 'brk' : p.pos))).toEqual([1, 'brk', 4]);
    expect(m.log.map((l) => l.level)).toContain('WARN');
    expect(m.log.some((l) => l.msg.includes('expected 5, got 9'))).toBe(true);
  });

  it('seeking back drops what came at or after the target, and ignores frames already in flight', () => {
    const m = new StreamModel();
    m.apply(book(10, [['100.00', '1']], [['100.10', '1']]));
    m.apply({ v: 1, type: 'trades', product: 'BTC-USD', release_pos: 11, ts_exch_us: T0, trades: [{ id: 'a', ts_exch_us: T0, price: '100.10', size: '0.1', aggressor: 'buy' }] });
    m.apply(book(20, [['100.00', '2']], [['100.10', '1']], true, 1000));
    m.seek(11);
    expect(m.trades).toEqual([]);
    expect(m.series.map((p) => p.pos)).toEqual([10]);
    expect(bookState(m.book, m.seekingTo != null)).toBe('seeking');
    m.apply(book(21, [['999.00', '1']], [['999.10', '1']])); // sent before the server saw the seek
    expect(m.book?.release_pos).toBe(20);
    m.apply(book(10, [['100.00', '1']], [['100.10', '1']])); // the seek's answer
    m.apply(status(10));
    expect(m.seekingTo).toBeNull();
    expect(m.book?.release_pos).toBe(10);
  });

  it('a forward seek ignores frames still in flight from before it, and stays "seeking" until its answer (QA 2026-12-12)', () => {
    // Seen at 64x on a 2-hour session: seeking from msg ~40 to the end, stale frames (pos < target) arrived
    // before the server's answer, cleared "seeking" at once and mixed the old position into the panels.
    const m = new StreamModel();
    m.apply(book(40, [['100.00', '1']], [['100.10', '1']]));
    m.seek(98_756);
    m.apply(book(41, [['101.00', '1']], [['101.10', '1']])); // sent before the server saw the seek
    m.apply(status(42));
    m.apply({ v: 1, type: 'trades', product: 'BTC-USD', release_pos: 43, ts_exch_us: T0, trades: [{ id: 'z', ts_exch_us: T0, price: '101.10', size: '0.1', aggressor: 'buy' }] });
    expect(m.seekingTo).toBe(98_756);
    expect(bookState(m.book, m.seekingTo != null)).toBe('seeking');
    expect(m.book?.release_pos).toBe(40);
    expect(m.trades).toEqual([]);
    expect(m.pos).toBe(98_755);
    m.apply(book(98_755, [['105.00', '1']], [['105.10', '1']], true, 60_000_000)); // the seek's answer: target - 1
    expect(m.seekingTo).toBeNull();
    expect(m.book?.release_pos).toBe(98_755);
  });

  it('a forward seek clears Time & sales; a backward seek keeps the trades before the target (QA run 2, ISSUE-005)', () => {
    const tr = (pos: number, id: string) => ({ v: 1 as const, type: 'trades' as const, product: 'BTC-USD', release_pos: pos, ts_exch_us: T0, trades: [{ id, ts_exch_us: T0, price: '100.10', size: '0.1', aggressor: 'buy' as const }] });
    const m = new StreamModel();
    m.apply(book(5, [['100.00', '1']], [['100.10', '1']])); m.apply(tr(6, 'a')); m.apply(tr(8, 'b'));
    m.seek(5000);
    expect(m.trades).toEqual([]);
    const b = new StreamModel();
    b.apply(book(5, [['100.00', '1']], [['100.10', '1']])); b.apply(tr(6, 'a')); b.apply(tr(8, 'b'));
    b.seek(7);
    expect(b.trades.map((t) => t.id)).toEqual(['a']);
  });

  it('a forward seek to the very end accepts an answer a few records short of the target (trailing markers)', () => {
    const m = new StreamModel();
    m.apply(book(40, [['100.00', '1']], [['100.10', '1']]));
    m.seek(5000);
    m.apply(book(4998, [['105.00', '1']], [['105.10', '1']], true, 60_000_000));
    expect(m.seekingTo).toBeNull();
    expect(m.book?.release_pos).toBe(4998);
  });

  it('stepping past the end of a recording still gets its answer (regression: the target grew without bound)', () => {
    // Found by /gstack-ship review 2026-12-12: each → at the end sent seek(pos + 2) with pos = target − 1, so the
    // target climbed past the last record until the forward-seek filter dropped every answer ("Seeking…" forever).
    const m = new StreamModel();
    m.apply({ v: 1, type: 'hello', mode: 'replay', products: ['BTC-USD'], speed: 1, book_depth: 25, conflation_ms: 50,
      session: { id: 's', products: ['BTC-USD'], status: 'complete', started_us: T0, ended_us: T0 + 1, duration_s: 1, records: 100, gaps: 0 } });
    m.apply(book(99, [['100.00', '1']], [['100.10', '1']]));
    for (let i = 0; i < 80; i++) {
      m.seek(m.pos + 2); // what the → key sends
      m.apply(book(99, [['100.00', '1']], [['100.10', '1']])); // the server answers at the last record
      m.apply(status(99, 'ended' as 'replay'));
      expect(m.seekingTo).toBeNull();
    }
  });

  it('a forward seek leaves a hole in the chart rather than a line across unseen data', () => {
    const m = new StreamModel();
    m.apply(book(1, [['100.00', '1']], [['100.10', '1']]));
    m.seek(5000);
    m.apply(book(4999, [['105.00', '1']], [['105.10', '1']], true, 60_000_000));
    expect(m.series.map((p) => ('brk' in p ? 'brk' : p.pos))).toEqual([1, 'brk', 4999]);
  });
});

describe('bookState (what the ladder shows)', () => {
  it('distinguishes no book, seeking, invalid, empty, one-sided and two-sided', () => {
    expect(bookState(null)).toBe('none');
    expect(bookState(book(1, [['1.00', '1']], [['1.01', '1']]), true)).toBe('seeking');
    expect(bookState(book(1, [], [], false))).toBe('invalid');
    expect(bookState(book(1, [], []))).toBe('empty');
    expect(bookState(book(1, [['1.00', '1']], []))).toBe('no-asks');
    expect(bookState(book(1, [], [['1.01', '1']]))).toBe('no-bids');
    expect(bookState(book(1, [['1.00', '1']], [['1.01', '1']]))).toBe('two-sided');
  });
});

describe('ladderRows', () => {
  const b = book(1,
    [['46440.34', '0.50000000'], ['46440.10', '0.25000000'], ['46439.99', '1.00000000']],
    [['46440.35', '0.10000000'], ['46441.20', '0.00061227']]);

  it('groups sizes exactly into price buckets (bids floor, asks ceil)', () => {
    const { rows } = ladderRows(b, '1', 7, null);
    const at = (p: string) => rows.find((r) => r.price === p)!;
    expect(at('46,440').bid).toBe('0.75000000');
    expect(at('46,439').bid).toBe('1.00000000');
    expect(at('46,441').ask).toBe('0.10000000');
    expect(at('46,442').ask).toBe('0.00061227');
    expect(at('46,440').topBid && at('46,441').topAsk).toBe(true);
  });

  it('marks rows past the deepest streamed level as unknown, not empty', () => {
    const { rows } = ladderRows(b, '1', 9, null);
    const at = (p: string) => rows.find((r) => r.price === p)!;
    expect(at('46,438').bidOut).toBe(true);
    expect(at('46,439').bidOut).toBe(false);
    expect(at('46,439').bidEdge).toBe(true);
    expect(at('46,443').askOut).toBe(true);
  });

  it('shows the side that exists on a one-sided book', () => {
    const { rows } = ladderRows(book(1, [['100.00', '1'], ['99.00', '2']], []), '0.01', 5, null);
    expect(rows.find((r) => r.topBid)?.price).toBe('100.00');
    expect(rows.every((r) => r.ask == null)).toBe(true);
  });

  it('refuses a grouping finer than the price tick', () => {
    expect(ladderRows(book(1, [['100', '1']], [['101', '1']]), '0.01', 5, null).aggOk).toBe(false);
  });
});

describe('ladder centring', () => {
  it('keeps both touches on screen when the spread is wider than half the ladder', () => {
    const b = book(1, [['1451.92', '1'], ['1451.91', '1']], [['1452.10', '1'], ['1452.11', '1']]);
    const { rows } = ladderRows(b, '0.01', 22, null); // spread is 18 ticks
    expect(rows.some((r) => r.topBid)).toBe(true);
    expect(rows.some((r) => r.topAsk)).toBe(true);
  });
});

describe('feed gaps and long sessions (found replaying the 2-hour BTC session)', () => {
  it('marks the book invalid on a gap frame, even though the server sends no new book frame', () => {
    const m = new StreamModel();
    m.apply(book(1, [['100.00', '1']], [['100.10', '1']]));
    m.apply({ v: 1, type: 'gap', release_pos: 2, ts_exch_us: T0 + 10, reason: 'disconnect: idle 10s' });
    expect(bookState(m.book)).toBe('invalid');
    m.apply(book(9, [['100.00', '1']], [['100.10', '1']]));
    expect(bookState(m.book)).toBe('two-sided');
  });

  it('counts every alert, and evicts INFO entries before warnings when the log is full', () => {
    const m = new StreamModel();
    m.apply({ v: 1, type: 'alert', ts_exch_us: T0, release_pos: 1, level: 'warn', code: 'FEED_GAP', product: 'BTC-USD', message: 'gap' });
    for (let i = 0; i < 2000; i++) m.apply({ v: 1, type: 'alert', ts_exch_us: T0, release_pos: 2 + i, level: 'info', code: 'POST_ONLY_REJECT', product: 'BTC-USD', message: 'r' });
    expect(m.counts).toMatchObject({ WARN: 1, INFO: 2000 });
    expect(m.log.length).toBeLessThanOrEqual(500);
    expect(m.log.some((l) => l.code === 'FEED_GAP')).toBe(true);
  });
});
