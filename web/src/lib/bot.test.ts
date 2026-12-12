import { describe, expect, it } from 'vitest';
import { pendingNote, pnlIdentity, queueRange, sumDec, type FillFrame, type ModelPnl, type PnlFrame, type QuotesFrame, type RiskFrame } from './bot';
import { ladderRows } from './ladder';
import { StreamModel, type BookFrame, type Frame, type Hello } from './stream';

const T0 = 1_797_036_676_251_060;
const botHello = (verified = false): Hello => ({
  v: 1, type: 'hello', mode: 'replay', speed: 1, book_depth: 25, conflation_ms: 50, minor: 1, products: ['ETH-USD'],
  session: { id: 's', products: ['ETH-USD'], status: 'complete', started_us: T0, ended_us: T0 + 1, duration_s: 300.065, records: 4501, gaps: 0 },
  bot: {
    products: ['ETH-USD'], primary_model: 'probabilistic', models: ['probabilistic', 'pessimistic', 'optimistic'], fee_tiers: ['retail', 'top'],
    fee_table: { verified, retrieved: '2026-12-11', source: 'test' }, latency_ms: { order: 100, cancel: 100 },
    params: { 'ETH-USD': { quote_size: '0.05', max_position: '0.5', order_latency_ms: 100, cancel_latency_ms: 100, max_loss_usd: '50', risk_tier: 'top', skew_bps_per_unit: '1', min_half_spread_bps: '0', settle_s: 2 } },
    markout_horizons_s: [1, 5, 10, 30], adverse_horizon_s: 1, analysis_grid_ms: 50,
  },
});
const fill = (pos: number, id: number, model: FillFrame['model'] = 'probabilistic'): FillFrame => ({
  v: 1, type: 'fill', product: 'ETH-USD', release_pos: pos, ts_exch_us: T0 + pos, fill_id: id, model, order_id: 38, side: 'buy', price: '1451.05', size: '0.05',
  cause: 'trade_through', trade_id: '863033177', mid: '1451.1', fee: { retail: '0.362762', top: '0.000000' }, inventory_after: '0.05000000',
  queue_ahead_before: { probabilistic: '0', pessimistic: '0', optimistic: '0' }, book: null,
});
const mp = (o: Partial<ModelPnl> = {}): ModelPnl => ({
  inventory: '0.05000000', cash: '-72.552500', fills: 1, volume_usd: '72.552500', fees: { retail: '0.362762', top: '0.000000' },
  realized: { retail: '-0.362762', top: '0.000000' }, unrealized: '0.001000', total: { retail: '-0.361762', top: '0.001000' },
  components: { spread_capture: '0.002500', adverse_selection: '-0.001500', later_drift: '0.000000', gap_drift: '0.000000', bucketing: '0.000000' }, ...o,
});
const pnlFrame = (pos: number): PnlFrame => ({
  v: 1, type: 'pnl', product: 'ETH-USD', release_pos: pos, ts_exch_us: T0 + pos, mark_mid: '1451.07', adverse_pending: 0,
  models: { probabilistic: mp(), pessimistic: mp(), optimistic: mp() },
  band: { top: { min: '0.001000', min_model: 'probabilistic', max: '0.001000', max_model: 'optimistic', primary: '0.001000' } },
});
const quotes = (pos: number, bidPx: string | null, askPx: string | null): QuotesFrame => {
  const side = (price: string) => ({ order_id: 1, price, size: '0.05', remaining: '0.05', state: 'live' as const, queue_ahead: { probabilistic: '3.78652274', pessimistic: '4.1', optimistic: '0.5' } });
  return { v: 1, type: 'quotes', product: 'ETH-USD', release_pos: pos, ts_exch_us: T0 + pos * 1000, bid: bidPx ? side(bidPx) : null, ask: askPx ? side(askPx) : null };
};

