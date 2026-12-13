import { describe, expect, it } from 'vitest';
import { LAB_PLACEHOLDER, LATENCY_SOURCE, MODE_LABEL, PAPER, latencyText, modeOf, sourceFromSearch, sourceKey, streamPath } from './source';
import { StreamModel, type Hello, type StatusFrame } from './stream';

const T0 = 1_797_000_000_000_000; // µs
// The live hello exactly as mmlab/api/live.py LiveHub.hello() builds it (bot off here).
const liveHello: Hello = {
  v: 1, type: 'hello', mode: 'live', minor: 1,
  session: { id: '20261212T060000Z-live-eth-usd', products: ['ETH-USD'], status: 'recording', started_us: null, ended_us: null, duration_s: null, records: null, gaps: null },
  products: ['ETH-USD'], speed: 1, book_depth: 25, conflation_ms: 50, bot: null,
} as unknown as Hello;
const status = (feed: StatusFrame['feed'], latency_ms: number | null, pos = 3): StatusFrame =>
  ({ v: 1, type: 'status', feed, ts_exch_us: T0, release_pos: pos, latency_ms, playing: true, speed: 1, progress: null });

describe('stream source', () => {
  it('opens the live stream with mode=live and the product, and a replay by session and speed', () => {
    expect(streamPath({ kind: 'live', product: 'ETH-USD' })).toBe('/api/stream?mode=live&product=ETH-USD');
    expect(streamPath({ kind: 'replay', session: '20261211T202401Z-btc-usd' }, 4)).toBe('/api/stream?session=20261211T202401Z-btc-usd&speed=4');
    expect(sourceKey({ kind: 'live', product: 'SOL-USD' })).not.toBe(sourceKey({ kind: 'live', product: 'ETH-USD' }));
  });
  it('reads ?mode=live from the page URL, defaulting to ETH-USD; anything else is replay', () => {
    expect(sourceFromSearch('?mode=live')).toEqual({ mode: 'live', product: 'ETH-USD' });
    expect(sourceFromSearch('?mode=live&product=SOL-USD')).toEqual({ mode: 'live', product: 'SOL-USD' });
    expect(sourceFromSearch('').mode).toBe('replay');
    expect(sourceFromSearch('?mode=LIVE').mode).toBe('replay');
  });
  it("labels the mode from the server's hello, not from what was asked for", () => {
    expect(modeOf(null, 'live')).toBe('live');
    expect(modeOf({ ...liveHello, mode: 'replay' }, 'live')).toBe('replay');
    expect(modeOf(liveHello, 'replay')).toBe('live');
    expect(MODE_LABEL).toEqual({ live: 'LIVE', replay: 'REPLAY' });
  });
});

describe('feed latency', () => {
  it('shows status.latency_ms exactly as sent, live only, and names its source', () => {
    expect(latencyText(status('live', 23.412), 'live')).toBe('23.412 ms');
    expect(latencyText(status('live', 40), 'live')).toBe('40 ms');
    expect(latencyText(status('connecting', null), 'live')).toBe('—');
    expect(latencyText(null, 'live')).toBe('—');
    // A replay never shows a latency, even if a frame carried one.
    expect(latencyText(status('replay', 12.5), 'replay')).toBeNull();
    expect(LATENCY_SOURCE).toMatch(/status\.latency_ms/);
    expect(LATENCY_SOURCE).toMatch(/clock offset/);
  });
});

describe('paper-only wording on order and kill controls', () => {
  it('every kill, resume and order label says paper, and the order/kill explanations say no real orders', () => {
    for (const s of [PAPER.killLabel, PAPER.resumeLabel, PAPER.resumeTitle, PAPER.resumeConfirm, PAPER.ticketTitle, PAPER.ticket, PAPER.keysKill, PAPER.keysOrders, PAPER.strip('ETH-USD')]) {
      expect(s.toLowerCase()).toContain('paper');
    }
    for (const mode of ['live', 'replay'] as const) {
      expect(PAPER.killTitle(mode)).toMatch(/paper bot/);
      expect(PAPER.killTitle(mode)).toMatch(/No real orders/);
      expect(PAPER.resumeBody(mode, null)).toMatch(/no real orders/);
    }
    expect(PAPER.ticket).toMatch(/No order is ever sent to Coinbase/);
    expect(PAPER.ticketTitle).toMatch(/no real orders/);
  });
  it('says a live kill halts the shared paper bot for every client', () => {
    expect(PAPER.killTitle('live')).toMatch(/every client/);
    expect(PAPER.killTitle('replay')).not.toMatch(/every client/);
    expect(PAPER.resumeBody('live', 'user')).toMatch(/\(user\).*live session/);
  });
});

describe('StreamModel on the live stream', () => {
  it('logs a live hello as live with its recording, never as "Replaying"', () => {
    const m = new StreamModel();
    m.apply(liveHello);
    expect(m.log[0].msg).toMatch(/^Live: Coinbase public feed for ETH-USD · recording to sessions\/20261212T060000Z-live-eth-usd/);
    expect(m.log.some((l) => l.msg.startsWith('Replaying'))).toBe(false);
  });
  it('follows status.feed connecting → live → stale → ended with live wording, and keeps the latest latency', () => {
    const m = new StreamModel();
    m.apply(liveHello);
    m.apply(status('connecting', null, -1));
    m.apply(status('live', 31.2, 4));
    expect(m.status?.latency_ms).toBe(31.2);
    m.apply(status('stale', 2100.5, 4));
    m.apply(status('ended', 2100.5, 4));
    const msgs = m.log.map((l) => `${l.level} ${l.msg}`);
    expect(msgs).toContain('INFO Feed connecting');
    expect(msgs).toContain('WARN Feed stale: nothing received from Coinbase for more than 2 s');
    expect(msgs).toContain('INFO Live feed ended: the server stopped the hub and finalized the recording');
    expect(msgs).not.toContain('INFO End of recording');
  });
  it('still says "End of recording" when a replay ends', () => {
    const m = new StreamModel();
    m.apply({ ...liveHello, mode: 'replay' });
    m.apply(status('ended', null));
    expect(m.log.at(-1)?.msg).toBe('End of recording');
  });
  it('keeps the error a slow live client is dropped with (MM-API-006)', () => {
    const m = new StreamModel();
    m.apply(liveHello);
    m.apply({ v: 1, type: 'error', code: 'MM-API-006', message: 'this client fell too far behind the live feed', fix: 'reconnect; the stream resumes from the current state' });
    expect(m.error?.code).toBe('MM-API-006');
    expect(m.counts.ERROR).toBe(1);
  });
});

describe('Lab tab copy (QA 2026-12-12, ISSUE-003)', () => {
  it('no longer claims the engine or the runner is unbuilt, and points to mmlab lab', () => {
    expect(LAB_PLACEHOLDER).not.toMatch(/not built|isn.t built|Neither is built/i);
    expect(LAB_PLACEHOLDER).toContain('python3 -m mmlab lab');
  });
});
