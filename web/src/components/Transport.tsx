import { useEffect, useRef, useState } from 'react';
import { int, utc } from '../lib/format';
import type { GapWindow, SeriesPoint, Trade } from '../lib/stream';

/** The server clamps speed to 0.25–64× (stream format v1). */
export const SPEEDS = [0.25, 0.5, 1, 2, 4, 8, 16, 32, 64];

export type TransportProps = {
  playing: boolean; speed: number;
  pos: number; total: number;                       // release positions: what the server seeks by
  onPlay: () => void; onSpeed: (s: number) => void; onSeek: (pos: number) => void;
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
export const Readout = ({ pos, total }: Pick<TransportProps, 'pos' | 'total'>) => (
  <span className="num readout" title="Recorded message: stream release position / records in the session">msg {int(Math.max(0, pos) + 1)} <span className="muted">/ {int(total)}</span></span>
);


/**
 * V3: session timeline over release positions. It draws only what has streamed in this
 * connection (mid path, trade counts, gaps): the stream carries no whole-session overview.
 */
export function Timeline({ series, trades, gaps, pos, total, onSeek, startUs = null, endUs = null }: { series: SeriesPoint[]; trades: Trade[]; gaps: GapWindow[]; pos: number; total: number; onSeek: (pos: number) => void; startUs?: number | null; endUs?: number | null }) {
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
    const N = Math.max(1, total), X = (p: number) => (p / N) * w, px = X(Math.max(0, pos));
    // trade counts per bucket (received trades only)
    const nb = Math.max(1, Math.floor(w / 3)), counts = new Array(nb).fill(0);
    for (const t of trades) counts[Math.min(nb - 1, Math.max(0, Math.floor((t.pos / N) * nb)))]++;
    const maxC = Math.max(1, ...counts);
    ctx.fillStyle = v('--hairline');
    counts.forEach((cnt, i) => { if (cnt) { const h = (cnt / maxC) * 18; ctx.fillRect(i * (w / nb), H - h, Math.max(1, w / nb - 1), h); } });
    for (const g of gaps) { ctx.fillStyle = v('--alert'); ctx.fillRect(X(g.pos), 0, 1, H); }
    // mid path as streamed, broken at gaps and seeks
    const pts = series.filter((p): p is Extract<SeriesPoint, { mid: number }> => !('brk' in p));
    if (pts.length > 1) {
      let lo = Infinity, hi = -Infinity; for (const p of pts) { lo = Math.min(lo, p.mid); hi = Math.max(hi, p.mid); }
      const pad = Math.max((hi - lo) * 0.1, 0.01), Y = (m: number) => 4 + ((hi + pad - m) / (hi - lo + 2 * pad)) * (H - 26);
      ctx.strokeStyle = v('--text'); ctx.lineWidth = 1; ctx.beginPath(); let on = false;
      for (const p of series) { if ('brk' in p) { on = false; continue; } const x = X(p.pos), y = Y(p.mid); if (on) ctx.lineTo(x, y); else { ctx.moveTo(x, y); on = true; } }
      ctx.stroke();
    }
    // The axis is recorded messages, not time: only its two ends have a known clock time (recorder start and end).
    ctx.fillStyle = v('--muted'); ctx.font = '11px "IBM Plex Mono", monospace';
    const startL = startUs != null ? `${utc(startUs / 1000)} UTC` : '', endL = endUs != null ? `${utc(endUs / 1000)} UTC` : '';
    ctx.textAlign = 'left'; if (startL) ctx.fillText(startL, 4, H - 4);
    ctx.textAlign = 'right'; if (endL) ctx.fillText(endL, w - 4, H - 4);
    ctx.font = '11px "IBM Plex Sans", sans-serif'; ctx.textAlign = 'left';
    const nsX = px + 8; // just right of the playhead: the part of the axis this connection has not received
    if (nsX + ctx.measureText('not streamed yet').width < w - 4) ctx.fillText('not streamed yet', nsX, 12);
    ctx.fillStyle = v('--ours'); ctx.fillRect(Math.round(px) - 1, 0, 2, H);
  }, [series, trades, gaps, pos, total, w]);

  const seekAt = (clientX: number) => {
    const r = wrap.current!.getBoundingClientRect();
    onSeek(Math.min(1, Math.max(0, (clientX - r.left) / r.width)) * Math.max(0, total - 1));
  };
  const drag = useRef(false);
  return (
    <div ref={wrap} className="timeline" tabIndex={0} role="slider" aria-label="Replay position (recorded message)"
      aria-valuemin={1} aria-valuemax={Math.max(1, total)} aria-valuenow={Math.max(0, pos) + 1} aria-valuetext={`message ${Math.max(0, pos) + 1} of ${total}`}
      onKeyDown={(e) => {
        // ← → stay the global step hotkeys; these move in bigger jumps.
        const big = Math.max(1, Math.round(total / 100));
        const to = e.key === 'Home' ? 0 : e.key === 'End' ? total - 1 : e.key === 'PageUp' ? pos + big : e.key === 'PageDown' ? pos - big : null;
        if (to != null) { e.preventDefault(); onSeek(Math.min(total - 1, Math.max(0, to))); }
      }}
      onPointerDown={(e) => { drag.current = true; (e.target as Element).setPointerCapture(e.pointerId); seekAt(e.clientX); }}
      onPointerMove={(e) => { if (drag.current) seekAt(e.clientX); }} onPointerUp={() => { drag.current = false; }}>
      <canvas ref={cv} style={{ width: '100%', height: H }} role="img" aria-label="Session timeline by recorded message: streamed mid path, trade counts, feed gaps and the playhead" title={startUs != null && endUs != null ? `Recorder start ${utc(startUs / 1000)} UTC → end ${utc(endUs / 1000)} UTC (local clock, /api/sessions). The axis is recorded messages, not time.` : undefined} />
    </div>
  );
}