describe('exact USD arithmetic', () => {
  it('sums decimal strings exactly, negatives and mixed precision included', () => {
    expect(sumDec(['0.1', '0.2'])).toBe('0.3'); // a float sum gives 0.30000000000000004
    expect(sumDec(['0.002500', '-0.001500', '-0.000000'])).toBe('0.001000');
    expect(sumDec(['-1.5', '0.25'])).toBe('-1.25');
  });

  it('checks the pnl identity total = Σ components − fees, per tier, within 1e-6 rounding per figure', () => {
    expect(pnlIdentity(mp(), 'top')).toEqual({ sum: '0.001000', total: '0.001000', ok: true });
    expect(pnlIdentity(mp(), 'retail').ok).toBe(true);
    expect(pnlIdentity(mp({ total: { retail: '-0.361762', top: '0.002000' } }), 'top').ok).toBe(false);
    // a maker rebate is a negative fee: it adds to the total
    expect(pnlIdentity(mp({ fees: { retail: '0', top: '-0.010000' }, total: { retail: '0.001000', top: '0.011000' } }), 'top').ok).toBe(true);
  });

  it('gives the queue-ahead range across the 3 fill models, null while the order is pending', () => {
    expect(queueRange({ probabilistic: '3.78652274', pessimistic: '4.1', optimistic: '0.5' })).toEqual(['0.5', '4.1']);
    expect(queueRange({ probabilistic: null, pessimistic: null, optimistic: null })).toBeNull();
  });
});

