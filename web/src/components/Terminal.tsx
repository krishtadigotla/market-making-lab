import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Replay } from '../lib/replay';
import { replayable, useSessionList, useSessionLoad, type SessionEntry } from '../lib/useSession';
import { dur, int, px, qty, utc, utcDate } from '../lib/format';
import { Chart } from './Chart';
import { AGGS, Ladder } from './Ladder';
import { PlayButton, Readout, Scrubber, SpeedSelect, Timeline } from './Transport';

export type TransportMode = 'top' | 'chart' | 'timeline';
export type BotMode = 'inplace' | 'collapsed';

const NEEDS_ENGINE = 'Needs the paper execution engine — not built yet.';

export function Terminal({ transport, bot, review = false }: { transport: TransportMode; bot: BotMode; review?: boolean }) {
  const [list, reloadList] = useSessionList();
  const [selId, setSelId] = useState<string | null>(null);
  const sessions = list.kind === 'ready' ? list.sessions : [];
  const entry: SessionEntry | null = useMemo(() => sessions.find((s) => s.id === selId) ?? null, [sessions, selId]);
  useEffect(() => {
    if (list.kind === 'ready' && selId === null) { const first = list.sessions.find((s) => replayable(s.meta)); if (first) setSelId(first.id); }
  }, [list, selId]);
  const load = useSessionLoad(entry);

  const rp = useRef<Replay | null>(null);
  const [version, setVersion] = useState(0);
  const bump = useCallback(() => setVersion((v) => v + 1), []);
  const [playing, setPlaying] = useState(false);
  const [speed, setSpeed] = useState(1);
  const [agg, setAgg] = useState(1);
  const [chartWin, setChartWin] = useState<number | null>(60000);
  const [view, setView] = useState<'term' | 'lab'>('term');
  const [overlay, setOverlay] = useState<null | 'keys' | 'palette'>(null);

  useEffect(() => {
    setPlaying(false);
    if (load.kind !== 'ready') { rp.current = null; bump(); return; }
    const r = new Replay(load.events, load.product);
    const firstSnap = load.events.find((e) => e.kind === 'l2' && e.snapshot);
    r.seek(firstSnap && 'tsMs' in firstSnap ? firstSnap.tsMs : r.start);
    rp.current = r; bump();
  }, [load, bump]);

  // playback clock in exchange time; UI repaints at most ~15 Hz
  useEffect(() => {
    if (!playing) return;
    let raf = 0, last = performance.now(), lastPaint = 0;
    const tick = (now: number) => {
      const r = rp.current; if (!r) return;
      r.seek(r.clock + Math.max(0, now - last) * speed); last = now;
      if (r.done && r.clock >= r.end) { setPlaying(false); bump(); return; }
      if (now - lastPaint > 66) { lastPaint = now; bump(); }
      raf = requestAnimationFrame(tick);
    };
    raf = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(raf);
  }, [playing, speed, bump]);

  const seek = useCallback((t: number) => { const r = rp.current; if (!r) return; r.seek(Math.max(r.start, Math.min(r.end, t))); bump(); }, [bump]);
  const stepBy = useCallback((dir: 1 | -1) => {
    const r = rp.current; if (!r) return;
    setPlaying(false);
    if (dir === 1) r.step();
    else { const target = Math.max(0, r.cursor - 1); r.reset(); while (r.cursor < target) r.step(); }
    bump();
  }, [bump]);
  const togglePlay = useCallback(() => {
    const r = rp.current; if (!r) return;
    if (!playing && r.done) { r.reset(); }
    setPlaying((p) => !p);
  }, [playing]);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const t = e.target as HTMLElement;
      if (/^(INPUT|SELECT|TEXTAREA)$/.test(t.tagName) && !(t as HTMLInputElement).classList?.contains('scrub')) return;
      if (e.metaKey || e.ctrlKey) { if (e.key.toLowerCase() === 'k') { e.preventDefault(); setOverlay('palette'); } return; }
      if (e.key === 'Escape') { setOverlay(null); return; }
      if (overlay) return;
      if (e.key === ' ') { e.preventDefault(); togglePlay(); }
      else if (e.key === 'ArrowRight' || e.key === 'ArrowLeft') {
        e.preventDefault(); if (review) e.stopImmediatePropagation(); // keep arrows for replay stepping in the review build
        stepBy(e.key === 'ArrowRight' ? 1 : -1);
      } else if (e.key === '?') setOverlay('keys');
    };
    window.addEventListener('keydown', onKey, true);
    return () => window.removeEventListener('keydown', onKey, true);
  }, [togglePlay, stepBy, overlay, review]);

  const r = rp.current;
  const ready = load.kind === 'ready' && r;
  const warnCount = r ? r.log.filter((l) => l.level !== 'INFO').length : 0;
  const tp = r ? { playing, speed, time: r.clock, start: r.start, end: r.end, onPlay: togglePlay, onSpeed: setSpeed, onSeek: seek } : null;
  const products = load.kind === 'ready' ? load.meta.products ?? [load.product] : [];

  return (
    <div className={`app bot-${bot} tr-${transport}`}>
      <header className="top" role="banner" aria-label="Top bar">
        <span className="wordmark">mmlab</span>
        <select aria-label="Symbol" disabled={products.length < 2} value={load.kind === 'ready' ? load.product : ''}>
          {products.length ? products.map((p) => <option key={p}>{p}</option>) : <option value="">—</option>}
        </select>
        <div className="seg" role="tablist" aria-label="View">
          <button role="tab" aria-selected={view === 'term'} onClick={() => setView('term')}>Terminal</button>
          <button role="tab" aria-selected={view === 'lab'} onClick={() => setView('lab')}>Lab</button>
        </div>
        <div className="seg" aria-label="Source">
          <button disabled title="No live event source yet (mmlab live source not built)">LIVE</button>
          <button aria-pressed="true">REPLAY</button>
        </div>
        <select aria-label="Recorded session" value={selId ?? ''} onChange={(e) => setSelId(e.target.value)} disabled={list.kind !== 'ready' || !sessions.length}>
          {!sessions.length && <option value="">no sessions</option>}
          {sessions.map((s) => (
            <option key={s.id} value={s.id} disabled={!replayable(s.meta)}>
              {s.id}{s.error ? ' · unreadable' : s.meta && !replayable(s.meta) ? ` · ${s.meta.status}` : ''}
            </option>
          ))}
        </select>
        {transport === 'top' && tp && (
          <span className="tr-inline"><PlayButton {...tp} /><SpeedSelect {...tp} /><Scrubber {...tp} /><Readout {...tp} /></span>
        )}
        <span className="spacer" />
        {r && (
          <span className="pill" style={{ color: r.seqOk ? 'var(--profit)' : 'var(--alert)' }} title="Recorded feed latency: local receive time − Coinbase envelope time, including any clock offset">
            <span className="dot" /><span className="t">Coinbase {r.lastLatencyMs == null ? '—' : `${Math.round(r.lastLatencyMs)} ms`} <span className="muted">recorded</span> · {r.seqOk ? 'seq ok' : 'seq gap'}</span>
          </span>
        )}
        <span className="num clock" aria-label="Exchange time UTC">{r ? `${utc(r.clock)} UTC` : '--:--:--.--- UTC'}</span>
        <button onClick={() => setOverlay('palette')} title="Command palette (⌘K / Ctrl+K)">⌘K</button>
        <button onClick={() => setOverlay('keys')} aria-label="Hotkeys">?</button>
      </header>

      <section className="strip" role="region" aria-label="Status strip">
        <span><span className="k">Replay</span><span className="num">{r ? `${dur(r.clock - r.start)} / ${dur(r.end - r.start)}` : '—'}</span></span>
        <span title={NEEDS_ENGINE}><span className="k">PnL</span><span className="muted">— no engine</span></span>
        <span title={NEEDS_ENGINE}><span className="k">Inv</span><span className="muted">—</span></span>
        <span title={NEEDS_ENGINE}><span className="k">Fills</span><span className="muted">—</span></span>
        <span><span className="k">Alerts</span><span className="num" style={{ color: warnCount ? 'var(--alert)' : undefined }}>{r ? warnCount : '—'}</span></span>
        <span className="spacer" />
        <span className="muted mini">Recorded market only · no bot in this build</span>
        <button className="kill" disabled title="No bot is running in Replay yet; KILL arrives with the execution engine (Shift+Esc)">KILL <kbd>⇧Esc</kbd></button>
      </section>

      <div className="announce sr" aria-live="polite">{r && r.log.length ? `${r.log[r.log.length - 1].level}: ${r.log[r.log.length - 1].msg}` : ''}</div>

      {view === 'lab' ? (
        <main className="lab"><div className="lbl">Lab · latency study</div><p className="muted">The latency study needs the paper execution engine and the Lab runner. Neither is built yet, so there is nothing to show.</p></main>
      ) : !ready ? (
        <main className="center"><StatusPanel list={list} load={load} onRetry={reloadList} /></main>
      ) : (
        <>
          <main className="grid">
            <section className="ladcol" aria-label="Ladder">
              <div className="pane-h">
                <span className="lbl">Ladder</span>
                <label className="mini">agg <select value={agg} onChange={(e) => setAgg(Number(e.target.value))} aria-label="Price grouping">{AGGS.map((a) => <option key={a} value={a}>${a.toFixed(2)}</option>)}</select></label>
                <span className="spacer" />
                {r.book.twoSided && <span className="mini num">spread {px(r.book.bestAsk - r.book.bestBid)}</span>}
              </div>
              <div className="lrow lhead"><div>Bid</div><div style={{ justifyContent: 'center' }}>Price</div><div style={{ justifyContent: 'flex-start' }}>Ask</div></div>
              <Ladder book={r.book} agg={agg} version={version} />
              {r.book.twoSided && <div className="ladfoot num">bid {px(r.book.bestBid)} · ask {px(r.book.bestAsk)} · mid {px(r.book.mid!, 3)}</div>}
              {bot === 'inplace' && (
                <div className="ticket" aria-label="Paper order ticket">
                  <div className="lbl">Paper order</div>
                  <div className="empty-label">{NEEDS_ENGINE} Clicking the ladder places nothing yet.</div>
                </div>
              )}
            </section>

            <section className="chartpane" aria-label="Chart">
              <div className="pane-h">
                <span className="lbl">Chart</span>
                <div className="seg" aria-label="Window">
                  {([[30000, '30s'], [60000, '1m'], [null, 'all']] as const).map(([w, l]) => <button key={l} aria-pressed={chartWin === w} onClick={() => setChartWin(w)}>{l}</button>)}
                </div>
                <div className="legend"><span><i>—</i> mid</span><span><i>┄</i> microprice</span><span><i className="alertc">▒</i> feed gap</span><span className="muted">quotes &amp; fills: no engine yet</span></div>
              </div>
              <Chart series={load.overview.series} gaps={r.gaps} time={r.clock} start={r.start} windowMs={chartWin} />
              {transport === 'chart' && tp && (
                <div className="tr-bar"><PlayButton {...tp} /><SpeedSelect {...tp} /><Scrubber {...tp} /><Readout {...tp} /></div>
              )}
            </section>

            {bot === 'inplace' ? (
              <aside className="rail" aria-label="PnL, inventory, markouts and desk metrics">
                {['PnL · band across 3 fill models', 'Inventory & realized vol', 'Markouts · 1 / 5 / 10 / 30 s', 'Desk metrics'].map((t) => (
                  <div className="sec" key={t}><div className="lbl">{t}</div><div className="empty-label">{NEEDS_ENGINE}</div></div>
                ))}
              </aside>
            ) : (
              <aside className="rail collapsed" aria-label="Bot panels (waiting on the engine)">
                <div className="lbl">Bot panels</div>
                <p className="empty-label">Waiting on the paper execution engine. They appear here once it exists:</p>
                <ul className="mini">{['PnL band', 'Inventory & vol', 'Markouts', 'Desk metrics', 'Our fills', 'Paper orders'].map((x) => <li key={x}>{x}</li>)}</ul>
              </aside>
            )}
          </main>

          {transport === 'timeline' && tp && (
            <section className="tl-row" aria-label="Replay timeline">
              <div className="tl-ctl"><PlayButton {...tp} /><SpeedSelect {...tp} /><Readout {...tp} /></div>
              <Timeline ov={load.overview} time={r.clock} onSeek={seek} />
            </section>
          )}

          <div className="tapes">
            {bot === 'inplace' && (
              <section aria-label="Our fills">
                <div className="pane-h"><span className="lbl">Our fills</span></div>
                <div className="empty">No fills. {NEEDS_ENGINE} This replay shows the recorded market only.</div>
              </section>
            )}
            <section aria-label="Time and sales">
              <div className="pane-h"><span className="lbl">Time &amp; sales</span><span className="mini">{load.product} · recorded prints</span></div>
              <div className="tbody">
                <table className="t">
                  <thead><tr><th>Time</th><th className="l" title="Coinbase market_trades `side` field. Measured on the first recording: it is the maker side (a BUY print hit a resting bid).">Maker side</th><th>Price</th><th>Size</th></tr></thead>
                  <tbody>
                    {r.trades.slice(-100).reverse().map((t) => (
                      <tr key={t.id} className={t.fromSnapshot ? 'snap' : ''} title={t.fromSnapshot ? 'From the market_trades snapshot sent on subscribe (before the recording started)' : undefined}>
                        <td>{utc(t.tMs)}</td><td className={'l ' + (t.side === 'BUY' ? 'bidc' : 'askc')}>{t.side}</td><td>{px(t.px)}</td><td>{qty(t.qty)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
                {!r.trades.length && <div className="empty">No trades yet at this point in the recording.</div>}
              </div>
            </section>
            <section aria-label="Event log">
              <div className="pane-h"><span className="lbl">Event log</span><span className="mini">{load.meta.gaps ?? 0} recorder gaps</span></div>
              <div className="tbody">
                <table className="t">
                  <thead><tr><th>Time</th><th className="l">Level</th><th className="l">Event</th></tr></thead>
                  <tbody>
                    {r.log.slice().reverse().map((l, i) => (
                      <tr key={i}><td title={l.clock === 'recv' ? 'local receive time' : 'exchange time'}>{utc(l.tMs)}{l.clock === 'recv' ? '*' : ''}</td><td className={'l ' + (l.level === 'INFO' ? 'muted' : l.level === 'WARN' ? 'alertc' : 'neg')}>{l.level}</td><td className="l sans">{l.msg}</td></tr>
                    ))}
                  </tbody>
                </table>
                <div className="mini foot">Session {load.id} · {load.meta.venue ?? ''} · {int(load.meta.records ?? 0)} records · started {load.meta.started_ns ? `${utcDate(load.meta.started_ns / 1e6)} ${utc(load.meta.started_ns / 1e6)} UTC` : '—'} · * = local receive time</div>
              </div>
            </section>
          </div>
        </>
      )}

      {overlay && (
        <div className="overlay" onClick={(e) => { if (e.target === e.currentTarget) setOverlay(null); }}>
          <div className="dlg" role="dialog" aria-modal="true" aria-label={overlay === 'keys' ? 'Hotkeys' : 'Command palette'}>
            <div className="pane-h"><span className="lbl">{overlay === 'keys' ? 'Hotkeys' : 'Command palette'}</span><span className="spacer" /><button onClick={() => setOverlay(null)} aria-label="Close">×</button></div>
            {overlay === 'keys' ? (
              <div className="keys">
                <kbd>Space</kbd><span>Play / pause replay</span><kbd>← →</kbd><span>Step one recorded message</span>
                <kbd>Esc</kbd><span>Close panel</span><kbd>⌘K</kbd><span>Command palette</span><kbd>?</kbd><span>This sheet</span>
                <kbd className="off">B S ⇧B ⇧S C ⇧C</kbd><span className="muted">Paper orders — need the execution engine</span>
                <kbd className="off">⇧Esc</kbd><span className="muted">KILL — needs a running bot</span>
              </div>
            ) : (
              <div className="body"><p className="muted" style={{ margin: 0 }}>Saved queries need the query layer (mmlab/api), which isn't built yet.</p></div>
            )}
          </div>
        </div>
      )}
    </div>
  );
}

function StatusPanel({ list, load, onRetry }: { list: ReturnType<typeof useSessionList>[0]; load: ReturnType<typeof useSessionLoad>; onRetry: () => void }) {
  if (list.kind === 'loading') return <div className="status">Looking for recorded sessions…</div>;
  if (list.kind === 'api-down') return (
    <div className="status">
      <div className="lbl alertc">Sessions API unreachable</div>
      <p>Start it from <code>web/</code>: <code>MMLAB_SESSIONS=~/proj1/sessions npm run api</code></p>
      <p className="mini muted">{list.detail}</p><button onClick={onRetry}>Retry</button>
    </div>
  );
  if (!list.sessions.length) return <div className="status">No recordings — run <code>mmlab record</code></div>;
  if (!list.sessions.some((s) => replayable(s.meta))) return <div className="status">No finished recordings yet. Sessions still recording can be replayed once they end.</div>;
  if (load.kind === 'loading') {
    const pct = load.total ? Math.min(100, (load.read / load.total) * 100) : null;
    return (
      <div className="status" aria-busy="true">
        <div>Loading <span className="num">{load.id}</span></div>
        <div className="progress" role="progressbar" aria-valuenow={pct ?? undefined} aria-valuemin={0} aria-valuemax={100}><b style={{ width: `${pct ?? 0}%` }} /></div>
        <div className="mini muted num">{int(load.read)}{load.total ? ` / ${int(load.total)}` : ''} records</div>
      </div>
    );
  }
  if (load.kind === 'error') return <div className="status"><div className="lbl neg">Can't replay {load.id}</div><p className="mini">{load.detail}</p></div>;
  return <div className="status">Pick a session.</div>;
}
