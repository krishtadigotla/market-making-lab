import { Fragment, useEffect, useLayoutEffect, useRef, useState } from 'react';
import type { QuotesFrame } from '../lib/bot';
import { LADDER_LABEL, ladderRows, queueText } from '../lib/ladder';
import { bookState, type BookFrame } from '../lib/stream';

const reduced = typeof matchMedia !== 'undefined' && matchMedia('(prefers-reduced-motion: reduce)').matches;
const OUT = 'Past the deepest level the stream sends (top levels per side only): unknown, not empty';
const ourTitle = (side: string, q: import('../lib/bot').QuoteSide) => `Our paper ${side} (quotes frame): ${q.remaining} of ${q.size} @ ${q.price}, ${q.state}; visible size ahead ${queueText(q)} across the 3 fill models`;
const EDGE = 'Deepest bucket the stream reaches: it may hold more size past the streamed levels';

/** Recorded book from the stream's `book` frames, grouped into price buckets. No order entry: there is no execution engine yet. */
export function Ladder({ book, agg, seeking, quotes }: { book: BookFrame | null; agg: string; seeking: boolean; quotes: QuotesFrame | null }) {
  const el = useRef<HTMLDivElement>(null);
  const [n, setN] = useState(20);
  const center = useRef<bigint | null>(null);
  const prev = useRef(new Map<string, string>());

  useEffect(() => {
    const ro = new ResizeObserver(([e]) => setN(Math.max(5, Math.floor(e.contentRect.height / 20))));
    if (el.current) ro.observe(el.current);
    return () => ro.disconnect();
  }, []);
  useEffect(() => { center.current = null; prev.current.clear(); }, [agg]);

  const state = bookState(book, seeking);
  const show = book && book.valid && (book.bids.length || book.asks.length);
  const lr = show ? ladderRows(book, agg, n, center.current, quotes) : { rows: [], center: null, aggOk: true, gap: null };
  center.current = lr.center;
  // With rows on screen the state shows in the pane header, so the rows never shift; with none, here.
  const label = !lr.aggOk ? `$${agg} is finer than this product's price tick` : lr.rows.length ? '' : LADDER_LABEL[state];

  // 150 ms tint on size change, in the side colour (design review 7A)
  useLayoutEffect(() => {
    if (!el.current) return;
    const next = new Map<string, string>();
    el.current.querySelectorAll<HTMLElement>('[data-k]').forEach((cell) => {
      const k = cell.dataset.k!, q = cell.dataset.q!;
      next.set(k, q);
      const was = prev.current.get(k);
      if (!reduced && was !== undefined && was !== q) cell.animate([{ backgroundColor: cell.dataset.side === 'b' ? 'rgba(76,141,255,.15)' : 'rgba(255,154,61,.15)' }, { backgroundColor: 'transparent' }], { duration: 150 });
    });
    prev.current = next;
  }, [book, agg]);

  const maxCum = Math.max(1e-12, ...lr.rows.map((r) => Math.max(r.cumB, r.cumA)));
  return (
    <div className="ladder" ref={el} role="grid" aria-label="Price ladder from the recorded book: bid size, price, ask size" aria-rowcount={lr.rows.length}>
      {label && <div className="empty" role="status">{label}</div>}
      {lr.rows.map((r, i) => (<Fragment key={r.key}>
        <div role="row" className={'lrow' + (r.topBid ? ' bb' : '') + (r.topAsk ? ' ba' : '')}>
          <div role="gridcell" className={'bs' + (r.bidOut ? ' out' : '') + (r.ourBid ? ' ours' : '')} data-k={'b' + r.key} data-q={r.bid ?? ''} data-side="b" title={r.ourBid ? ourTitle('bid', r.ourBid) : r.bidOut ? OUT : r.bidEdge ? EDGE : undefined}>
            {r.bid != null && <b className="bar" style={{ width: `${(r.cumB / maxCum) * 100}%` }} />}
            <span>{r.bidOut ? '·' : r.bid ?? ''}{r.bidEdge ? '+' : ''}</span>
          </div>
          <div role="gridcell" className="px">{r.price}</div>
          <div role="gridcell" className={'as' + (r.askOut ? ' out' : '') + (r.ourAsk ? ' ours' : '')} data-k={'a' + r.key} data-q={r.ask ?? ''} data-side="a" title={r.ourAsk ? ourTitle('ask', r.ourAsk) : r.askOut ? OUT : r.askEdge ? EDGE : undefined}>
            {r.ask != null && <b className="bar" style={{ width: `${(r.cumA / maxCum) * 100}%` }} />}
            <span>{r.askOut ? '·' : r.ask ?? ''}{r.askEdge ? '+' : ''}</span>
          </div>
        </div>
        {lr.gap && i === lr.gap.after && <div role="row" className="lgap" title={`Spread ${lr.gap.spread}: too wide for the ladder, so the ${lr.gap.empty} price buckets between the touches (no size) are folded into this row`}>{lr.gap.ours.length ? `${lr.gap.empty} empty` : `spread ${lr.gap.spread} · ${lr.gap.empty} empty prices`}{lr.gap.ours.map((o) => <span key={o.side} className="oursc"> · our {o.side} {o.price}</span>)}</div>}
      </Fragment>))}
    </div>
  );
}
