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
});
