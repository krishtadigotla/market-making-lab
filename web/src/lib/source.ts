import type { Hello, StatusFrame } from './stream';

/** What the Terminal streams: a finished recording, or the live Coinbase public feed (paper bot). */
export type Source = { kind: 'replay'; session: string } | { kind: 'live'; product: string };
export type Mode = 'live' | 'replay';

/** mmlab serve's default live product (design: headline decision 2026-12-12). */
export const DEFAULT_LIVE_PRODUCT = 'ETH-USD';

/** The WebSocket path (and query) for a source, per stream format v1 and "LIVE mode: as built". */
export function streamPath(s: Source, speed = 1): string {
  return s.kind === 'live'
    ? `/api/stream?mode=live&product=${encodeURIComponent(s.product)}`
    : `/api/stream?session=${encodeURIComponent(s.session)}&speed=${speed}`;
}

/** Stable identity of a source, so one connection is kept per source. */
export const sourceKey = (s: Source) => (s.kind === 'live' ? `live:${s.product}` : `replay:${s.session}`);

/** The page URL's choice: `?mode=live[&product=SOL-USD]`; anything else means replay. */
export function sourceFromSearch(search: string): { mode: Mode; product: string } {
  const q = new URLSearchParams(search);
  return { mode: q.get('mode') === 'live' ? 'live' : 'replay', product: q.get('product') || DEFAULT_LIVE_PRODUCT };
}

/** The replayed session the page URL names (`?session=<id>`), if any. */
export const sessionFromSearch = (search: string): string | null => new URLSearchParams(search).get('session') || null;

/** The query string that reproduces a source: live keeps mode and product, replay keeps the session. */
export function searchFor(s: Source | null, search: string): string {
  const q = new URLSearchParams(search);
  q.delete('mode'); q.delete('product'); q.delete('session');
  if (s?.kind === 'live') { q.set('mode', 'live'); q.set('product', s.product); } else if (s) q.set('session', s.session);
  const qs = q.toString();
  return qs ? `?${qs}` : '';
}

/** The server's hello decides the mode; before it arrives, the mode that was asked for. */
export const modeOf = (hello: Hello | null, asked: Mode): Mode => hello?.mode ?? asked;

export const MODE_LABEL: Record<Mode, string> = { live: 'LIVE', replay: 'REPLAY' };
export const MODE_TITLE: Record<Mode, string> = {
  live: 'LIVE: the live Coinbase public feed (hello.mode = live). The paper bot trades on it; nothing is sent to Coinbase but channel subscriptions. Recorded to sessions/ as it runs.',
  replay: 'REPLAY: a finished recording from sessions/ (hello.mode = replay), played back by mmlab serve.',
};

export const LATENCY_SOURCE = 'status.latency_ms from mmlab serve: receive time − Coinbase exchange time of the latest book/trade event. Includes local clock offset.';

/**
 * Feed latency exactly as the server sent it. Live only: a replay's status carries latency_ms = null,
 * and recorded receive times are not shown as if they were live.
 */
export function latencyText(st: StatusFrame | null, mode: Mode): string | null {
  if (mode !== 'live') return null;
  return st?.latency_ms != null ? `${st.latency_ms} ms` : '—';
}

/** Wording on every order and kill control: this is a paper bot, never an exchange order path. */
export const PAPER = {
  killLabel: 'KILL paper bot',
  killTitle: (mode: Mode) =>
    'Halt the paper bot on every product now: its simulated resting orders cancel with the cancel latency. No real orders exist; nothing is sent to Coinbase (Shift+Esc, no confirmation).' +
    (mode === 'live' ? ' Live: the paper bot is shared, so this halts it for every client of this mmlab serve.' : ''),
  resumeLabel: 'Resume paper bot…',
  resumeTitle: 'Clear the paper bot kill (asks to confirm); simulated quoting restarts at the back of the queue',
  resumeBody: (mode: Mode, reason: string | null) =>
    `Clear the paper bot kill${reason ? ` (${reason})` : ''}? Simulated quoting restarts at the back of the queue; no real orders are placed. ` +
    (mode === 'live' ? 'Recorded as a control marker in this live session, for every client of this server.' : 'Recorded as a control in the replay.'),
  resumeConfirm: 'Resume paper quoting',
  ticketTitle: 'Paper order · no real orders',
  ticket: 'Manual paper orders arrive with the ticket milestone: the server answers order and cancel controls with MM-API-005 for now. No order is ever sent to Coinbase.',
  strip: (product: string) => `Paper bot · ${product} · no real orders`,
  keysKill: 'KILL paper bot: halt every product, no confirmation',
  keysOrders: 'Manual paper orders: ticket milestone (server: MM-API-005)',
} as const;

/** Lab tab until its view is built. The engine and the study runner exist; only the in-app view does not. */
export const LAB_PLACEHOLDER =
  'The latency study runs from the command line for now: python3 -m mmlab lab sessions/<id> prints the breakeven maker fee and the 5 s edge per fill for each queue model and latency, and which fee tiers break even. The results are in the README research note. This tab will chart the same grid.';
