import { describe, expect, it } from 'vitest';
import { bookDecimals, group, padTo } from './decimal';
import { searchFor, sessionFromSearch, sourceFromSearch } from './source';

describe('tape columns line up without changing any figure (design review 2026-12-12)', () => {
  it('pads prices and sizes with zeros only', () => {
    expect(group(padTo('1459.4', 2))).toBe('1,459.40');
    expect(padTo('0.05', 8)).toBe('0.05000000');
    expect(padTo('1460', 2)).toBe('1460.00');
    expect(padTo('-0.1', 3)).toBe('-0.100');
  });
  it('never drops digits from a figure with more decimals than the column', () => {
    expect(padTo('0.04956038', 2)).toBe('0.04956038');
    expect(padTo('1459.385', 2)).toBe('1459.385');
  });
  it('takes the column widths from the book frame', () => {
    expect(bookDecimals([['1459.46', '3.68147911'], ['1459.4', '1.5']])).toEqual({ price: 2, size: 8 });
    expect(bookDecimals([])).toEqual({ price: 0, size: 0 });
  });
});

describe('the URL names the replayed session', () => {
  it('reads ?session= for a replay', () => {
    expect(sessionFromSearch('?session=20261212T043347Z-eth-usd')).toBe('20261212T043347Z-eth-usd');
    expect(sourceFromSearch('?session=20261212T043347Z-eth-usd').mode).toBe('replay');
    expect(sessionFromSearch('')).toBeNull();
  });
  it('writes the session for a replay and mode/product for live, never both', () => {
    expect(searchFor({ kind: 'replay', session: 'S1' }, '?mode=live&product=BTC-USD')).toBe('?session=S1');
    expect(searchFor({ kind: 'live', product: 'BTC-USD' }, '?session=S1')).toBe('?mode=live&product=BTC-USD');
    expect(searchFor({ kind: 'replay', session: 'S1' }, '?debug=1')).toBe('?debug=1&session=S1');
  });
  it('round-trips', () => {
    const q = searchFor({ kind: 'replay', session: '20261212T043347Z-eth-usd' }, '');
    expect(sessionFromSearch(q)).toBe('20261212T043347Z-eth-usd');
  });
});
