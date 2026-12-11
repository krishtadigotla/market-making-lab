// Scratch review page for /design-shotgun choice replay-terminal-a21j. Dev-only; removed on promote or abandon.
import { useEffect, useState } from 'react';
import { Terminal, type BotMode, type TransportMode } from '../../components/Terminal';
import './variant-switcher.js';

const T: Record<string, TransportMode> = { V1: 'top', V2: 'chart', V3: 'timeline' };
const B: Record<string, BotMode> = { V1: 'inplace', V2: 'collapsed' };

/** One invisible element per version; the switcher hides all but the active one per slot, and the Terminal follows. */
function activeIn(slot: string): string | null {
  const el = document.querySelector<HTMLElement>(`[data-slot="${slot}"][data-variant]:not([hidden])`);
  return el?.dataset.variant ?? null;
}

export default function Page() {
  const [t, setT] = useState<TransportMode>('top');
  const [b, setB] = useState<BotMode>('inplace');
  useEffect(() => {
    const sync = () => { const a = activeIn('1'), c = activeIn('2'); if (a && T[a]) setT(T[a]); if (c && B[c]) setB(B[c]); };
    const mo = new MutationObserver(sync);
    document.querySelectorAll('[data-slot]').forEach((n) => mo.observe(n, { attributes: true, attributeFilter: ['hidden'] }));
    sync();
    return () => mo.disconnect();
  }, []);
  return (
    <>
      <div style={{ height: 'calc(100vh - 124px)' }}><Terminal transport={t} bot={b} review /></div>
      <div data-slot="1" data-variant="V1" data-variant-name="Top-bar transport" />
      <div data-slot="1" data-variant="V2" data-variant-name="Chart transport" />
      <div data-slot="1" data-variant="V3" data-variant-name="Session timeline" />
      <div data-slot="2" data-variant="V1" data-variant-name="Bot panels in place" />
      <div data-slot="2" data-variant="V2" data-variant-name="Bot panels collapsed" />
      <gstack-variant-switcher choice-id="replay-terminal-a21j"></gstack-variant-switcher>
    </>
  );
}

declare module 'react' {
  namespace JSX { interface IntrinsicElements { 'gstack-variant-switcher': React.DetailedHTMLProps<React.HTMLAttributes<HTMLElement>, HTMLElement> & { 'choice-id'?: string } } }
}
