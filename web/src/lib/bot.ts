// Stream format v1.1: the bot's frames (docs/designs/market-making-lab-v2.md, "stream format v1.1").
// All USD figures are decimal strings; sums and checks here are exact (integer units).

import { decimals, fromUnits, toUnits } from './decimal';
import type { Level } from './stream';

export type Model = 'probabilistic' | 'pessimistic' | 'optimistic';
export type PerTier = Record<string, string>;
export type PerModel<T> = Record<string, T>;

export type BotParams = {
  quote_size: string; max_position: string; order_latency_ms: number; cancel_latency_ms: number;
  max_loss_usd: string; risk_tier: string; skew_bps_per_unit: string; min_half_spread_bps: string; settle_s: number;
};
export type BotHello = {
  products: string[]; primary_model: Model; models: Model[]; fee_tiers: string[];
  fee_table: { verified: boolean; retrieved: string | null; source: string | null; override?: unknown };
  latency_ms: { order: number; cancel: number };
  params: Record<string, BotParams>;
  markout_horizons_s: number[]; adverse_horizon_s: number; analysis_grid_ms: number;
};

export type QuoteSide = { order_id: number; price: string; size: string; remaining: string; state: 'pending' | 'live' | 'cancelling'; queue_ahead: PerModel<string | null> };
export type QuotesFrame = { v: 1; type: 'quotes'; product: string; release_pos: number; ts_exch_us: number | null; bid: QuoteSide | null; ask: QuoteSide | null };
export type FillFrame = {
  v: 1; type: 'fill'; product: string; release_pos: number; ts_exch_us: number | null; fill_id: number; model: Model; order_id: number;
  side: 'buy' | 'sell'; price: string; size: string; cause: 'at_price' | 'trade_through'; trade_id: string; mid: string;
  fee: PerTier; inventory_after: string; queue_ahead_before: PerModel<string | null>; book: { bids: Level[]; asks: Level[] } | null;
};
export type MarkoutFrame = { v: 1; type: 'markout'; product: string; release_pos: number; fill_id: number; model: Model; horizon_s: number; mid: string | null; markout_usd: string | null; markout_bps: number | null; dropped: boolean };
export type Components = { spread_capture: string; adverse_selection: string; later_drift: string; gap_drift: string; bucketing: string };
export type ModelPnl = { inventory: string; cash: string; fills: number; volume_usd: string; fees: PerTier; realized: PerTier; unrealized: string; total: PerTier; components: Components };
export type Band = { min: string; min_model: Model; max: string; max_model: Model; primary: string };
export type PnlFrame = { v: 1; type: 'pnl'; product: string; release_pos: number; ts_exch_us: number | null; mark_mid: string | null; models: PerModel<ModelPnl>; band: Record<string, Band>; adverse_pending: number };
export type Bucket = { n: number; mean_bps: Record<string, number | null>; ci95_bps: Record<string, [number, number] | null> };
export type MarkoutsFrame = { v: 1; type: 'markouts'; product: string; release_pos: number; model: Model; grouping: string; buckets: Record<'all' | 'small' | 'medium' | 'large', Bucket> };
export type DeskFrame = {
  v: 1; type: 'desk'; product: string; release_pos: number; model: Model; tier: string; fills: number; fill_rate_per_min: number;
  edge_per_fill_bps: number | null; two_sided_uptime: number | null; fees_bps: number | null; pnl_per_1m: number | null;
  sharpe_1s: number | null; max_drawdown_usd: string | null; realized_vol_bps: number | null;
};
export type RiskProduct = { inventory: PerModel<string>; max_position: string; notional_usd: string; pnl_min: string; quoting: { bid: boolean; ask: boolean }; halted: null | 'kill' | 'feed_gap' | 'settle' | 'book_invalid' };
export type RiskFrame = { v: 1; type: 'risk'; ts_exch_us: number | null; release_pos: number; kill: { engaged: boolean; reason: string | null; since_us: number | null; by: 'user' | 'max_loss' | null }; products: Record<string, RiskProduct> };
export type AlertFrame = { v: 1; type: 'alert'; ts_exch_us: number | null; release_pos: number; level: 'info' | 'warn' | 'halt'; code: string; product: string | null; message: string };
export type BotFrame = QuotesFrame | FillFrame | MarkoutFrame | PnlFrame | MarkoutsFrame | DeskFrame | RiskFrame | AlertFrame;

export const BOT_TYPES = new Set(['quotes', 'fill', 'markout', 'pnl', 'markouts', 'desk', 'risk', 'alert']);

/** Exact sum of decimal strings, as a decimal string with the widest input precision. */
export function sumDec(xs: string[]): string {
  const d = Math.max(0, ...xs.map(decimals));
  return fromUnits(xs.reduce((a, x) => a + toUnits(x, d), 0n), d);
}
export const sign = (s: string | null | undefined): -1 | 0 | 1 => (!s ? 0 : s.startsWith('-') ? -1 : /[1-9]/.test(s) ? 1 : 0);

