import { streamPath, type Source } from './source';
// Client for the backend stream (docs/designs/market-making-lab-v2.md, "Backend → UI stream format v1" and v1.1).
// Everything shown comes from these frames; the browser keeps no book of its own.

import { BOT_TYPES, BotState, type BotFrame, type BotHello } from './bot';
import { microprice } from './decimal';

export type Session = {
  id: string; products: string[]; status: string | null;
  started_us: number | null; ended_us: number | null; duration_s: number | null;
  records: number | null; gaps: number | null;
};
export type Level = [price: string, size: string];
export type Hello = { v: 1; type: 'hello'; mode: 'replay' | 'live'; session: Session; products: string[]; speed: number; book_depth: number; conflation_ms: number; minor?: number; bot?: BotHello | null };
export type BookFrame = {
  v: 1; type: 'book'; product: string; release_pos: number; ts_exch_us: number | null;
  bids: Level[]; asks: Level[]; best_bid: string | null; best_ask: string | null; mid: string | null; spread: string | null; valid: boolean;
};
export type StreamTrade = { id: string; ts_exch_us: number | null; price: string; size: string; aggressor: 'buy' | 'sell' };
export type TradesFrame = { v: 1; type: 'trades'; product: string; release_pos: number; ts_exch_us: number | null; trades: StreamTrade[] };
export type Feed = 'replay' | 'live' | 'connecting' | 'gap' | 'stale' | 'ended';
export type StatusFrame = { v: 1; type: 'status'; feed: Feed; ts_exch_us: number | null; release_pos: number; latency_ms: number | null; playing: boolean; speed: number; progress: number | null };
export type GapFrame = { v: 1; type: 'gap'; release_pos: number; ts_exch_us: number | null; reason: string };
export type ErrorFrame = { v: 1; type: 'error'; code: string; message: string; fix: string };
export type CoreFrame = Hello | BookFrame | TradesFrame | StatusFrame | GapFrame | ErrorFrame;
export type Frame = CoreFrame | BotFrame;

export type LogLevel = 'INFO' | 'WARN' | 'HALT' | 'ERROR';
export type LogEntry = { id: number; pos: number | null; level: LogLevel; msg: string; tUs: number | null; code?: string };
export type Trade = StreamTrade & { pos: number };
/** One chart point per valid two-sided book frame; `brk` marks a hole (gap or forward seek): never draw across it. */
export type SeriesPoint = { t: number; pos: number; mid: number; micro: number; midS: string; microS: string } | { t: number; pos: number; brk: true };
export type GapWindow = { pos: number; t0: number | null; t1: number | null; reason: string };

/**
 * A seek's answer is a book at release position target − 1 (mmlab serve rebuilds "just before target"). It can
 * sit a few records lower when the last records before the target are markers (connect, gap, end), so a forward
 * seek accepts frames from this many records below target − 1.
 */
const SEEK_ANSWER_SLACK = 64;

export type BookState = 'none' | 'seeking' | 'invalid' | 'empty' | 'no-bids' | 'no-asks' | 'two-sided';

/** What the ladder can honestly show for the latest frame. A valid book may have one side, or none. */
export function bookState(b: BookFrame | null, seeking = false): BookState {
  if (seeking) return 'seeking';
  if (!b) return 'none';
  if (!b.valid) return 'invalid';
  const hb = b.bids.length > 0, ha = b.asks.length > 0;
  return hb && ha ? 'two-sided' : hb ? 'no-asks' : ha ? 'no-bids' : 'empty';
}

const KEEP_TRADES = 300, KEEP_LOG = 500, KEEP_SERIES = 200_000;

/** Stream state. `apply` is pure bookkeeping over frames, so it is unit-tested without a socket. */
export class StreamModel {
  hello: Hello | null = null;
  book: BookFrame | null = null;
  status: StatusFrame | null = null;
  trades: Trade[] = [];
  log: LogEntry[] = [];
  gaps: GapWindow[] = [];
  series: SeriesPoint[] = [];
  error: ErrorFrame | null = null;
  /** v1.1 bot state; `hello.bot` is null when the session runs without the bot. */
  bot = new BotState();
  /** Release position of the seek in flight; cleared by the next book frame. */
  seekingTo: number | null = null;
  /** Latest release position and exchange time seen in any frame. */
  pos = -1;
  tUs: number | null = null;

  /** Every entry ever logged, by level (the log itself keeps only KEEP_LOG entries). */
  counts: Record<LogLevel, number> = { INFO: 0, WARN: 0, HALT: 0, ERROR: 0 };
  private logSeq = 0;
  /** Wall-clock time the seek in flight was sent (ms), to show how long it has run. */
  seekSentAt: number | null = null;
  /** Whether the seek in flight jumps forward (frames in flight then sit below the target). */
  private seekForward = false;

