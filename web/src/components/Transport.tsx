import { useEffect, useRef, useState } from 'react';
import type { Overview } from '../lib/replay';
import { dur } from '../lib/format';

export const SPEEDS = [1, 2, 5, 10, 30];

export type TransportProps = {
  playing: boolean; speed: number; time: number; start: number; end: number;
  onPlay: () => void; onSpeed: (s: number) => void; onSeek: (t: number) => void;
};

export function PlayButton({ playing, onPlay }: Pick<TransportProps, 'playing' | 'onPlay'>) {
  return <button className="play" onClick={onPlay} aria-label={playing ? 'Pause replay (Space)' : 'Play replay (Space)'} title="Space">{playing ? '❚❚' : '▶'}</button>;
}
export function SpeedSelect({ speed, onSpeed }: Pick<TransportProps, 'speed' | 'onSpeed'>) {
  return (
    <select aria-label="Replay speed" value={speed} onChange={(e) => onSpeed(Number(e.target.value))}>
      {SPEEDS.map((s) => <option key={s} value={s}>{s}×</option>)}
    </select>
  );
}
export const Readout = ({ time, start, end }: Pick<TransportProps, 'time' | 'start' | 'end'>) => (
  <span className="num readout">{dur(time - start)} <span className="muted">/ {dur(end - start)}</span></span>
);
export function Scrubber({ time, start, end, onSeek, className }: Pick<TransportProps, 'time' | 'start' | 'end' | 'onSeek'> & { className?: string }) {
  return <input className={'scrub ' + (className ?? '')} type="range" aria-label="Replay position" min={0} max={Math.max(1, Math.round(end - start))} step={1} value={Math.round(time - start)} onChange={(e) => onSeek(start + Number(e.target.value))} />;
}

/** V3: whole-session overview — trade-count histogram, mid path, gap windows, playhead. Click or drag to seek. */
export function Timeline({ ov, time, onSeek }: { ov: Overview; time: number; onSeek: (t: number) => void }) {
  const wrap = useRef<HTMLDivElement>(null), cv = useRef<HTMLCanvasElement>(null);
  const [w, setW] = useState(0);
  const H = 56;
  useEffect(() => {
    const ro = new ResizeObserver(([e]) => setW(e.contentRect.width));
    if (wrap.current) ro.observe(wrap.current);
    return () => ro.disconnect();
  }, []);
  useEffect(() => {
    const c = cv.current; if (!c || !w) return;
    const dpr = devicePixelRatio || 1; c.width = w * dpr; c.height = H * dpr;
    const ctx = c.getContext('2d')!; ctx.setTransform(dpr, 0, 0, dpr, 0, 0); ctx.clearRect(0, 0, w, H);
    const v = (n: string) => getComputedStyle(document.documentElement).getPropertyValue(n).trim();
    const span = Math.max(1, ov.end - ov.start), X = (t: number) => ((t - ov.start) / span) * w;
    // trade counts per bucket
    const nb = Math.max(1, Math.floor(w / 3)), counts = new Array(nb).fill(0);
    for (const t of ov.tradeTimes) counts[Math.min(nb - 1, Math.max(0, Math.floor(((t - ov.start) / span) * nb)))]++;
    const maxC = Math.max(1, ...counts);
    ctx.fillStyle = v('--hairline');
    counts.forEach((cnt, i) => { const h = (cnt / maxC) * 18; ctx.fillRect(i * (w / nb), H - h, Math.max(1, w / nb - 1), h); });
    // gaps
    ctx.globalAlpha = 0.25; ctx.fillStyle = v('--alert');
    for (const g of ov.gaps) ctx.fillRect(X(g.t0), 0, Math.max(2, X(g.t1 ?? ov.end) - X(g.t0)), H);
    ctx.globalAlpha = 1;
    for (const m of ov.markers) { ctx.fillStyle = v('--alert'); ctx.fillRect(X(m.t), 0, 1, H); }
    // mid path: played part in text colour, the rest muted
    if (ov.series.length > 1) {
      let lo = Infinity, hi = -Infinity; for (const p of ov.series) { lo = Math.min(lo, p.mid); hi = Math.max(hi, p.mid); }
      const pad = Math.max((hi - lo) * 0.1, 0.01), Y = (m: number) => 4 + ((hi + pad - m) / (hi - lo + 2 * pad)) * (H - 26);
      const stride = Math.max(1, Math.floor(ov.series.length / (w * 2)));
      for (const [color, from, to] of [[v('--muted'), time, Infinity], [v('--text'), -Infinity, time]] as const) {
        ctx.strokeStyle = color; ctx.lineWidth = 1; ctx.beginPath(); let on = false;
        for (let i = 0; i < ov.series.length; i += stride) { const p = ov.series[i]; if (p.t < from || p.t > to) continue; const x = X(p.t), y = Y(p.mid); if (on) ctx.lineTo(x, y); else { ctx.moveTo(x, y); on = true; } }
        ctx.stroke();
      }
    }
    ctx.fillStyle = v('--ours'); ctx.fillRect(Math.round(X(time)) - 1, 0, 2, H);
  }, [ov, time, w]);

  const seekAt = (clientX: number) => {
    const r = wrap.current!.getBoundingClientRect();
    onSeek(ov.start + Math.min(1, Math.max(0, (clientX - r.left) / r.width)) * (ov.end - ov.start));
  };
  const drag = useRef(false);
  return (
    <div ref={wrap} className="timeline" onPointerDown={(e) => { drag.current = true; (e.target as Element).setPointerCapture(e.pointerId); seekAt(e.clientX); }}
      onPointerMove={(e) => { if (drag.current) seekAt(e.clientX); }} onPointerUp={() => { drag.current = false; }}>
      <canvas ref={cv} style={{ width: '100%', height: H }} role="img" aria-label="Session overview: mid path, trade counts, feed gaps and the playhead" />
    </div>
  );
}
