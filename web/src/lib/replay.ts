// Display-only book and a deterministic replay cursor over recorded events.
// This is NOT the engine's book builder (mmlab/feed, not built yet): it exists so the
// Terminal can show the recorded book. It applies events in recorded order (pos), never
// re-sorts, checks sequence_num per connection and marks the book invalid on a gap.

import type { FeedEvent, L2Update, Trade } from './coinbase';

export class DisplayBook {
  bids = new Map<number, number>();
  asks = new Map<number, number>();
  bestBid = -Infinity;
  bestAsk = Infinity;
  valid = false;

  clear() {
    this.bids.clear(); this.asks.clear();
    this.bestBid = -Infinity; this.bestAsk = Infinity; this.valid = false;
  }

  snapshot(ups: L2Update[]) {
    this.clear();
    for (const u of ups) if (u.qty > 0) (u.side === 'bid' ? this.bids : this.asks).set(u.px, u.qty);
    this.rescan('bid'); this.rescan('offer');
    this.valid = true;
  }

  update(u: L2Update) {
    const bid = u.side === 'bid', m = bid ? this.bids : this.asks;
    if (u.qty > 0) {
      m.set(u.px, u.qty);
      if (bid ? u.px > this.bestBid : u.px < this.bestAsk) bid ? (this.bestBid = u.px) : (this.bestAsk = u.px);
    } else {
      m.delete(u.px);
      if (u.px === (bid ? this.bestBid : this.bestAsk)) this.rescan(u.side);
    }
  }

  private rescan(side: 'bid' | 'offer') {
    if (side === 'bid') { let b = -Infinity; for (const p of this.bids.keys()) if (p > b) b = p; this.bestBid = b; }
    else { let a = Infinity; for (const p of this.asks.keys()) if (p < a) a = p; this.bestAsk = a; }
  }

  get twoSided() { return Number.isFinite(this.bestBid) && Number.isFinite(this.bestAsk); }
  get crossed() { return this.twoSided && this.bestBid >= this.bestAsk; }
  get mid() { return this.twoSided ? (this.bestBid + this.bestAsk) / 2 : null; }
  /** Size-weighted microprice from top-of-book sizes. */
  get micro() {
    if (!this.twoSided) return null;
    const qb = this.bids.get(this.bestBid)!, qa = this.asks.get(this.bestAsk)!;
    return (this.bestBid * qa + this.bestAsk * qb) / (qa + qb);
  }

  /** Levels grouped into `agg`-wide price buckets, touch outward. Bids floor, asks ceil. */
  buckets(side: 'bid' | 'offer', agg: number, n: number): { px: number; qty: number }[] {
    const bid = side === 'bid', best = bid ? this.bestBid : this.bestAsk;
    if (!Number.isFinite(best)) return [];
    const key = (p: number) => Math.round((bid ? Math.floor(p / agg + 1e-9) : Math.ceil(p / agg - 1e-9)) * agg * 1e8) / 1e8;
    const top = key(best), edge = bid ? top - agg * n : top + agg * n;
    const out = new Map<number, number>();
    for (const [p, q] of bid ? this.bids : this.asks) {
      if (bid ? p <= edge : p >= edge) continue;
      const k = key(p); out.set(k, (out.get(k) ?? 0) + q);
    }
    return [...out].map(([px, qty]) => ({ px, qty })).sort((a, b) => (bid ? b.px - a.px : a.px - b.px));
  }
}

export type BookState = 'none' | 'invalid' | 'empty' | 'no-bids' | 'no-asks' | 'two-sided';

/** What the ladder can honestly show: a valid book may have only one side, or none. */
export function bookState(b: DisplayBook): BookState {
  if (!b.valid) return b.bids.size + b.asks.size ? 'invalid' : 'none';
  const hasB = Number.isFinite(b.bestBid), hasA = Number.isFinite(b.bestAsk);
  return hasB && hasA ? 'two-sided' : hasB ? 'no-asks' : hasA ? 'no-bids' : 'empty';
}

export type LogLevel = 'INFO' | 'WARN' | 'ERROR';
export type LogEntry = { pos: number; level: LogLevel; msg: string; tMs: number; clock: 'exchange' | 'recv' };
export type GapWindow = { t0: number; t1: number | null; reason: string };

export class Replay {
  readonly events: FeedEvent[];
  readonly product: string;
  book = new DisplayBook();
  trades: Trade[] = [];
  log: LogEntry[] = [];
  gaps: GapWindow[] = [];
  /** Number of events applied so far. */
  cursor = 0;
  /** Exchange time of the last applied message (envelope timestamp). */
  time: number;
  /** Replay clock in exchange time: where the playhead is. Runs between messages; never behind `time`. */
  clock: number;
  /** Feed latency of the last applied message as recorded: local receive − envelope time. */
  lastLatencyMs: number | null = null;
  seqOk = true;
  private lastSeq = new Map<number, number>();
  private lastPos = -1;
  readonly start: number;
  readonly end: number;

