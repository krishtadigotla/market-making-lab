import { describe, expect, it } from 'vitest';
import { ladderRows } from './ladder';
import type { BookFrame, Level } from './stream';

const book = (bids: Level[], asks: Level[]): BookFrame => ({
  v: 1, type: 'book', product: 'ETH-USD', ts_exch_us: 1, release_pos: 1, bids, asks,
  best_bid: bids[0]?.[0] ?? null, best_ask: asks[0]?.[0] ?? null, mid: null, spread: null, valid: true,
} as BookFrame);

describe('ladder keeps the touches on screen (design review 2026-12-12, 2-hour ETH replay)', () => {
  it('recentres when a kept centre would leave the best bid below the last row', () => {
    // Seen on screen: a 17-row ladder kept centre 1459.40 (rows 1459.48 … 1459.32) while the bid dropped to 1459.31.
    const first = ladderRows(book([['1459.39', '1']], [['1459.41', '1']]), '0.01', 17, null);
    expect(first.center).toBe(145940n);
    const { rows } = ladderRows(book([['1459.31', '1']], [['1459.41', '1']]), '0.01', 17, first.center);
    expect(rows.some((r) => r.topBid)).toBe(true);
    expect(rows.some((r) => r.topAsk)).toBe(true);
  });
  it('still holds the centre while both touches stay in the middle third', () => {
    const first = ladderRows(book([['1459.39', '1']], [['1459.41', '1']]), '0.01', 17, null);
    const again = ladderRows(book([['1459.40', '1']], [['1459.42', '1']]), '0.01', 17, first.center);
    expect(again.center).toBe(first.center);
  });
  it('folds a spread wider than the ladder into one gap row, both touches on screen', () => {
    // Seen on screen at 04:45:48 in the 2-hour ETH replay: bid 1462.98, ask 1463.19 (21 ticks) on a 17-row ladder showed neither.
    const { rows, gap } = ladderRows(book([['1462.98', '1'], ['1462.97', '2']], [['1463.19', '3'], ['1463.20', '4']]), '0.01', 17, null);
    expect(rows.length + 1).toBe(17);
    expect(rows.some((r) => r.topBid)).toBe(true);
    expect(rows.some((r) => r.topAsk)).toBe(true);
    expect(gap).toEqual({ after: 7, empty: 20, spread: '0.21', ours: [] });
    expect(rows[gap!.after].topAsk).toBe(true);
    expect(rows[gap!.after + 1].topBid).toBe(true);
  });
  it('folds once the spread would leave fewer than 3 depth rows a side (16 ticks on 17 rows showed only the touches)', () => {
    const { rows, gap } = ladderRows(book([['1462.89', '1'], ['1462.88', '1']], [['1463.05', '1'], ['1463.06', '1']]), '0.01', 17, null);
    expect(gap?.empty).toBe(15);
    expect(rows.filter((r) => r.ask != null).length).toBe(2);
    expect(rows.filter((r) => r.bid != null).length).toBe(2);
  });
  it('names our quote when it sits inside the folded spread', () => {
    const q = { bid: { price: '1462.90', size: '0.05', remaining: '0.05', state: 'pending', queue_ahead: null }, ask: null } as unknown as Parameters<typeof ladderRows>[4];
    const { gap } = ladderRows(book([['1462.89', '1']], [['1463.05', '1']]), '0.01', 17, null, q);
    expect(gap?.ours).toEqual([{ side: 'bid', price: '1,462.90' }]);
  });
});
