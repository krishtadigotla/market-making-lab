// Price-ladder rows from a stream `book` frame, in exact integer units (no float sums).
import { decimals, fromUnits, group, toUnits, trimTo } from './decimal';
import { queueRange, type QuoteSide, type QuotesFrame } from './bot';
import type { BookFrame, Level } from './stream';

export const AGGS = ['0.01', '0.10', '1', '10'];

/** What the ladder says for each book state (stream.bookState). */
export const LADDER_LABEL = {
  none: 'No book yet', seeking: 'Seeking…', invalid: 'Book invalid — waiting for the next snapshot',
  empty: 'Book is empty: no bids or asks', 'no-asks': 'One-sided book: no asks', 'no-bids': 'One-sided book: no bids', 'two-sided': '',
} as const;


export type LadderRow = {
  key: string;           // bucket price in units, as a string (stable React key)
  price: string;         // display price, grouped
  bid: string | null; ask: string | null;   // exact summed size, or null when the bucket is empty
  cumB: number; cumA: number;               // cumulative depth from the touch (bar widths only)
  bidOut: boolean; askOut: boolean;         // past the deepest level the stream sent: unknown, not empty
  bidEdge: boolean; askEdge: boolean;       // the deepest bucket: may hold levels the stream cut off
  topBid: boolean; topAsk: boolean;
  ourBid: QuoteSide | null; ourAsk: QuoteSide | null;   // our resting order in this bucket (quotes frame)
};

export const queueText = (q: QuoteSide) => { const r = queueRange(q.queue_ahead); return r ? (r[0] === r[1] ? r[0] : `${r[0]}–${r[1]}`) : 'pending'; };

function bucket(levels: Level[], side: 'bid' | 'ask', agg: bigint, pd: number, sd: number): Map<bigint, bigint> {
  const out = new Map<bigint, bigint>();
  for (const [p, q] of levels) {
    const u = toUnits(p, pd);
    const k = side === 'bid' ? (u / agg) * agg : ((u + agg - 1n) / agg) * agg;
    out.set(k, (out.get(k) ?? 0n) + toUnits(q, sd));
  }
  return out;
}

/**
 * `n` rows centred on the mid between the touches. `center` is the bucket kept in the middle between calls (so the
 * ladder only recentres when the touch leaves the middle third); pass back the returned one.
 */
/** Where a spread too wide for the ladder is folded: after row `after`, `empty` price buckets with no size. */
export type LadderGap = { after: number; empty: number; spread: string; ours: { side: 'bid' | 'ask'; price: string }[] };