describe('StreamModel with the bot (v1.1)', () => {
  it('logs the bot on hello and flags unverified fees', () => {
    const m = new StreamModel();
    m.apply(botHello(false));
    expect(m.log.at(-1)).toMatchObject({ level: 'WARN' });
    expect(m.log.at(-1)!.msg).toContain('fees unverified');
    const v = new StreamModel(); v.apply(botHello(true));
    expect(v.log.at(-1)!.level).toBe('INFO');
  });

  it('attaches each markout to its fill and keeps fills per model', () => {
    const m = new StreamModel();
    m.apply(fill(78, 1)); m.apply(fill(78, 2, 'pessimistic'));
    m.apply({ v: 1, type: 'markout', product: 'ETH-USD', release_pos: 95, fill_id: 1, model: 'probabilistic', horizon_s: 1, mid: '1451.07', markout_usd: '0.001000', markout_bps: 0.1378, dropped: false });
    m.apply({ v: 1, type: 'markout', product: 'ETH-USD', release_pos: 99, fill_id: 1, model: 'probabilistic', horizon_s: 30, mid: null, markout_usd: null, markout_bps: null, dropped: true });
    expect(m.bot.fills.map((f) => f.model)).toEqual(['probabilistic', 'pessimistic']);
    const mk = m.bot.markouts.get('probabilistic:1')!;
    expect(mk[1].markout_bps).toBe(0.1378);
    expect(mk[30].dropped).toBe(true);
    expect(m.bot.markouts.has('pessimistic:2')).toBe(false);
  });

  it('turns alerts into event-log entries with their level and code', () => {
    const m = new StreamModel();
    m.apply({ v: 1, type: 'alert', ts_exch_us: T0, release_pos: 5, level: 'halt', code: 'FEED_GAP', product: 'ETH-USD', message: 'orders pulled' });
    m.apply({ v: 1, type: 'alert', ts_exch_us: T0, release_pos: 6, level: 'info', code: 'POST_ONLY_REJECT', product: 'ETH-USD', message: 'rejected' });
    expect(m.log.map((l) => [l.level, l.code])).toEqual([['HALT', 'FEED_GAP'], ['INFO', 'POST_ONLY_REJECT']]);
  });

  it('keeps the kill state from risk frames', () => {
    const m = new StreamModel();
    const risk: RiskFrame = { v: 1, type: 'risk', ts_exch_us: T0, release_pos: 9, kill: { engaged: true, reason: 'user', since_us: T0, by: 'user' },
      products: { 'ETH-USD': { inventory: { probabilistic: '0.05', pessimistic: '0', optimistic: '0.1' }, max_position: '0.5', notional_usd: '72.55', pnl_min: '0', quoting: { bid: false, ask: false }, halted: 'kill' } } };
    m.apply(risk);
    expect(m.bot.risk?.kill.engaged).toBe(true);
    expect(m.bot.risk?.products['ETH-USD'].halted).toBe('kill');
  });

  it('seeking back drops bot frames at or after the target; frames in flight are ignored', () => {
    const m = new StreamModel();
    m.apply(fill(10, 1)); m.apply(fill(50, 2)); m.apply(pnlFrame(50)); m.apply(quotes(50, '1451.19', '1451.34'));
    m.apply({ v: 1, type: 'markout', product: 'ETH-USD', release_pos: 60, fill_id: 1, model: 'probabilistic', horizon_s: 1, mid: '1', markout_usd: '0', markout_bps: 0, dropped: false });
    m.seek(40);
    expect(m.bot.fills.map((f) => f.fill_id)).toEqual([1]);
    expect(m.bot.pnl['ETH-USD']).toBeUndefined();
    expect(m.bot.quotes['ETH-USD']).toBeUndefined();
    expect(m.bot.markouts.size).toBe(0);
    m.apply(fill(55, 3)); // sent before the server saw the seek
    expect(m.bot.fills).toHaveLength(1);
  });

  it('a forward seek ignores bot frames still in flight from before it (QA 2026-12-12)', () => {
    const m = new StreamModel();
    m.apply(fill(10, 1)); m.apply(pnlFrame(10));
    m.seek(5000);
    m.apply(fill(12, 2)); m.apply(pnlFrame(12)); // sent before the server saw the seek
    expect(m.bot.fills).toEqual([]); // a forward seek clears past fills; the stale one is not applied
    expect(m.bot.pnl['ETH-USD']?.release_pos).toBe(10); // kept until the answer replaces it; the stale one is not applied
  });

  it('a forward seek clears Our fills and their markouts; a backward seek keeps the fills before the target (QA run 2, ISSUE-005)', () => {
    const m = new StreamModel();
    m.apply(fill(10, 1)); m.apply(fill(20, 2));
    m.apply({ v: 1, type: 'markout', product: 'ETH-USD', release_pos: 25, fill_id: 1, model: 'probabilistic', horizon_s: 1, mid: '1', markout_usd: '0', markout_bps: 0, dropped: false });
    m.seek(5000);
    expect(m.bot.fills).toEqual([]);
    expect(m.bot.markouts.size).toBe(0);
    m.apply(fill(4999, 3)); // the stream after the seek's answer
    expect(m.bot.fills.map((f) => f.fill_id)).toEqual([3]);
    const b = new StreamModel();
    b.apply(fill(10, 1)); b.apply(fill(20, 2));
    b.seek(15);
    expect(b.bot.fills.map((f) => f.fill_id)).toEqual([1]);
  });

  it('the later-drift pending note is a short row of its own, not part of the label (QA run 2, ISSUE-004)', () => {
    expect(pendingNote(0, 1)).toBeNull();
    expect(pendingNote(null, 1)).toBeNull();
    expect(pendingNote(1, 1)).toBe('↳ holds 1 fill < 1 s');
    expect(pendingNote(12, 1)).toBe('↳ holds 12 fills < 1 s');
  });

  it('a forward seek leaves a hole in our quote line', () => {
    const m = new StreamModel();
    m.apply(quotes(10, '1451.19', '1451.34'));
    m.seek(5000);
    expect(m.bot.quoteSeries['ETH-USD'].at(-1)).toMatchObject({ bid: null, ask: null, pos: 5000 });
  });

  it('ignores frame types it does not know (v1.1 rule: additive changes must not break the UI)', () => {
    const m = new StreamModel();
    m.apply({ v: 1, type: 'news', release_pos: 3, headline: 'x' } as unknown as Frame);
    expect(m.log).toEqual([]);
    expect(m.error).toBeNull();
  });
});

describe('ladder shows our resting orders', () => {
  const book: BookFrame = { v: 1, type: 'book', product: 'ETH-USD', release_pos: 6, ts_exch_us: T0, bids: [['1451.19', '3.78652274'], ['1451.13', '3.78652274']], asks: [['1451.31', '6.20133362'], ['1451.4', '1.5']], best_bid: '1451.19', best_ask: '1451.31', mid: '1451.25', spread: '0.12', valid: true };
  it('marks the buckets holding our bid and ask, even where the market has no size', () => {
    const { rows } = ladderRows(book, '0.01', 40, null, quotes(6, '1451.19', '1451.34'));
    expect(rows.find((r) => r.ourBid)?.price).toBe('1,451.19');
    const a = rows.find((r) => r.ourAsk)!;
    expect(a.price).toBe('1,451.34');
    expect(a.ask).toBeNull();
    expect(rows.filter((r) => r.ourBid || r.ourAsk)).toHaveLength(2);
  });
});
