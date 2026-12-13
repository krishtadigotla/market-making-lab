import { useCallback, useEffect, useRef, useState } from 'react';
import { StreamClient, type Session } from './stream';
import { sourceKey, type Source } from './source';

export type ListState =
  | { kind: 'loading' }
  | { kind: 'api-down'; detail: string }
  | { kind: 'ready'; sessions: Session[] };

/** GET /api/sessions from `python3 -m mmlab serve`: finished recordings only, newest first. */
export function useSessionList(): [ListState, () => void] {
  const [s, set] = useState<ListState>({ kind: 'loading' });
  const load = useCallback(() => {
    set({ kind: 'loading' });
    fetch('/api/sessions')
      .then(async (r) => { if (!r.ok) throw new Error(`HTTP ${r.status}`); return r.json(); })
      .then((j: unknown) => { if (!Array.isArray(j)) throw new Error('unexpected /api/sessions response (is this mmlab serve?)'); set({ kind: 'ready', sessions: j as Session[] }); })
      .catch((e) => set({ kind: 'api-down', detail: String(e.message ?? e) }));
  }, []);
  useEffect(load, [load]);
  return [s, load];
}

/** One stream per source (a recording or live); repaints at most 10 Hz however fast frames arrive. */
export function useStream(source: Source | null, attempt = 0): { client: StreamClient | null; version: number } {
  const [client, setClient] = useState<StreamClient | null>(null);
  const [version, setVersion] = useState(0);
  const dirty = useRef(false);
  const key = source ? sourceKey(source) : null;
  useEffect(() => {
    if (!source) { setClient(null); return; }
    const c = new StreamClient(source, 1, () => { dirty.current = true; });
    setClient(c);
    let lastBump = 0;
    const iv = setInterval(() => {
      const now = Date.now();
      // While a seek runs the server sends nothing; still repaint twice a second so the elapsed time moves.
      if (dirty.current || (c.model.seekingTo != null && now - lastBump > 500)) { dirty.current = false; lastBump = now; setVersion((v) => v + 1); }
    }, 100);
    return () => { clearInterval(iv); c.close(); };
    // One connection per source identity and reconnect attempt (the source object itself is rebuilt each render).
  }, [key, attempt]);
  return { client, version };
}