  private note(level: LogLevel, msg: string, tUs: number | null, pos: number | null, code?: string) {
    this.log.push({ id: ++this.logSeq, level, msg, tUs, pos, code });
    this.counts[level]++;
    if (this.log.length > KEEP_LOG) {
      // Evict the oldest INFO first, so a flood of routine entries never pushes out a warning.
      const i = this.log.findIndex((l) => l.level === 'INFO');
      this.log.splice(i >= 0 ? i : 0, 1);
    }
  }

  private at(pos: number, tUs: number | null) {
    this.pos = Math.max(this.pos, pos);
    if (tUs != null) this.tUs = Math.max(this.tUs ?? tUs, tUs);
  }

  apply(f: Frame): void {
    if (this.seekingTo != null && 'release_pos' in f) {
      // Frames already in flight when the seek was sent describe the old position: drop them. The server's
      // answer starts with one book per product at target − 1, so after a backward seek anything at or past
      // the target is stale, and after a forward seek anything short of the target's neighbourhood is too.
      if (f.release_pos >= this.seekingTo) return;
      if (this.seekForward && f.release_pos < this.seekingTo - 1 - SEEK_ANSWER_SLACK) return;
      if (f.type === 'status') { this.seekingTo = null; this.seekSentAt = null; } // the server answers a seek with books, then a status
    }
    if (BOT_TYPES.has(f.type)) {
      const b = f as BotFrame;
      this.at(b.release_pos, 'ts_exch_us' in b ? b.ts_exch_us : null);
      this.bot.apply(b);
      if (b.type === 'alert') this.note(b.level === 'info' ? 'INFO' : b.level === 'warn' ? 'WARN' : 'HALT', `${b.code}${b.product ? ` ${b.product}` : ''}: ${b.message}`, b.ts_exch_us, b.release_pos, b.code);
      return;
    }
    const c = f as CoreFrame;
    switch (c.type) {
      case 'hello': {
        const h = c;
        this.hello = h;
        const shape = `${h.book_depth} levels per side · books conflated to ${h.conflation_ms} ms`;
        this.note('INFO', h.mode === 'live'
          ? `Live: Coinbase public feed for ${h.products.join(', ')} · recording to sessions/${h.session.id} · ${shape}`
          : `Replaying ${h.session.id} at ${h.speed}× · ${shape}`, null, null);
        if (h.bot) this.note(h.bot.fee_table.verified ? 'INFO' : 'WARN', `Paper bot on ${h.bot.products.join(', ')}: ${h.bot.models.length} fill models (primary ${h.bot.primary_model}), order/cancel latency ${h.bot.latency_ms.order}/${h.bot.latency_ms.cancel} ms${h.bot.fee_table.verified ? '' : ' · fees unverified'}`, null, null);
        return;
      }
      case 'book': {
        const wasValid = this.book?.valid ?? null;
        this.book = c;
        this.seekingTo = null; this.seekSentAt = null;
        this.at(c.release_pos, c.ts_exch_us);
        if (wasValid === false && c.valid) this.note('INFO', 'Book valid again (new snapshot)', c.ts_exch_us, c.release_pos);
        if (c.valid && c.ts_exch_us != null) {
          const open = this.gaps.find((g) => g.t1 == null);
          if (open) open.t1 = c.ts_exch_us / 1000;
          const bb = c.bids[0], ba = c.asks[0];
          if (bb && ba && c.mid != null) {
            const microS = microprice(bb[0], bb[1], ba[0], ba[1], 3)!;
            this.pushPoint({ t: c.ts_exch_us / 1000, pos: c.release_pos, mid: parseFloat(c.mid), micro: parseFloat(microS), midS: c.mid, microS });
          }
        }
        return;
      }
      case 'trades':
        this.at(c.release_pos, c.ts_exch_us);
        for (const t of c.trades) this.trades.push({ ...t, pos: c.release_pos });
        if (this.trades.length > KEEP_TRADES) this.trades.splice(0, this.trades.length - KEEP_TRADES);
        return;
      case 'status': {
        const prev = this.status?.feed;
        this.status = c;
        this.at(c.release_pos, c.ts_exch_us);
        if (prev !== c.feed && c.feed !== 'replay' && c.feed !== 'live' && c.feed !== 'gap') {
          const live = this.hello?.mode === 'live';
          const msg = c.feed === 'ended' ? (live ? 'Live feed ended: the server stopped the hub and finalized the recording' : 'End of recording')
            : c.feed === 'stale' ? 'Feed stale: nothing received from Coinbase for more than 2 s' : `Feed ${c.feed}`;
          this.note(c.feed === 'stale' ? 'WARN' : 'INFO', msg, c.ts_exch_us, c.release_pos);
        }
        return;
      }
      case 'gap':
        this.at(c.release_pos, c.ts_exch_us);
        this.gaps.push({ pos: c.release_pos, t0: c.ts_exch_us == null ? null : c.ts_exch_us / 1000, t1: null, reason: c.reason });
        // v1: the book is invalid from a gap until the next snapshot. No book frame says so, so mark the last one.
        if (this.book?.valid) this.book = { ...this.book, valid: false };
        if (this.series.length) this.pushPoint({ t: this.series[this.series.length - 1].t, pos: c.release_pos, brk: true });
        this.note('WARN', `${c.reason} — book invalid until the next snapshot`, c.ts_exch_us, c.release_pos);
        return;
      case 'error':
        this.error = c;
        this.note('ERROR', `${c.code}: ${c.message} — ${c.fix}`, this.tUs, null);
        return;
    }
  }

