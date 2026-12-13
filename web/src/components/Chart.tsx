import { useEffect, useRef, useState } from 'react';
import type { GapWindow, SeriesPoint } from '../lib/stream';
import type { FillFrame, QuotePoint } from '../lib/bot';
import { group } from '../lib/decimal';
import { px, utc } from '../lib/format';

type Pt = Exclude<SeriesPoint, { brk: true }>;
const isPt = (p: SeriesPoint): p is Pt => !('brk' in p);

const css = (name: string) => getComputedStyle(document.documentElement).getPropertyValue(name).trim();

type Props = { series: SeriesPoint[]; quotes?: QuotePoint[]; fills?: FillFrame[]; gaps: GapWindow[]; time: number; start: number; windowMs: number | null };

/** Mid and microprice from the streamed book frames received so far (no look-ahead). Breaks at gaps and seeks. */
export function Chart({ series, quotes = [], fills = [], gaps, time, start, windowMs }: Props) {
  const wrap = useRef<HTMLDivElement>(null), cv = useRef<HTMLCanvasElement>(null);
  const [size, setSize] = useState({ w: 0, h: 0 });
  const [hover, setHover] = useState<{ x: number; y: number; p: Pt } | null>(null);
  const geom = useRef<{ X: (t: number) => number; t0: number; t1: number; pw: number } | null>(null);

  useEffect(() => {
    const ro = new ResizeObserver(([e]) => setSize({ w: e.contentRect.width, h: e.contentRect.height }));
    if (wrap.current) ro.observe(wrap.current);
    return () => ro.disconnect();
  }, []);

  useEffect(() => {
    const c = cv.current; if (!c || !size.w || !size.h) return;
    const dpr = devicePixelRatio || 1, W = size.w, H = size.h;
    c.width = W * dpr; c.height = H * dpr;
    const ctx = c.getContext('2d')!; ctx.setTransform(dpr, 0, 0, dpr, 0, 0); ctx.clearRect(0, 0, W, H);
    const col = { text: css('--text'), muted: css('--muted'), hair: css('--hairline'), alert: css('--alert'), ground: css('--ground'), ours: css('--ours') };
    const padR = 84, padB = 18, padT = 8, pw = W - padR, ph = H - padB - padT;
    const t1 = time, t0 = windowMs ? Math.max(start, t1 - windowMs) : start;
    const span = Math.max(1, t1 - t0);
    const X = (t: number) => ((t - t0) / span) * pw;
    geom.current = { X, t0, t1, pw };
    // visible points (binary search for the window)
    let lo = 0, hi = series.length;
    while (lo < hi) { const m = (lo + hi) >> 1; if (series[m].t < t0) lo = m + 1; else hi = m; }
    let end = lo; while (end < series.length && series[end].t <= t1) end++;
    const seg = series.slice(Math.max(0, lo - 1), end), pts = seg.filter(isPt);
    ctx.font = '11px "IBM Plex Mono", ui-monospace, monospace';
    if (pts.length < 2) {
      ctx.fillStyle = col.muted; ctx.textAlign = 'center';
      ctx.fillText(series.length ? 'Not enough streamed book frames in this window yet' : 'Waiting for the first valid two-sided book…', W / 2, H / 2);
      return;
    }
    let yLo = Infinity, yHi = -Infinity;
    for (const p of pts) { yLo = Math.min(yLo, p.mid, p.micro); yHi = Math.max(yHi, p.mid, p.micro); }
    // our quotes and fills in this window widen the range so they are never drawn off-canvas
    const qv = quotes.filter((q) => q.t >= t0 && q.t <= t1), fv = fills.filter((f) => f.ts_exch_us != null && f.ts_exch_us / 1000 >= t0 && f.ts_exch_us / 1000 <= t1);
    for (const q of qv) for (const v of [q.bid, q.ask]) if (v != null) { yLo = Math.min(yLo, v); yHi = Math.max(yHi, v); }
    for (const f of fv) { const v = parseFloat(f.price); yLo = Math.min(yLo, v); yHi = Math.max(yHi, v); }
    const pad = Math.max((yHi - yLo) * 0.1, 0.5); yLo -= pad; yHi += pad;
    const Y = (v: number) => padT + ((yHi - v) / (yHi - yLo)) * ph;
    // grid + price axis
    const raw = (yHi - yLo) / 5, mag = 10 ** Math.floor(Math.log10(raw)), stepY = [1, 2, 2.5, 5, 10].map((x) => x * mag).find((x) => x >= raw)!;
    ctx.strokeStyle = col.hair; ctx.lineWidth = 1; ctx.fillStyle = col.muted; ctx.textAlign = 'left'; ctx.textBaseline = 'middle';
    for (let v = Math.ceil(yLo / stepY) * stepY; v <= yHi; v += stepY) { const y = Math.round(Y(v)) + 0.5; ctx.beginPath(); ctx.moveTo(0, y); ctx.lineTo(pw, y); ctx.stroke(); ctx.fillText(px(v), pw + 6, y); }
    // time axis
    const steps = [1000, 2000, 5000, 10000, 15000, 30000, 60000, 120000, 300000, 600000];
    const tstep = steps.find((s) => span / s <= 6) ?? 1800000;
    ctx.textAlign = 'center'; ctx.textBaseline = 'alphabetic';
    for (let t = Math.ceil(t0 / tstep) * tstep; t <= t1; t += tstep) { const x = Math.round(X(t)) + 0.5; ctx.beginPath(); ctx.moveTo(x, padT); ctx.lineTo(x, padT + ph); ctx.stroke(); if (x >= 28 && x <= pw - 28) ctx.fillText(utc(t).slice(0, 8), x, H - 4); } // a label that would be clipped at an edge is left off; its gridline stays
    // gap windows
    for (const g of gaps) {
      const a = X(Math.max(g.t0 ?? t0, t0)), b = X(Math.min(g.t1 ?? t1, t1)); if (b < 0 || a > pw) continue;
      if (g.t0 == null) continue;
      ctx.globalAlpha = 0.14; ctx.fillStyle = col.alert; ctx.fillRect(a, padT, Math.max(2, b - a), ph); ctx.globalAlpha = 1;
      ctx.fillStyle = col.alert; ctx.textAlign = 'left'; ctx.fillText('gap', a + 3, padT + 12);
    }
    const line = (key: 'mid' | 'micro', color: string, w: number, dash: number[]) => {
      ctx.setLineDash(dash); ctx.strokeStyle = color; ctx.lineWidth = w; ctx.beginPath();
      let prev: Pt | null = null;
      for (const p of seg) {
        if (!isPt(p)) { prev = null; continue; } // gap or seek: lift the pen
        const x = Math.max(0, X(p.t)), y = Y(p[key]);
        if (prev) { ctx.lineTo(x, Y(prev[key])); ctx.lineTo(x, y); } else ctx.moveTo(x, y);
        prev = p;
      }
      if (prev) ctx.lineTo(X(t1), Y(prev[key]));
      ctx.stroke(); ctx.setLineDash([]);
    };
    line('micro', col.muted, 1, [4, 3]);
    line('mid', col.text, 1.5, []);
    // our resting quotes (quotes frames): steps, lifted where a side is null
    if (quotes.length) {
      let i0 = 0; while (i0 < quotes.length && quotes[i0].t < t0) i0++;
      const seg = quotes.slice(Math.max(0, i0 - 1)).filter((q) => q.t <= t1);
      ctx.strokeStyle = col.ours; ctx.lineWidth = 1;
      for (const side of ['bid', 'ask'] as const) {
        ctx.beginPath(); let prev: number | null = null;
        for (const q of seg) {
          const x = Math.max(0, X(q.t)), v = q[side];
          if (prev != null) ctx.lineTo(x, Y(prev));
          if (v == null) { prev = null; continue; }
          if (prev == null) ctx.moveTo(x, Y(v)); else ctx.lineTo(x, Y(v));
          prev = v;
        }
        if (prev != null && seg.length) ctx.lineTo(X(t1), Y(prev));
        ctx.stroke();
      }
    }
    // our fills (primary model): ▲ buy, ▼ sell, at the fill price
    ctx.fillStyle = col.ours;
    for (const f of fv) {
      const x = X(f.ts_exch_us! / 1000), y = Y(parseFloat(f.price)), d = f.side === 'buy' ? 1 : -1;
      ctx.beginPath(); ctx.moveTo(x, y); ctx.lineTo(x - 4, y + 7 * d); ctx.lineTo(x + 4, y + 7 * d); ctx.closePath(); ctx.fill();
    }
    // last mid tag
    const last = pts[pts.length - 1], ly = Y(last.mid);
    ctx.fillStyle = col.ground; ctx.fillRect(pw + 1, ly - 9, padR - 2, 18);
    ctx.strokeStyle = col.text; ctx.strokeRect(pw + 1.5, ly - 8.5, padR - 3, 17);
    ctx.fillStyle = col.text; ctx.textAlign = 'left'; ctx.textBaseline = 'middle'; ctx.fillText(group(last.midS), pw + 6, ly);
  }, [series, quotes, fills, gaps, time, start, windowMs, size]);

  const onMove = (e: React.MouseEvent) => {
    const g = geom.current; if (!g) return;
    const r = (e.target as HTMLElement).getBoundingClientRect(), x = e.clientX - r.left;
    if (x > g.pw) { setHover(null); return; }
    const t = g.t0 + (x / g.pw) * (g.t1 - g.t0);
    let lo = 0, hi = series.length - 1;
    if (hi < 0 || series[0].t > t) { setHover(null); return; }
    while (lo < hi) { const m = (lo + hi + 1) >> 1; if (series[m].t <= t) lo = m; else hi = m - 1; }
    const p = series[lo];
    setHover(isPt(p) ? { x, y: e.clientY - r.top, p } : null);
  };

  const lastPt = (() => { for (let i = series.length - 1; i >= 0; i--) { const p = series[i]; if (isPt(p) && p.t <= time) return p; } return null; })();
  return (
    <div ref={wrap} className="chartwrap">
      <canvas ref={cv} role="img" aria-label={lastPt ? `Mid ${group(lastPt.midS)} at ${utc(lastPt.t)} UTC` : 'Chart: no valid book yet'} onMouseMove={onMove} onMouseLeave={() => setHover(null)} />
      {hover && (
        <div className="tip" style={{ left: Math.min(hover.x + 12, size.w - 190), top: hover.y + 12 }}>
          {utc(hover.p.t)} UTC exch<br />mid {group(hover.p.midS)} (book)<br />microprice {group(hover.p.microS)} (top level)
        </div>
      )}
    </div>
  );
}