export function ladderRows(b: BookFrame, aggStr: string, n: number, center: bigint | null, quotes: QuotesFrame | null = null): { rows: LadderRow[]; center: bigint | null; aggOk: boolean; gap: LadderGap | null } {
  const all = [...b.bids, ...b.asks];
  if (!all.length) return { rows: [], center: null, aggOk: true, gap: null };
  const pd = Math.max(...all.map((l) => decimals(l[0]))), sd = Math.max(...all.map((l) => decimals(l[1])));
  if (decimals(aggStr.replace(/0+$/, '').replace(/\.$/, '')) > pd) return { rows: [], center, aggOk: false, gap: null };
  const agg = toUnits(trimTo(aggStr, 0), pd), adp = decimals(trimTo(aggStr, 0));
  const bm = bucket(b.bids, 'bid', agg, pd, sd), am = bucket(b.asks, 'ask', agg, pd, sd);
  const qd = Math.max(pd, quotes?.bid ? decimals(quotes.bid.price) : 0, quotes?.ask ? decimals(quotes.ask.price) : 0);
  const keyOf = (price: string, side: 'bid' | 'ask') => { const u = toUnits(price, qd) / 10n ** BigInt(qd - pd); return side === 'bid' ? (u / agg) * agg : ((u + agg - 1n) / agg) * agg; };
  const ourB = quotes?.bid ? keyOf(quotes.bid.price, 'bid') : null, ourA = quotes?.ask ? keyOf(quotes.ask.price, 'ask') : null;
  const bk = [...bm.keys()].sort((x, y) => (x < y ? 1 : -1)), ak = [...am.keys()].sort((x, y) => (x < y ? -1 : 1));
  // Centre on the mid bucket, so both touches stay on screen even when the spread is wide.
  const top = bk[0] != null && ak[0] != null ? ((bk[0] + ak[0]) / 2n / agg) * agg : ak[0] ?? bk[0];
  const half = BigInt(Math.floor(n / 2)), third = Math.floor(n / 3);
  let c = center ?? top;
  const idx = Number((c - top) / agg) + Math.floor(n / 2);
  if (idx < third || idx > n - third) c = top;
  // The kept centre is only a steadiness aid: if either touch would fall off the ladder, recentre.
  const off = (k: bigint | undefined) => k != null && (k > c + half * agg || k < c - (BigInt(n) - 1n - half) * agg);
  if (off(bk[0]) || off(ak[0])) c = top;
  const cum = (keys: bigint[], m: Map<bigint, bigint>) => { let s = 0n; const r = new Map<bigint, number>(); for (const k of keys) { s += m.get(k)!; r.set(k, Number(s) / 10 ** sd); } return r; };
  const cb = cum(bk, bm), ca = cum(ak, am);
  const deepB = bk[bk.length - 1], deepA = ak[ak.length - 1];
  const mk = (k: bigint): LadderRow => {
    const bq = bm.get(k), aq = am.get(k);
    return ({
      key: k.toString(), price: group(trimTo(fromUnits(k, pd), adp)),
      bid: bq == null ? null : fromUnits(bq, sd), ask: aq == null ? null : fromUnits(aq, sd),
      cumB: cb.get(k) ?? 0, cumA: ca.get(k) ?? 0,
      bidOut: deepB != null && k < deepB, askOut: deepA != null && k > deepA,
      bidEdge: k === deepB && agg > 1n, askEdge: k === deepA && agg > 1n,
      topBid: k === bk[0], topAsk: k === ak[0],
      ourBid: k === ourB ? quotes!.bid : null, ourAsk: k === ourA ? quotes!.ask : null,
    });
  };
  // A spread too wide for the ladder (it would leave under 3 rows of depth a side): show the asks down to the best ask, one gap row, then the bids from the best
  // bid, so both touches are always on screen. The gap row says how many empty prices it stands for.
  if (bk[0] != null && ak[0] != null && (ak[0] - bk[0]) / agg + 1n > BigInt(n - 6)) { // fewer than 3 depth rows a side otherwise
    const nA = Math.floor((n - 1) / 2), nB = n - 1 - nA;
    const rows: LadderRow[] = [];
    for (let i = nA - 1; i >= 0; i--) rows.push(mk(ak[0] + BigInt(i) * agg));
    for (let i = 0; i < nB; i++) { const k = bk[0] - BigInt(i) * agg; if (k <= 0n) break; rows.push(mk(k)); }
    const empty = (ak[0] - bk[0]) / agg - 1n;
    // Our quotes inside the folded spread have no row of their own: the gap row names them.
    const inside = (['bid', 'ask'] as const).filter((sd) => { const k = sd === 'bid' ? ourB : ourA; return k != null && k > bk[0] && k < ak[0]; }).map((sd) => ({ side: sd, price: group(quotes![sd]!.price) }));
    return { rows, center: null, aggOk: true, gap: { after: nA - 1, empty: Number(empty), spread: fromUnits(ak[0] - bk[0], pd), ours: inside } };
  }
  const rows: LadderRow[] = [];
  for (let i = 0n; i < BigInt(n); i++) {
    const k = c + (half - i) * agg;
    if (k <= 0n) break;
    rows.push(mk(k));
  }
  return { rows, center: c, aggOk: true, gap: null };
}