/**
 * The pnl frame's identity: total[tier] = Σ components − fees[tier]. Each figure is rounded to
 * 1e-6 on the server, so up to one rounding unit per figure (6) is allowed.
 */
/**
 * The note under "later drift" while some fills are younger than the adverse-selection horizon. It is its own
 * table row: inside the label it widened the PnL components table past the rail at 1280 px and clipped the USD column.
 */
export function pendingNote(pending: number | null | undefined, horizonS: number): string | null {
  return pending ? `↳ holds ${pending} fill${pending === 1 ? '' : 's'} < ${horizonS} s` : null;
}

export function pnlIdentity(m: ModelPnl, tier: string): { sum: string; total: string; ok: boolean } {
  const c = m.components;
  const sum = sumDec([c.spread_capture, c.adverse_selection, c.later_drift, c.gap_drift, c.bucketing, '-' + m.fees[tier]].map((s) => s.replace(/^--/, '')));
  const total = m.total[tier];
  const d = Math.max(decimals(sum), decimals(total));
  const diff = toUnits(sum, d) - toUnits(total, d);
  const tol = 6n * 10n ** BigInt(Math.max(0, d - 6));
  return { sum, total, ok: (diff < 0n ? -diff : diff) <= tol };
}

/** min … max of the queue ahead across the three fill models (null while the order is pending). */
export function queueRange(q: PerModel<string | null>): [string, string] | null {
  const v = Object.values(q).filter((x): x is string => x != null);
  if (!v.length) return null;
  const d = Math.max(...v.map(decimals));
  const s = [...v].sort((a, b) => { const x = toUnits(a, d), y = toUnits(b, d); return x < y ? -1 : x > y ? 1 : 0; });
  return [s[0], s[s.length - 1]];
}

export type QuotePoint = { t: number; pos: number; bid: number | null; ask: number | null };
const KEEP_FILLS = 2000, KEEP_QUOTES = 200_000;

/** The bot's latest state, from v1.1 frames. Single-product sessions are the norm; maps are keyed by product anyway. */
export class BotState {
  quotes: Record<string, QuotesFrame> = {};
  fills: FillFrame[] = [];
  /** `${model}:${fill_id}` → horizon_s → markout */
  markouts = new Map<string, Record<number, MarkoutFrame>>();
  pnl: Record<string, PnlFrame> = {};
  agg: Record<string, MarkoutsFrame> = {};
  desk: Record<string, DeskFrame> = {};
  risk: RiskFrame | null = null;
  quoteSeries: Record<string, QuotePoint[]> = {};
  /** Bumped on every fill/markout change, so views can tell when to re-render. */
  rev = 0;

  apply(f: BotFrame): void {
    if (f.type === 'fill' || f.type === 'markout') this.rev++;
    switch (f.type) {
      case 'quotes': {
        this.quotes[f.product] = f;
        if (f.ts_exch_us != null) {
          const s = (this.quoteSeries[f.product] ??= []);
          s.push({ t: f.ts_exch_us / 1000, pos: f.release_pos, bid: f.bid ? parseFloat(f.bid.price) : null, ask: f.ask ? parseFloat(f.ask.price) : null });
          if (s.length > KEEP_QUOTES) s.splice(0, s.length - KEEP_QUOTES);
        }
        return;
      }
      case 'fill':
        this.fills.push(f);
        if (this.fills.length > KEEP_FILLS) this.fills.splice(0, this.fills.length - KEEP_FILLS);
        return;
      case 'markout': {
        const k = `${f.model}:${f.fill_id}`;
        const r = this.markouts.get(k) ?? {};
        r[f.horizon_s] = f;
        this.markouts.set(k, r);
        return;
      }
      case 'pnl': this.pnl[f.product] = f; return;
      case 'markouts': this.agg[f.product] = f; return;
      case 'desk': this.desk[f.product] = f; return;
      case 'risk': this.risk = f; return;
      case 'alert': return; // goes to the event log (StreamModel)
    }
  }

  /** Drop everything at or after `target` (it streams again after the seek). */
  seek(target: number, forward = false): void {
    this.rev++;
    this.fills = forward ? [] : this.fills.filter((x) => x.release_pos < target); // forward: see StreamModel.seek
    if (forward) this.markouts.clear();
    for (const [k, r] of this.markouts) {
      for (const h of Object.keys(r)) if (r[+h].release_pos >= target) delete r[+h];
      if (!Object.keys(r).length) this.markouts.delete(k);
    }
    const before = <T extends { release_pos: number }>(o: Record<string, T>) => { for (const k of Object.keys(o)) if (o[k].release_pos >= target) delete o[k]; };
    before(this.quotes); before(this.pnl); before(this.agg); before(this.desk);
    if (this.risk && this.risk.release_pos >= target) this.risk = null;
    for (const k of Object.keys(this.quoteSeries)) {
      const s = this.quoteSeries[k].filter((p) => p.pos < target);
      if (forward && s.length) s.push({ t: s[s.length - 1].t, pos: target, bid: null, ask: null }); // a hole, not a line across unseen data
      this.quoteSeries[k] = s;
    }
  }
}
