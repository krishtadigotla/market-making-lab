import { useCallback, useEffect, useState } from 'react';
import { parseRecord, type FeedEvent, type RawRecord } from './coinbase';
import { overview, type Overview } from './replay';

export type SessionMeta = {
  schema_version: number; status: string; products?: string[]; records?: number;
  started_ns?: number; ended_ns?: number; gaps?: number; venue?: string; requested_duration_s?: number;
  fee_table?: { retrieved?: string; verified?: boolean };
};
export type SessionEntry = { id: string; meta?: SessionMeta; error?: string };

export type ListState =
  | { kind: 'loading' }
  | { kind: 'api-down'; detail: string }
  | { kind: 'ready'; sessions: SessionEntry[] };

export type LoadState =
  | { kind: 'idle' }
  | { kind: 'loading'; id: string; read: number; total: number | null }
  | { kind: 'error'; id: string; detail: string }
  | { kind: 'ready'; id: string; meta: SessionMeta; events: FeedEvent[]; overview: Overview; product: string };

export const replayable = (m?: SessionMeta) => !!m && (m.status === 'complete' || m.status === 'interrupted');

export function useSessionList(): [ListState, () => void] {
  const [s, set] = useState<ListState>({ kind: 'loading' });
  const load = useCallback(() => {
    set({ kind: 'loading' });
    fetch('/api/sessions')
      .then(async (r) => { if (!r.ok) throw new Error(`HTTP ${r.status}`); return r.json(); })
      .then((j) => set({ kind: 'ready', sessions: j.sessions }))
      .catch((e) => set({ kind: 'api-down', detail: String(e.message ?? e) }));
  }, []);
  useEffect(load, [load]);
  return [s, load];
}

export function useSessionLoad(entry: SessionEntry | null): LoadState {
  const [s, set] = useState<LoadState>({ kind: 'idle' });
  useEffect(() => {
    if (!entry || !entry.meta || !replayable(entry.meta)) { set({ kind: 'idle' }); return; }
    const meta = entry.meta, id = entry.id, ctrl = new AbortController();
    const total = typeof meta.records === 'number' ? meta.records : null;
    set({ kind: 'loading', id, read: 0, total });
    (async () => {
      const r = await fetch(`/api/sessions/${encodeURIComponent(id)}/records`, { signal: ctrl.signal });
      if (!r.ok) { const j = await r.json().catch(() => ({})); throw new Error(j.detail ?? j.title ?? `HTTP ${r.status}`); }
      const reader = r.body!.pipeThrough(new TextDecoderStream()).getReader();
      const events: FeedEvent[] = [];
      let buf = '', read = 0, lastPaint = 0;
      for (;;) {
        const { value, done } = await reader.read();
        if (value) buf += value;
        let nl: number;
        while ((nl = buf.indexOf('\n')) >= 0) {
          const line = buf.slice(0, nl); buf = buf.slice(nl + 1);
          if (!line) continue;
          const rec = JSON.parse(line) as RawRecord & { error?: string };
          if (rec.error) throw new Error(rec.error);
          for (const e of parseRecord(rec)) events.push(e);
          read++;
        }
        if (performance.now() - lastPaint > 100) { lastPaint = performance.now(); set({ kind: 'loading', id, read, total }); }
        if (done) break;
      }
      if (total !== null && read !== total) throw new Error(`MM-SES-003: meta.json says ${total} records, received ${read}`);
      const product = meta.products?.[0] ?? 'BTC-USD';
      set({ kind: 'ready', id, meta, events, overview: overview(events, product), product });
    })().catch((e) => { if (!ctrl.signal.aborted) set({ kind: 'error', id, detail: String(e.message ?? e) }); });
    return () => ctrl.abort();
  }, [entry]);
  return s;
}
