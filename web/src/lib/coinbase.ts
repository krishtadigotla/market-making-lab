// Parses recorded session records (mmlab/feed/session.py format) into typed events.
// Nothing here invents data: every field comes from the recorded message or its envelope.

export type RawRecord = {
  pos: number;
  conn: number;
  recv_ns: number;
  raw?: string;
  marker?: string;
  [k: string]: unknown;
};

export type Side = 'bid' | 'offer';
export type L2Update = { side: Side; px: number; qty: number; tMs: number };
export type Trade = { id: string; product: string; px: number; qty: number; side: 'BUY' | 'SELL'; tMs: number; fromSnapshot: boolean };

type Base = { pos: number; conn: number; recvMs: number };
/** `tsMs` is the Coinbase envelope timestamp (exchange side), in ms with sub-ms fraction. */
type Msg = Base & { seq: number; tsMs: number };

export type FeedEvent =
  | (Msg & { kind: 'l2'; product: string; snapshot: boolean; updates: L2Update[] })
  | (Msg & { kind: 'trades'; snapshot: boolean; trades: Trade[] })
  | (Msg & { kind: 'heartbeat' })
  | (Msg & { kind: 'subscriptions' })
  | (Msg & { kind: 'other'; channel: string })
  | (Base & { kind: 'marker'; marker: string; detail: Record<string, unknown> });

/** RFC 3339 with up to 9 fractional digits → epoch ms (float, keeps µs). */
export function parseTs(s: string): number {
  const m = /^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(?:\.(\d+))?Z$/.exec(s);
  if (!m) throw new Error(`bad timestamp ${s}`);
  const whole = Date.parse(m[1] + 'Z');
  const frac = m[2] ? Number('0.' + m[2]) * 1000 : 0;
  return whole + frac;
}

export function parseRecord(r: RawRecord): FeedEvent[] {
  const base: Base = { pos: r.pos, conn: r.conn, recvMs: r.recv_ns / 1e6 };
  if (r.marker !== undefined) {
    const { pos: _p, conn: _c, recv_ns: _r, marker, ...detail } = r;
    return [{ ...base, kind: 'marker', marker: String(marker), detail }];
  }
  if (typeof r.raw !== 'string') return [];
  const m = JSON.parse(r.raw);
  const msg: Msg = { ...base, seq: Number(m.sequence_num), tsMs: parseTs(m.timestamp) };
  const events: any[] = Array.isArray(m.events) ? m.events : [];
  switch (m.channel) {
    case 'l2_data':
      return events.map((e) => ({
        ...msg,
        kind: 'l2' as const,
        product: String(e.product_id),
        snapshot: e.type === 'snapshot',
        updates: (e.updates ?? []).map((u: any) => ({ side: u.side, px: Number(u.price_level), qty: Number(u.new_quantity), tMs: parseTs(u.event_time) })),
      }));
    case 'market_trades':
      return events.map((e) => ({
        ...msg,
        kind: 'trades' as const,
        snapshot: e.type === 'snapshot',
        trades: (e.trades ?? []).map((t: any) => ({ id: String(t.trade_id), product: String(t.product_id), px: Number(t.price), qty: Number(t.size), side: t.side, tMs: parseTs(t.time), fromSnapshot: e.type === 'snapshot' })),
      }));
    case 'heartbeats':
      return [{ ...msg, kind: 'heartbeat' }];
    case 'subscriptions':
      return [{ ...msg, kind: 'subscriptions' }];
    default:
      return [{ ...msg, kind: 'other', channel: String(m.channel) }];
  }
}
