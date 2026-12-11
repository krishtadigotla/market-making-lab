// Price-ladder rows from a stream `book` frame, in exact integer units (no float sums).
import { decimals, fromUnits, group, toUnits, trimTo } from './decimal';
import type { BookFrame, Level } from './stream';

export const AGGS = ['0.01', '0.10', '1', '10'];

export type LadderRow = {
  key: string;           // bucket price in units, as a string (stable React key)
  price: string;         // display price, grouped
  bid: string | null; ask: string | null;   // exact summed size, or null when the bucket is empty
  cumB: number; cumA: number;               // cumulative depth from the touch (bar widths only)
  bidOut: boolean; askOut: boolean;         // past the deepest level the stream sent: unknown, not empty
  bidEdge: boolean; askEdge: boolean;       // the deepest bucket: may hold levels the stream cut off
  topBid: boolean; topAsk: boolean;
};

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
 * `n` rows centred on the touch. `center` is the bucket kept in the middle between calls (so the
 * ladder only recentres when the touch leaves the middle third); pass back the returned one.
 */
export function ladderRows(b: BookFrame, aggStr: string, n: number, center: bigint | null): { rows: LadderRow[]; center: bigint | null; aggOk: boolean } {
  const all = [...b.bids, ...b.asks];
  if (!all.length) return { rows: [], center: null, aggOk: true };
  const pd = Math.max(...all.map((l) => decimals(l[0]))), sd = Math.max(...all.map((l) => decimals(l[1])));
  if (decimals(aggStr.replace(/0+$/, '').replace(/\.$/, '')) > pd) return { rows: [], center, aggOk: false };
  const agg = toUnits(trimTo(aggStr, 0), pd), adp = decimals(trimTo(aggStr, 0));
  const bm = bucket(b.bids, 'bid', agg, pd, sd), am = bucket(b.asks, 'ask', agg, pd, sd);
  const bk = [...bm.keys()].sort((x, y) => (x < y ? 1 : -1)), ak = [...am.keys()].sort((x, y) => (x < y ? -1 : 1));
  const top = ak[0] ?? bk[0];
  const half = BigInt(Math.floor(n / 2)), third = Math.floor(n / 3);
  let c = center ?? top;
  const idx = Number((c - top) / agg) + Math.floor(n / 2);
  if (idx < third || idx > n - third) c = top;
  const cum = (keys: bigint[], m: Map<bigint, bigint>) => { let s = 0n; const r = new Map<bigint, number>(); for (const k of keys) { s += m.get(k)!; r.set(k, Number(s) / 10 ** sd); } return r; };
  const cb = cum(bk, bm), ca = cum(ak, am);
  const deepB = bk[bk.length - 1], deepA = ak[ak.length - 1];
  const rows: LadderRow[] = [];
  for (let i = 0n; i < BigInt(n); i++) {
    const k = c + (half - i) * agg;
    if (k <= 0n) break;
    const bq = bm.get(k), aq = am.get(k);
    rows.push({
      key: k.toString(), price: group(trimTo(fromUnits(k, pd), adp)),
      bid: bq == null ? null : fromUnits(bq, sd), ask: aq == null ? null : fromUnits(aq, sd),
      cumB: cb.get(k) ?? 0, cumA: ca.get(k) ?? 0,
      bidOut: deepB != null && k < deepB, askOut: deepA != null && k > deepA,
      bidEdge: k === deepB && agg > 1n, askEdge: k === deepA && agg > 1n,
      topBid: k === bk[0], topAsk: k === ak[0],
    });
  }
  return { rows, center: c, aggOk: true };
}
