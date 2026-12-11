import { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { bookState, type DisplayBook } from '../lib/replay';
import { px } from '../lib/format';

export const AGGS = [0.01, 0.1, 1, 10];
const reduced = typeof matchMedia !== 'undefined' && matchMedia('(prefers-reduced-motion: reduce)').matches;

type Row = { p: number; bid: number | null; ask: number | null; cumB: number; cumA: number };

/** Recorded book, grouped into price buckets. No order entry: there is no execution engine yet. */
export function Ladder({ book, agg, version }: { book: DisplayBook; agg: number; version: number }) {
  const el = useRef<HTMLDivElement>(null);
  const [n, setN] = useState(20);
  const center = useRef<number | null>(null);
  const prev = useRef(new Map<string, number>());

  useEffect(() => {
    const ro = new ResizeObserver(([e]) => setN(Math.max(5, Math.floor(e.contentRect.height / 20))));
    if (el.current) ro.observe(el.current);
    return () => ro.disconnect();
  }, []);
  useEffect(() => { center.current = null; prev.current.clear(); }, [agg]);

  const state = bookState(book);
  const valid = state === 'two-sided' || state === 'no-asks' || state === 'no-bids';
  const rows: Row[] = [];
  if (valid) {
    const bids = book.buckets('bid', agg, n), asks = book.buckets('offer', agg, n);
    // Centre on the top ask; on a book with no asks, on the top bid.
    const topA = asks[0]?.px ?? bids[0].px;
    const third = Math.floor(n / 3);
    if (center.current == null) center.current = topA;
    const idx = Math.round((center.current - topA) / agg) + Math.floor(n / 2);
    if (idx < third || idx > n - third) center.current = topA;
    const hi = center.current + Math.floor(n / 2) * agg;
    const bm = new Map(bids.map((b) => [b.px.toFixed(8), b.qty])), am = new Map(asks.map((a) => [a.px.toFixed(8), a.qty]));
    let c = 0; const cumB = new Map<string, number>(); for (const b of bids) { c += b.qty; cumB.set(b.px.toFixed(8), c); }
    c = 0; const cumA = new Map<string, number>(); for (const a of asks) { c += a.qty; cumA.set(a.px.toFixed(8), c); }
    for (let i = 0; i < n; i++) {
      const p = Math.round((hi - i * agg) * 1e8) / 1e8, k = p.toFixed(8);
      rows.push({ p, bid: bm.get(k) ?? null, ask: am.get(k) ?? null, cumB: cumB.get(k) ?? 0, cumA: cumA.get(k) ?? 0 });
    }
  }
  const maxCum = Math.max(1e-12, ...rows.map((r) => Math.max(r.cumB, r.cumA)));
  const dp = agg >= 1 ? 0 : agg >= 0.1 ? 1 : 2;
  const topBidKey = valid && state !== 'no-bids' ? (Math.floor(book.bestBid / agg + 1e-9) * agg).toFixed(8) : '';
  const topAskKey = valid && state !== 'no-asks' ? (Math.ceil(book.bestAsk / agg - 1e-9) * agg).toFixed(8) : '';
  const label = { none: 'No book yet', invalid: 'Book invalid — waiting for the next snapshot', empty: 'Book is empty: no bids or asks', 'no-asks': 'One-sided book: no asks', 'no-bids': 'One-sided book: no bids', 'two-sided': '' }[state];

  // 150 ms tint on size change, in the side colour (design review 7A)
  useLayoutEffect(() => {
    if (!el.current) return;
    const cells = el.current.querySelectorAll<HTMLElement>('[data-k]');
    const next = new Map<string, number>();
    cells.forEach((cell) => {
      const k = cell.dataset.k!, q = Number(cell.dataset.q);
      next.set(k, q);
      const was = prev.current.get(k);
      if (!reduced && was !== undefined && was !== q) cell.animate([{ backgroundColor: cell.dataset.side === 'b' ? 'rgba(76,141,255,.15)' : 'rgba(255,154,61,.15)' }, { backgroundColor: 'transparent' }], { duration: 150 });
    });
    prev.current = next;
  }, [version, agg]);

  return (
    <div className="ladder" ref={el} role="grid" aria-label="Price ladder from the recorded book: bid size, price, ask size" aria-rowcount={rows.length}>
      {label && <div className="empty" role="status">{label}</div>}
      {rows.map((r) => {
        const k = r.p.toFixed(8);
        return (
          <div key={k} role="row" className={'lrow' + (k === topBidKey ? ' bb' : '') + (k === topAskKey ? ' ba' : '')}>
            <div role="gridcell" className="bs" data-k={'b' + k} data-q={r.bid ?? 0} data-side="b">
              {r.bid != null && <b className="bar" style={{ width: `${(r.cumB / maxCum) * 100}%` }} />}
              <span>{r.bid != null ? r.bid.toFixed(4) : ''}</span>
            </div>
            <div role="gridcell" className="px">{px(r.p, dp)}</div>
            <div role="gridcell" className="as" data-k={'a' + k} data-q={r.ask ?? 0} data-side="a">
              {r.ask != null && <b className="bar" style={{ width: `${(r.cumA / maxCum) * 100}%` }} />}
              <span>{r.ask != null ? r.ask.toFixed(4) : ''}</span>
            </div>
          </div>
        );
      })}
    </div>
  );
}