  constructor(events: FeedEvent[], product: string, private readonly tradeKeep = 300) {
    this.events = events; this.product = product;
    let lo = Infinity, hi = -Infinity;
    for (const e of events) if ('tsMs' in e) { if (e.tsMs < lo) lo = e.tsMs; if (e.tsMs > hi) hi = e.tsMs; }
    this.start = Number.isFinite(lo) ? lo : 0;
    this.end = Number.isFinite(hi) ? hi : 0;
    this.time = this.clock = this.start;
  }

  reset() {
    this.book = new DisplayBook(); this.trades = []; this.log = []; this.gaps = [];
    this.cursor = 0; this.time = this.clock = this.start; this.lastLatencyMs = null; this.seqOk = true;
    this.lastSeq.clear(); this.lastPos = -1;
  }

  get done() { return this.cursor >= this.events.length; }

  /** Time at which the next event becomes due (markers inherit the current clock). */
  nextDue(): number | null {
    const e = this.events[this.cursor];
    if (!e) return null;
    return 'tsMs' in e ? e.tsMs : this.time;
  }

  private addLog(e: FeedEvent, level: LogLevel, msg: string, clock: 'exchange' | 'recv' = 'exchange') {
    this.log.push({ pos: e.pos, level, msg, tMs: clock === 'recv' ? e.recvMs : this.time, clock });
  }

  step(): FeedEvent | null {
    const e = this.events[this.cursor];
    if (!e) return null;
    this.cursor++;
    if (e.kind === 'marker') {
      if (e.marker === 'connect') { this.lastSeq.delete(e.conn); this.addLog(e, 'INFO', `Connected (conn ${e.conn})`, 'recv'); }
      else {
        this.addLog(e, 'WARN', `Recorder marker: ${e.marker} (conn ${e.conn})`, 'recv');
        if (e.marker === 'disconnect' || e.marker === 'gap') this.invalidate(e, e.marker);
      }
      return e;
    }
    this.time = e.tsMs;
    if (this.time > this.clock) this.clock = this.time;
    this.lastLatencyMs = e.recvMs - e.tsMs;
    if (e.pos !== this.lastPos) {
      const last = this.lastSeq.get(e.conn);
      if (last !== undefined && e.seq !== last + 1) {
        this.seqOk = false;
        this.invalidate(e, `sequence gap on conn ${e.conn}: expected ${last + 1}, got ${e.seq}`);
      }
      this.lastSeq.set(e.conn, e.seq);
      this.lastPos = e.pos;
    }
    if (e.kind === 'l2' && e.product === this.product) {
      if (e.snapshot) {
        this.book.snapshot(e.updates);
        const open = this.gaps[this.gaps.length - 1];
        if (open && open.t1 === null) open.t1 = e.tsMs;
        this.seqOk = true;
        this.addLog(e, 'INFO', `Book snapshot: ${e.updates.length.toLocaleString('en-US')} levels`);
      } else if (this.book.valid) for (const u of e.updates) this.book.update(u);
    } else if (e.kind === 'trades') {
      for (const t of e.trades) if (t.product === this.product) this.trades.push(t);
      if (this.trades.length > this.tradeKeep * 2) this.trades = this.trades.slice(-this.tradeKeep);
    }
    return e;
  }

  private invalidate(e: FeedEvent, reason: string) {
    this.book.valid = false;
    const open = this.gaps[this.gaps.length - 1];
    if (!open || open.t1 !== null) this.gaps.push({ t0: this.time, t1: null, reason });
    this.addLog(e, 'WARN', `${reason} — book invalid until the next snapshot`, e.kind === 'marker' ? 'recv' : 'exchange');
  }

  /** Move the playhead to `t` and apply every event due by then. Going backwards replays from the start. */
  seek(t: number) {
    if (t < this.clock) this.reset();
    for (let due = this.nextDue(); due !== null && due <= t; due = this.nextDue()) this.step();
    this.clock = Math.max(this.clock, Math.min(t, this.end));
  }
}

export type SeriesPoint = { t: number; mid: number; micro: number };
export type Overview = { series: SeriesPoint[]; tradeTimes: number[]; gaps: GapWindow[]; markers: { t: number; marker: string }[]; start: number; end: number };

/** One full pass over the session for the chart history and the timeline overview. */
export function overview(events: FeedEvent[], product: string): Overview {
  const r = new Replay(events, product, 1);
  const series: SeriesPoint[] = [], tradeTimes: number[] = [], markers: { t: number; marker: string }[] = [];
  while (!r.done) {
    const e = r.step()!;
    if (e.kind === 'l2' && r.book.valid && r.book.twoSided && !r.book.crossed) series.push({ t: e.tsMs, mid: r.book.mid!, micro: r.book.micro! });
    else if (e.kind === 'trades' && !e.snapshot) { for (const t of e.trades) if (t.product === product) tradeTimes.push(e.tsMs); }
    else if (e.kind === 'marker') markers.push({ t: r.time, marker: e.marker });
  }
  return { series, tradeTimes, gaps: r.gaps, markers, start: r.start, end: r.end };
}
