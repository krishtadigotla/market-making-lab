import { useCallback, useEffect, useMemo, useState } from 'react';
import { group } from '../lib/decimal';
import { AGGS } from '../lib/ladder';
import { bookState } from '../lib/stream';
import { useSessionList, useStream } from '../lib/useStream';
import { int, utc, utcDate } from '../lib/format';
import { Chart } from './Chart';
import { Ladder, LADDER_LABEL } from './Ladder';
import { PlayButton, Readout, Scrubber, SpeedSelect, Timeline } from './Transport';

export type TransportMode = 'top' | 'chart' | 'timeline';
export type BotMode = 'inplace' | 'collapsed';

const NEEDS_ENGINE = 'Needs the paper execution engine — not built yet.';
const FEED_COLOR: Record<string, string> = { replay: 'var(--profit)', live: 'var(--profit)', gap: 'var(--alert)', stale: 'var(--alert)', ended: 'var(--muted)', connecting: 'var(--muted)' };

export function Terminal({ transport, bot, review = false }: { transport: TransportMode; bot: BotMode; review?: boolean }) {
  const [list, reloadList] = useSessionList();
  const [selId, setSelId] = useState<string | null>(null);
  const sessions = useMemo(() => (list.kind === 'ready' ? list.sessions : []), [list]);
  useEffect(() => { if (list.kind === 'ready' && selId === null && list.sessions.length) setSelId(list.sessions[0].id); }, [list, selId]);
  const { client } = useStream(selId);

  const [agg, setAgg] = useState('1');
  const [chartWin, setChartWin] = useState<number | null>(60000);
  const [view, setView] = useState<'term' | 'lab'>('term');
  const [overlay, setOverlay] = useState<null | 'keys' | 'palette'>(null);

  const m = client?.model ?? null;
  const st = m?.status ?? null;
  const ended = st?.feed === 'ended';
  const playing = !!st?.playing;
  const togglePlay = useCallback(() => {
    if (!client) return;
    if (ended) { client.seek(0); client.play(); } else if (client.model.status?.playing) client.pause(); else client.play();
  }, [client, ended]);
  // The server's seek(N) leaves the state just before N, so one step forward is seek(pos + 2).
  const stepBy = useCallback((dir: 1 | -1) => {
    if (!client) return;
    client.pause();
    const cur = client.model.pos;
    client.seek(dir === 1 ? cur + 2 : Math.max(0, cur));
  }, [client]);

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

  const hello = m?.hello ?? null;
  const ses = hello?.session ?? null;
  const ready = !!(client && hello);
  const book = m?.book ?? null;
  const warnCount = m ? m.log.filter((l) => l.level !== 'INFO').length : 0;
  const tUs = m?.tUs ?? null;
  const total = ses?.records ?? 1;
  const tp = client && m ? {
    playing, speed: st?.speed ?? hello?.speed ?? 1, pos: m.seekingTo ?? m.pos, total,
    onPlay: togglePlay, onSpeed: (x: number) => client.speed(x), onSeek: (p: number) => client.seek(p),
  } : null;
  const products = hello?.products ?? [];
  const feed = client?.conn === 'closed' ? 'disconnected' : client?.conn === 'connecting' ? 'connecting' : st?.feed ?? 'connecting';

  return (
    <div className={`app bot-${bot} tr-${transport}`}>
      <header className="top" role="banner" aria-label="Top bar">
        <span className="wordmark">mmlab</span>
        <select aria-label="Symbol" disabled={products.length < 2} value={products[0] ?? ''}>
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
            <option key={s.id} value={s.id}>
              {s.id}{s.status && s.status !== 'complete' ? ` · ${s.status}` : ''}
            </option>
          ))}
        </select>
        {transport === 'top' && tp && (
          <span className="tr-inline"><PlayButton {...tp} /><SpeedSelect {...tp} /><Scrubber {...tp} /><Readout {...tp} /></span>
        )}
        <span className="spacer" />
        {client && (
          <span className="pill" style={{ color: FEED_COLOR[feed] ?? 'var(--loss)' }} title={feed === 'gap' ? 'Sequence gap or disconnect in the recording: book invalid until the next snapshot' : feed === 'disconnected' ? client.closeReason : 'Stream state from mmlab serve'}>
            <span className="dot" /><span className="t">Coinbase · {feed === 'gap' ? 'gap · book invalid' : feed}{st?.latency_ms != null ? ` · ${Math.round(st.latency_ms)} ms` : ''}</span>
          </span>
        )}
        <span className="num clock" title="Latest Coinbase exchange timestamp in the stream"><span className="k">Exch</span> {tUs != null ? `${utc(tUs / 1000)} UTC` : '--:--:--.--- UTC'}</span>
        <button onClick={() => setOverlay('palette')} title="Command palette (⌘K / Ctrl+K)">⌘K</button>
        <button onClick={() => setOverlay('keys')} aria-label="Hotkeys">?</button>
      </header>

      <section className="strip" role="region" aria-label="Status strip">
        <span title="Release position from the stream / records in the session (mmlab serve)"><span className="k">Msg</span><span className="num">{tp ? `${int(Math.max(0, tp.pos) + 1)} / ${int(total)}` : '—'}</span></span>
        <span title="duration_s from /api/sessions: recorder start to end, local clock"><span className="k">Rec</span><span className="num">{ses?.duration_s != null ? `${ses.duration_s} s` : '—'}</span></span>
        <span title={NEEDS_ENGINE}><span className="k">PnL</span><span className="muted">— no engine</span></span>
        <span title={NEEDS_ENGINE}><span className="k">Inv</span><span className="muted">—</span></span>
        <span title={NEEDS_ENGINE}><span className="k">Fills</span><span className="muted">—</span></span>
        <span title="WARN and ERROR entries in the event log"><span className="k">Alerts</span><span className="num" style={{ color: warnCount ? 'var(--alert)' : undefined }}>{m ? warnCount : '—'}</span></span>
        <span className="spacer" />
        <span className="muted mini">Recorded market only · no bot in this build</span>
        <button className="kill" disabled title="No bot is running in Replay yet; KILL arrives with the execution engine (Shift+Esc)">KILL <kbd>⇧Esc</kbd></button>
      </section>

      <div className="announce sr" aria-live="polite">{m && m.log.length ? `${m.log[m.log.length - 1].level}: ${m.log[m.log.length - 1].msg}` : ''}</div>

      {view === 'lab' ? (
        <main className="lab"><div className="lbl">Lab · latency study</div><p className="muted">The latency study needs the paper execution engine and the Lab runner. Neither is built yet, so there is nothing to show.</p></main>
      ) : !ready ? (
        <main className="center"><StatusPanel list={list} client={client} onRetry={reloadList} /></main>
      ) : (
        <>
          <main className="grid">
            <section className="ladcol" aria-label="Ladder">
              <div className="pane-h">
                <span className="lbl">Ladder</span>
                <label className="mini">agg <select value={agg} onChange={(e) => setAgg(e.target.value)} aria-label="Price grouping">{AGGS.map((a) => <option key={a} value={a}>${a}</option>)}</select></label>
                <span className="spacer" />
                {(() => { const s = bookState(book, m!.seekingTo != null); return s === 'two-sided' ? book!.spread != null && <span className="mini num" title="spread from the book frame">spread {book!.spread}</span> : <span className={'mini ' + (s === 'invalid' ? 'alertc' : 'muted')} role="status">{LADDER_LABEL[s]}</span>; })()}
              </div>
              <div className="lrow lhead"><div>Bid</div><div style={{ justifyContent: 'center' }}>Price</div><div style={{ justifyContent: 'flex-start' }}>Ask</div></div>
              <Ladder book={book} agg={agg} seeking={m!.seekingTo != null} />
              <div className="ladfoot num" title="best_bid, best_ask and mid fields of the latest book frame from mmlab serve">
                <div>{book?.valid && book.mid != null ? <>bid {group(book.best_bid!)} · ask {group(book.best_ask!)}</> : '—'}</div>
                <div>{book?.valid && book.mid != null ? <>mid {group(book.mid)}</> : ''} <span className="muted">· book top {hello!.book_depth} · {hello!.conflation_ms} ms</span></div>
              </div>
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
                <div className="legend"><span title="mid field of each book frame"><i>—</i> mid (book)</span><span title="computed exactly in the UI from the top bid and ask level of each book frame"><i>┄</i> microprice (top level)</span><span><i className="alertc">▒</i> feed gap</span><span className="muted">quotes &amp; fills: no engine yet</span></div>
              </div>
              <Chart series={m!.series} gaps={m!.gaps} time={tUs != null ? tUs / 1000 : 0} start={ses?.started_us != null ? ses.started_us / 1000 : 0} windowMs={chartWin} />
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
              <Timeline series={m!.series} trades={m!.trades} gaps={m!.gaps} pos={tp.pos} total={total} onSeek={tp.onSeek} />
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
              <div className="pane-h"><span className="lbl">Time &amp; sales</span><span className="mini">{products[0]} · trades frames · exch time</span></div>
              <div className="tbody">
                <table className="t">
                  <thead><tr><th>Time</th><th className="l" title="Aggressor (taker) side, converted by mmlab from Coinbase's maker-side field. Colour = the book side it traded against: a buy lifts the ask, a sell hits the bid.">Aggressor</th><th>Price</th><th>Size</th></tr></thead>
                  <tbody>
                    {m!.trades.slice(-100).reverse().map((t) => (
                      <tr key={`${t.pos}-${t.id}`}>
                        <td>{t.ts_exch_us != null ? utc(t.ts_exch_us / 1000) : '—'}</td><td className={'l ' + (t.aggressor === 'buy' ? 'askc' : 'bidc')}>{t.aggressor === 'buy' ? 'Buy' : 'Sell'}</td><td>{group(t.price)}</td><td>{t.size}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
                {!m!.trades.length && <div className="empty">No trades yet at this point in the recording.</div>}
              </div>
            </section>
            <section aria-label="Event log">
              <div className="pane-h"><span className="lbl">Event log</span><span className="mini"><span title="gaps field from /api/sessions">{ses?.gaps ?? 0} recorder gaps</span> · stream + UI</span></div>
              <div className="tbody">
                <table className="t">
                  <thead><tr><th>Time</th><th className="l">Level</th><th className="l">Event</th></tr></thead>
                  <tbody>
                    {m!.log.slice().reverse().map((l, i) => (
                      <tr key={i}><td title="exchange time">{l.tUs != null ? utc(l.tUs / 1000) : '—'}</td><td className={'l ' + (l.level === 'INFO' ? 'muted' : l.level === 'WARN' ? 'alertc' : 'neg')}>{l.level}</td><td className="l sans">{l.msg}</td></tr>
                    ))}
                  </tbody>
                </table>
                <div className="mini foot">Session {ses?.id} · {int(ses?.records ?? 0)} records · recorder start (local clock) {ses?.started_us != null ? `${utcDate(ses.started_us / 1000)} ${utc(ses.started_us / 1000)} UTC` : '—'} · via mmlab serve, stream v1</div>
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
                <kbd>Space</kbd><span>Play / pause replay</span><kbd>← →</kbd><span>Pause and step one recorded message</span>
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

function StatusPanel({ list, client, onRetry }: { list: ReturnType<typeof useSessionList>[0]; client: ReturnType<typeof useStream>['client']; onRetry: () => void }) {
  if (list.kind === 'loading') return <div className="status">Looking for recorded sessions…</div>;
  if (list.kind === 'api-down') return (
    <div className="status">
      <div className="lbl alertc">mmlab serve unreachable</div>
      <p>Start it from the repo root: <code>python3 -m mmlab serve --sessions ~/proj1/sessions</code></p>
      <p className="mini muted">{list.detail}</p><button onClick={onRetry}>Retry</button>
    </div>
  );
  if (!list.sessions.length) return <div className="status">No finished recordings. Run <code>mmlab record</code>; a recording in progress appears here once it ends.</div>;
  const err = client?.model.error;
  if (err) return <div className="status"><div className="lbl neg">{err.code}</div><p>{err.message}</p><p className="mini">{err.fix}</p></div>;
  if (client?.conn === 'closed') return <div className="status"><div className="lbl neg">Replay stream closed</div><p className="mini">{client.closeReason}</p><button onClick={onRetry}>Retry</button></div>;
  return <div className="status" aria-busy="true">Connecting to the replay stream…</div>;
}