  private pushPoint(p: SeriesPoint) {
    this.series.push(p);
    if (this.series.length > KEEP_SERIES) this.series.splice(0, this.series.length - KEEP_SERIES);
  }

  /** A seek target within the recording: seek(records) already leaves the state at the last record. */
  clampSeek(target: number): number {
    const t = Math.max(0, Math.round(target));
    const n = this.hello?.mode === 'replay' ? this.hello.session.records : null;
    return n != null ? Math.min(t, n) : t;
  }

  /**
   * Called when a seek to `target` is sent. The server's state becomes "just before target", so
   * everything received at or after it is dropped (it will stream again), and a forward jump
   * leaves a hole in the chart instead of a line across data that was never shown.
   */
  seek(target: number): void {
    target = this.clampSeek(target);
    const keep = <T extends { pos: number }>(a: T[]) => a.filter((x) => x.pos < target);
    const forward = target > this.pos + 1;
    // A forward jump skips everything between here and the target, and the server restates only the current
    // state (book, quotes, pnl, risk, desk), not past trades or fills: older rows would sit above a hole, so clear them.
    this.trades = forward ? [] : keep(this.trades);
    this.bot.seek(target, forward);
    this.series = keep(this.series);
    this.gaps = keep(this.gaps);
    this.log = this.log.filter((l) => l.pos == null || l.pos < target);
    if (forward && this.series.length) this.pushPoint({ t: this.series[this.series.length - 1].t, pos: target, brk: true });
    this.pos = target - 1;
    const last = [...this.series].reverse().find((p) => !('brk' in p));
    this.tUs = forward ? this.tUs : last ? last.t * 1000 : null;
    this.seekingTo = target;
    this.seekSentAt = Date.now();
    this.seekForward = forward;
  }
}

export type Conn = 'connecting' | 'open' | 'closed';

/** One WebSocket per source. Seeks (replay only) are coalesced: while one is in flight, only the latest target is kept. */
export class StreamClient {
  model = new StreamModel();
  conn: Conn = 'connecting';
  closeReason = '';
  private ws: WebSocket;
  private pendingSeek: number | null = null;

  constructor(readonly source: Source, speed: number, private onChange: () => void) {
    const proto = location.protocol === 'https:' ? 'wss' : 'ws';
    this.ws = new WebSocket(`${proto}://${location.host}${streamPath(source, speed)}`);
    this.ws.onopen = () => { this.conn = 'open'; onChange(); };
    this.ws.onclose = (e) => { this.conn = 'closed'; this.closeReason = e.reason || (e.wasClean ? 'closed' : `connection lost (code ${e.code})`); onChange(); };
    this.ws.onmessage = (e) => {
      let f: Frame;
      try { f = JSON.parse(e.data); } catch { this.model.apply({ v: 1, type: 'error', code: 'MM-UI-001', message: 'frame is not JSON', fix: 'check the server version' }); onChange(); return; }
      if ((f as { v?: number }).v !== 1) {
        this.model.apply({ v: 1, type: 'error', code: 'MM-UI-002', message: `unsupported stream version ${(f as { v?: unknown }).v}`, fix: 'this UI speaks stream format v1' });
      } else this.model.apply(f);
      if (this.model.seekingTo == null && this.pendingSeek != null) { const t = this.pendingSeek; this.pendingSeek = null; this.sendSeek(t); }
      onChange();
    };
  }

  private send(o: object) { if (this.ws.readyState === WebSocket.OPEN) this.ws.send(JSON.stringify({ type: 'control', ...o })); }
  play() { this.send({ action: 'play' }); }
  pause() { this.send({ action: 'pause' }); }
  speed(value: number) { this.send({ action: 'speed', value }); }
  /** v1.1: halt every product; resting orders cancel with the cancel latency (and can still fill meanwhile). */
  kill() { this.send({ action: 'kill' }); }
  /** v1.1: clear the kill; quoting restarts at the back of the queue. The server requires confirm: true. */
  resume() { this.send({ action: 'resume', confirm: true }); }
  seek(target: number) {
    const t = this.model.clampSeek(target);
    if (this.model.seekingTo != null) { this.pendingSeek = t; return; }
    this.sendSeek(t);
  }
  private sendSeek(t: number) { this.model.seek(t); this.send({ action: 'seek', release_pos: t }); this.onChange(); }
  close() { this.ws.onclose = null; this.ws.close(); }
}
